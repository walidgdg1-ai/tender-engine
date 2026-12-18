"""GWS v3 core: storage, HTTP, prefilter. Stdlib only."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("GWS_DB", ROOT / "data" / "gws.sqlite"))
UA = "GWS-opportunity-scanner/3.0 (+https://github.com/walidgdg1-ai/tender-engine)"

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  id TEXT PRIMARY KEY,            -- source:native_id
  kind TEXT NOT NULL,             -- tender | funded_project
  source TEXT NOT NULL,
  country TEXT,
  title TEXT,
  buyer TEXT,                     -- buyer or coordinator
  description TEXT,
  url TEXT,
  published TEXT,                 -- ISO date
  deadline TEXT,                  -- ISO date (tenders) / start date (projects)
  value REAL,
  currency TEXT,
  raw TEXT,
  first_seen TEXT NOT NULL,
  prefilter INTEGER DEFAULT 0,    -- 1 = passed keyword prefilter
  score INTEGER,                  -- 0-100 from LLM, NULL = not scored
  verdict TEXT,                   -- LLM JSON
  status TEXT DEFAULT 'new'       -- new | shortlisted | contacted | applied | won | lost | ignored
);
CREATE INDEX IF NOT EXISTS ix_score ON items(score);
CREATE INDEX IF NOT EXISTS ix_seen ON items(first_seen);
CREATE TABLE IF NOT EXISTS runs (
  ts TEXT, source TEXT, fetched INTEGER, inserted INTEGER, error TEXT
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def http(url: str, *, params: dict | None = None, body: dict | None = None,
         headers: dict | None = None, timeout: int = 60, retries: int = 3) -> bytes:
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    h = {"User-Agent": UA, "Accept": "application/json, */*"}
    if body is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=data, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
            code = getattr(e, "code", None)
            if code and code < 500 and code != 429:
                raise
            time.sleep(2 * (attempt + 1))
    raise last  # type: ignore[misc]


def http_json(url: str, **kw):
    return json.loads(http(url, **kw).decode("utf-8", "replace"))


def clean(s, n: int = 4000) -> str:
    if s is None:
        return ""
    if isinstance(s, (list, tuple)):
        s = " ".join(clean(x, n) for x in s)
    elif isinstance(s, dict):
        for k in ("eng", "en", "fra", "fr", "deu", "nld"):
            if s.get(k):
                return clean(s[k], n)
        s = " ".join(clean(v, n) for v in s.values())
    s = re.sub(r"<[^>]+>", " ", str(s))
    return re.sub(r"\s+", " ", s).strip()[:n]


def iso_date(s) -> str | None:
    s = clean(s, 40)
    m = re.search(r"(\d{4})-?(\d{2})-?(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m = re.search(r"(\d{2})/(\d{2})/(\d{4})", s)  # MM/DD/YYYY (US)
    if m:
        return f"{m.group(3)}-{m.group(1)}-{m.group(2)}"
    return None


def upsert(con: sqlite3.Connection, rows: list[dict]) -> int:
    """Insert new items only; returns number inserted. Dedupe = primary key + title/buyer hash."""
    inserted = 0
    for r in rows:
        if not r.get("id") or not r.get("title"):
            continue
        r.setdefault("raw", "")
        r["prefilter"] = int(prefilter(r))
        cur = con.execute(
            """INSERT OR IGNORE INTO items
               (id,kind,source,country,title,buyer,description,url,published,deadline,value,currency,raw,first_seen,prefilter)
               VALUES (:id,:kind,:source,:country,:title,:buyer,:description,:url,:published,:deadline,:value,:currency,:raw,:first_seen,:prefilter)""",
            {**{k: r.get(k) for k in ("country", "buyer", "description", "url", "published",
                                       "deadline", "value", "currency")},
             **{k: r[k] for k in ("id", "kind", "source", "title", "raw")},
             "first_seen": now_iso(), "prefilter": r["prefilter"]},
        )
        inserted += cur.rowcount
    con.commit()
    return inserted


def fingerprint(title: str, buyer: str) -> str:
    t = re.sub(r"\W+", "", (title or "").lower())[:80] + "|" + re.sub(r"\W+", "", (buyer or "").lower())[:40]
    return hashlib.sha1(t.encode()).hexdigest()[:16]


# ---------------- keyword prefilter (cheap, before any LLM) ----------------
POSITIVE = [
    # EN
    r"website", r"web ?site", r"web development", r"web design", r"microsite", r"landing page",
    r"\bcms\b", r"wordpress", r"drupal", r"dashboard", r"data visuali[sz]ation", r"infographic",
    r"video", r"film(ing)?\b", r"animation", r"motion graphic", r"explainer", r"documentary",
    r"e-?learning", r"online (course|training|learning)", r"\bmooc\b", r"brand(ing)?\b", r"visual identity",
    r"logo", r"graphic design", r"annual report", r"brochure", r"newsletter", r"communication(s)? (campaign|services|support)",
    r"dissemination", r"social media", r"translation", r"subtitl", r"transcription", r"digiti[sz]ation", r"\bocr\b",
    r"chatbot", r"mobile app",
    # FR
    r"site (internet|web)", r"refonte", r"vid[ée]o", r"identit[ée] visuelle", r"charte graphique", r"motion design",
    r"tableau de bord", r"traduction", r"sous-titr", r"num[ée]risation", r"campagne de communication", r"sensibilisation",
    # NL / DE / ES / IT
    r"webs(ite|ites)", r"huisstijl", r"vertaling", r"internetseite", r"webseite", r"internetauftritt", r"relaunch",
    r"[üu]bersetzung", r"erkl[äa]rvideo", r"sitio web", r"p[áa]gina web", r"traducci[óo]n", r"sito web", r"traduzione",
    # TED English CPV category prefixes in titles (multilingual signal)
    r"world wide web", r"site design", r"motion picture", r"video(-tape)? production", r"graphic design",
    r"advertising and marketing", r"public relations", r"translation services", r"e-learning services",
    r"photographic services", r"composition services", r"exhibition, fair and congress organisation",
    # NL / DE / Nordic / ES / IT / PT / PL / CZ
    r"videoproductie", r"grafisch ontwerp", r"communicatiebureau", r"campagne", r"vormgeving",
    r"videoproduktion", r"imagefilm", r"erkl[äa]rfilm", r"grafikdesign", r"kommunikationsagentur", r"agenturleistung",
    r"hjemmeside", r"nettside", r"webbplats", r"verkkosivu", r"kommunikationsbyr", r"grafisk", r"filmproduktion",
    r"producci[óo]n audiovisual", r"\baudiovisual", r"portal web", r"web corporativa", r"campa[ñn]a de (comunicaci|publicidad|sensibilizaci)", r"v[íi]deos?\b", r"maquetaci[óo]n", r"identidad (visual|corporativa)", r"formaci[óo]n (online|en l[íi]nea)", r"subtitulaci", r"dise[ñn]o gr[áa]fico", r"produzione video", r"progettazione grafica",
    r"produ[çc][ãa]o audiovisual", r"design gr[áa]fico", r"strona internetow", r"serwis internetow", r"identyfikacj",
    r"webov[ée] str[áa]nk", r"audiovizu",
]
NEGATIVE = [
    r"\bmusic", r"musique", r"concert", r"alcohol", r"alcool", r"\bbeer\b", r"\bwine\b", r"\bvin\b", r"brewery",
    r"casino", r"gambling", r"lottery", r"betting", r"loterie", r"lutrij", r"lotter", r"wett",
    r"construction works", r"travaux de", r"road works", r"asphalt", r"catering", r"cleaning services",
    r"vehicle", r"fuel", r"medical equipment", r"pharmaceutical", r"weapon", r"ammunition", r"munitions",
    r"surveillance", r"telecommunicat", r"t[ée]l[ée]com", r"telefon", r"telephon", r"endoscop", r"videolaring", r"videokolon", r"videogastro", r"medical", r"m[ée]dica", r"suivi-animation", r"suivi animation", r"cctv", r"kubernetes", r"server", r"equipment", r"supplies", r"furniture", r"hardware",
    r"dostaw", r"lieferung", r"fourniture", r"licen[cs]", r"maintenance", r"infrastructure", r"network",
    r"\bsap\b", r"\berp\b", r"mainframe", r"data cent(er|re)", r"hardware supply",
]
_POS = re.compile("|".join(POSITIVE), re.I)
_NEG = re.compile("|".join(NEGATIVE), re.I)
CPV_GOOD = ("72413", "79341", "79342", "79416", "79822", "79530", "92111", "92112", "80420")


def prefilter(r: dict) -> bool:
    text = f"{r.get('title', '')} {r.get('description', '')[:1500]}"
    if _NEG.search(text):
        return False
    if r.get("kind") == "funded_project":
        # every sizeable funded project is a prospect; the LLM decides the digital need
        return (r.get("value") or 0) >= 300_000
    if any(c.startswith(CPV_GOOD) for c in (r.get("cpv") or [])):
        return True
    return bool(_POS.search(text))
