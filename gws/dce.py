"""DCE stage: find the tender documents, download them, extract text, read the real requirements.

For each promising open tender:
  1. find the documents URL (TED BT-15 field, BOAMP eForms XML, OCDS documents)
  2. open it; if it is a buyer-platform page, collect document links (PDF/ZIP/DOCX + Atexo-style RC/complement links)
  3. download (size-capped), unzip recursively, extract text (pdftotext, docx XML, html)
  4. pull the gate passages (references, turnover, certifications, language, site visit, signature, lots, budget)
  5. DeepSeek reads those passages and returns a structured verdict; without a key, the raw passages are kept
Login/MFA/captcha walls are recorded as such, never guessed around.
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import tempfile
import urllib.parse
import zipfile
from html.parser import HTMLParser
from pathlib import Path

from core import clean, http, http_json

MAX_FILE = 25 * 1024 * 1024
MAX_FILES = 8
DOC_EXT = re.compile(r"\.(pdf|zip|docx?|xlsx?|odt|rtf|txt)(\?|$)", re.I)
# Atexo (PLACE, demat-ampa, maximilien, megalis, ...), achatpublic, marches-securises, e-marchespublics, etc.
DOC_HINT = re.compile(r"DownloadReglement|DownloadComplement|DownloadDce|telecharg|download|document|attachment|"
                      r"getfile|fichier|file\.aspx|Bekanntmachung|unterlagen|tenderdocument", re.I)
WALL = re.compile(r"(identifiez-vous|se connecter|connexion obligatoire|login required|please log ?in|sign in to|"
                  r"anmelden|registrieren|inloggen|captcha|create an account|créer un compte)", re.I)

GATE_TERMS = re.compile(
    r"(chiffre d.affaires|r[ée]f[ée]rences?|capacit[ée]s? (technique|professionnelle|financi[eè]re)|certifica|qualibat|iso ?9001|"
    r"assurance|effectif|visite (obligatoire|des lieux)|signature [ée]lectronique|langue|crit[eè]res? d.attribution|"
    r"pond[ée]ration|montant (maximum|minimum|estim)|budget|maquette|m[ée]moire technique|dume|dc1|dc2|kbis|"
    r"turnover|minimum (annual )?revenue|case stud|similar (contracts|projects)|insurance|accreditation|award criteria|"
    r"site visit|security clearance|language of|"
    r"mindestumsatz|umsatz|referenzen|eignungskriterien|zuschlagskriterien|"
    r"omzet|referenties|gunningscriteria|volumen de negocio|solvencia|criterios de adjudicaci)", re.I)

GATE_PROMPT = """You read excerpts of a public tender's documents for GWS (one-person digital studio in Belgium,
remote work, AI-assisted, small portfolio: law-firm websites + one documentary, no public-sector references,
turnover well under EUR 100k). Extract the REAL requirements from the text; never invent. If something is not in the
text say "not found". Reply JSON only:
{"lots": "short list with amounts if stated", "budget": "...", "min_turnover": "...", "references_required": "...",
 "certifications": "...", "insurance": "...", "language": "...", "site_visit_or_presence": "...",
 "signature": "...", "deliverables_to_submit": "memo/mockups/etc", "award_criteria": "...",
 "eligible_for_gws": "yes|no|uncertain", "blocking_reason": "max 25 words", "gate_score": 0-100}"""


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self.text = [], []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        href = a.get("href") or (a.get("onclick") or "")
        if href:
            self.links.append(href)

    def handle_data(self, d):
        self.text.append(d)


# ------------------------------------------------------------ doc URL discovery
def doc_urls(item: dict) -> list[str]:
    raw = {}
    try:
        raw = json.loads(item.get("raw") or "{}")
    except ValueError:
        pass
    urls = list(raw.get("doc_urls") or [])
    if item["source"] == "TED" and not urls:
        pn = item["id"].split(":", 1)[1]
        data = http_json("https://api.ted.europa.eu/v3/notices/search", body={
            "query": f"publication-number = {pn}", "fields": ["document-url-lot", "document-url-part",
                                                              "submission-url-lot"], "limit": 1})
        n = (data.get("notices") or [{}])[0]
        for k in ("document-url-lot", "document-url-part", "submission-url-lot"):
            v = n.get(k)
            vals = v if isinstance(v, list) else ([v] if isinstance(v, str) else
                                                  [x for vv in (v or {}).values() for x in (vv if isinstance(vv, list) else [vv])])
            urls += [x for x in vals if isinstance(x, str)]
    if item["source"] == "BOAMP" and not urls:
        idweb = item["id"].split(":", 1)[1]
        data = http_json("https://www.boamp.fr/api/explore/v2.1/catalog/datasets/boamp/records",
                         params={"where": f'idweb="{idweb}"', "select": "donnees,url_avis", "limit": 1})
        res = (data.get("results") or [{}])[0]
        blob = res.get("donnees") or ""
        # only procurement-document / submission endpoints, never the buyer's general website
        urls = re.findall(r'(?:"cbc:URI"|"cbc:EndpointID"|url_profil_acheteur|"URL_DOCUMENT"|"URL_PROFIL_ACHETEUR"|'
                          r'"adresse_retrait"|"URL_RETRAIT")[^h]{0,20}(https?://[^"\\\s<>]+)', blob)
        if not urls:
            urls = [u for u in re.findall(r'https?://[^"\\\s<>]+', blob)
                    if re.search(r"consultation|dce|marche|tender|achat|demat|place|atexo|aws|profil", u, re.I)]
    seen, out = set(), []
    for u in urls:
        u = u.replace("&amp;", "&")
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out[:4]


# ------------------------------------------------------------ download + text
def _text_from(name: str, blob: bytes, depth: int = 0) -> str:
    low = name.lower()
    if blob[:4] == b"PK\x03\x04" and not low.endswith((".docx", ".xlsx", ".odt")) and depth < 3:
        parts = []
        try:
            with zipfile.ZipFile(io.BytesIO(blob)) as z:
                for n in z.namelist()[:60]:
                    if n.endswith("/"):
                        continue
                    info = z.getinfo(n)
                    if info.file_size > MAX_FILE:
                        continue
                    parts.append(f"\n=== {n} ===\n" + _text_from(n, z.read(n), depth + 1))
        except zipfile.BadZipFile:
            return ""
        return "".join(parts)
    if blob[:4] == b"%PDF" or low.endswith(".pdf"):
        with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
            f.write(blob)
            f.flush()
            try:
                return subprocess.run(["pdftotext", "-layout", "-l", "60", f.name, "-"], capture_output=True,
                                      timeout=120).stdout.decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                return ""
    if low.endswith((".docx", ".odt")) or blob[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(blob)) as z:
                xml = "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist()
                              if re.search(r"(word/document|content|sharedStrings)\.xml$", n))
            return clean(re.sub(r"<[^>]+>", " ", xml), 400_000)
        except zipfile.BadZipFile:
            return ""
    try:
        return clean(blob.decode("utf-8", "replace"), 400_000)
    except Exception:  # noqa: BLE001
        return ""


def fetch_dce(item: dict) -> dict:
    urls = doc_urls(item)
    if not urls:
        return {"status": "no_doc_url", "text": "", "files": []}
    files, texts, walls = [], [], 0
    for page in urls:
        try:
            blob = http(page, timeout=60, retries=2)
        except Exception as e:  # noqa: BLE001
            files.append({"url": page, "error": str(e)[:120]})
            continue
        if len(blob) > MAX_FILE:
            continue
        head = blob[:4]
        if head in (b"%PDF", b"PK\x03\x04"):
            texts.append(_text_from(page, blob))
            files.append({"url": page, "bytes": len(blob)})
            continue
        html = blob.decode("utf-8", "replace")
        p = _Links()
        try:
            p.feed(html)
        except Exception:  # noqa: BLE001
            pass
        page_text = clean(" ".join(p.text), 60_000)
        texts.append(page_text)
        if WALL.search(page_text[:20000]):
            walls += 1
        cands = []
        for href in p.links:
            m = re.search(r"['\"]([^'\"]+)['\"]", href) if href.startswith("javascript") else None
            href = m.group(1) if m else href
            if href.startswith(("mailto:", "#", "javascript")):
                continue
            absu = urllib.parse.urljoin(page, href.replace("&amp;", "&"))
            same_site = urllib.parse.urlparse(absu).netloc == urllib.parse.urlparse(page).netloc
            if same_site and (DOC_EXT.search(absu) or re.search(r"Download|telecharg", absu, re.I)) \
                    and not re.search(r"d-\d+-[ops]=|sort=|page=\d+$|\.(css|js|png|jpe?g|svg|ico)(\?|$)", absu):
                cands.append(absu)
        for u in list(dict.fromkeys(cands))[:MAX_FILES]:
            try:
                b = http(u, timeout=90, retries=1)
            except Exception as e:  # noqa: BLE001
                files.append({"url": u, "error": str(e)[:120]})
                continue
            if len(b) > MAX_FILE or b[:15].lower().startswith((b"<!doctype", b"<html")):
                continue
            t = _text_from(u, b)
            if t.strip():
                texts.append(f"\n##### {u}\n{t}")
                files.append({"url": u, "bytes": len(b)})
    # documents first (reglement / RC / CCTP / RFT prioritised), platform page text last
    docs = sorted([t for t in texts if t.startswith("\n##### ")],
                  key=lambda t: 0 if re.search(r"reglement|r[eè]glement|\bRC\b|cctp|ccap|rft|itt|specification|"
                                               r"instructions|vergabeunterlagen|leistungsbeschreibung", t[:300], re.I) else 1)
    full = "\n".join(docs + [t for t in texts if not t.startswith("\n##### ")])
    got_docs = any("bytes" in f for f in files)
    status = "ok" if got_docs else ("login_wall" if walls else "page_only")
    return {"status": status, "text": full, "files": files}


def gate_passages(text: str, limit: int = 24_000) -> str:
    """Keep only the windows of text around requirement keywords (cheap for the LLM)."""
    out, last = [], -1
    for m in GATE_TERMS.finditer(text):
        a, b = max(0, m.start() - 350), m.end() + 650
        if a <= last:
            continue
        out.append(text[a:b])
        last = b
        if sum(map(len, out)) > limit:
            break
    return "\n…\n".join(re.sub(r"\s+", " ", x) for x in out)


def read_gates(item: dict, passages: str, llm_call) -> dict | None:
    if not passages or not os.getenv("OPENCODE_API_KEY"):
        return None
    return llm_call(GATE_PROMPT, f"Tender: {item['title']} — {item['buyer']} ({item['country']})\n\n{passages}")


def run_dce(con, llm_call, limit: int = 40) -> None:
    for col in ("dce_status TEXT", "dce_files TEXT", "dce_passages TEXT", "gates TEXT"):
        try:
            con.execute(f"ALTER TABLE items ADD COLUMN {col}")
        except Exception:  # noqa: BLE001
            pass
    rows = [dict(r) for r in con.execute(
        "SELECT * FROM items WHERE kind='tender' AND prefilter=1 AND dce_status IS NULL "
        "AND (deadline IS NULL OR deadline >= date('now','+5 day')) AND (score IS NULL OR score >= 50) "
        "ORDER BY COALESCE(score, 55) DESC, deadline LIMIT ?", (limit,))]
    for r in rows:
        try:
            d = fetch_dce(r)
            passages = gate_passages(d["text"])
            gates = read_gates(r, passages, llm_call)
        except Exception as e:  # noqa: BLE001
            d, passages, gates = {"status": f"error {type(e).__name__}", "files": []}, "", None
        con.execute("UPDATE items SET dce_status=?, dce_files=?, dce_passages=?, gates=? WHERE id=?",
                    (d["status"], json.dumps(d["files"])[:4000], passages[:20000],
                     json.dumps(gates) if gates else None, r["id"]))
        con.commit()
        print(f"[dce] {r['id']} {d['status']} files={sum(1 for f in d['files'] if 'bytes' in f)} "
              f"passages={len(passages)} gates={'yes' if gates else 'no'}", flush=True)
