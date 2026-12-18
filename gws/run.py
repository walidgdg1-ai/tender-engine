"""GWS v3 daily run: collect -> dedupe -> prefilter -> DeepSeek triage -> digest.

Usage: python gws/run.py [--sources ted,boamp] [--no-llm] [--max-llm 400]
Env:   OPENCODE_API_KEY (OpenCode Go), GWS_MODEL (default deepseek-v4-flash), SAM_API_KEY (optional)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from core import ROOT, db, http_json, now_iso, upsert  # noqa: E402
from sources import SOURCES, TODAY  # noqa: E402
from dce import run_dce  # noqa: E402

LLM_URL = os.getenv("GWS_LLM_URL", "https://opencode.ai/zen/go/v1/chat/completions")
MODEL = os.getenv("GWS_MODEL", "deepseek-v4-flash")

PROFILE = """You screen opportunities for GWS, a one-person digital production studio based in Belgium
(VAT-registered, works remotely, uses AI tools to deliver fast). Sells: websites and microsites, website redesigns,
interactive dashboards and data visualisation, explainer videos, motion design, short documentaries, e-learning modules,
visual identity, reports/brochures, translation/subtitling (FR/EN), document digitisation/OCR, process automation.
Target contract size: EUR 1,000-15,000. Has only a small portfolio (law-firm websites, one yachting documentary) and no
public-sector references. Refuses: music production, alcohol, gambling."""

TENDER_TASK = """Score this public TENDER from 0 to 100 for GWS:
- real eligibility for a Belgian one-person supplier, remote delivery, no national/local restriction, no heavy turnover,
  certification or reference requirements (25)
- fit with GWS services (20)
- clarity of a concrete deliverable (20)
- pay vs effort (15)
- ease of applying (10)
- speed to contract and payment (10)
If information is missing, do not assume it is fine: lower the score and say what must be checked."""

PROJECT_TASK = """This is a recently FUNDED PROJECT (grant), not a tender. Score 0-100 how likely its consortium will buy
from an external small supplier a digital deliverable GWS can make (project website, visual identity, explainer video,
dashboard, e-learning, dissemination content) in the next months. Large multi-partner projects with public outreach
score higher; pure lab research with no outreach scores low."""

OUT_SPEC = """Reply with JSON only: {"score": int, "service": "what GWS should offer, max 12 words",
"budget_guess": "EUR range or unknown", "blockers": "eligibility issues or things to verify, max 25 words",
"why": "max 25 words", "lang": "en|fr|nl|de|es|it|other"}"""


def llm_call(system: str, user: str, max_tokens: int = 500) -> dict | None:
    key = os.getenv("OPENCODE_API_KEY")
    if not key:
        return None
    body = {"model": MODEL, "temperature": 0, "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    data = http_json(LLM_URL, body=body, headers={"Authorization": f"Bearer {key}"}, timeout=120, retries=2)
    content = data["choices"][0]["message"]["content"]
    m = re.search(r"\{.*\}", content, re.S)
    return json.loads(m.group(0)) if m else {}


def llm(item: dict) -> dict | None:
    task = PROJECT_TASK if item["kind"] == "funded_project" else TENDER_TASK
    text = (f"Source: {item['source']} | Country: {item['country']} | Buyer: {item['buyer']}\n"
            f"Title: {item['title']}\nDeadline/start: {item['deadline']} | Value: {item['value']} {item['currency']}\n"
            f"Description: {(item['description'] or '')[:2500]}")
    v = llm_call(PROFILE, f"{task}\n\n{OUT_SPEC}\n\n---\n{text}", 300)
    if v is None:
        return None
    v["score"] = max(0, min(100, int(v.get("score", 0))))
    return v


def collect(con, names: list[str]) -> None:
    def one(name):
        try:
            return name, SOURCES[name](), None
        except Exception as e:  # noqa: BLE001
            return name, [], f"{type(e).__name__}: {e}"[:500]

    with ThreadPoolExecutor(max_workers=int(os.getenv('GWS_WORKERS', '6'))) as pool:
        for name, rows, err in pool.map(one, names):
            ins = upsert(con, rows) if rows else 0
            con.execute("INSERT INTO runs VALUES (?,?,?,?,?)", (now_iso(), name, len(rows), ins, err))
            con.commit()
            print(f"[{name}] fetched={len(rows)} new={ins}" + (f" ERROR {err}" if err else ""), flush=True)


def triage(con, max_llm: int) -> int:
    rows = [dict(r) for r in con.execute(
        "SELECT * FROM items WHERE prefilter=1 AND score IS NULL AND (deadline IS NULL OR deadline >= ?) "
        "ORDER BY first_seen DESC LIMIT ?", (TODAY.isoformat(), max_llm))]
    if not rows or not os.getenv("OPENCODE_API_KEY"):
        print(f"[triage] {len(rows)} waiting, LLM {'off' if not os.getenv('OPENCODE_API_KEY') else 'on'}")
        return 0

    def one(r):
        try:
            return r["id"], llm(r)
        except Exception as e:  # noqa: BLE001
            print(f"[triage] {r['id']} failed: {e}")
            return r["id"], None

    done = 0
    with ThreadPoolExecutor(max_workers=6) as pool:
        for rid, v in pool.map(one, rows):
            if v:
                con.execute("UPDATE items SET score=?, verdict=? WHERE id=?", (v["score"], json.dumps(v), rid))
                done += 1
    con.commit()
    print(f"[triage] scored {done}/{len(rows)}")
    return done


def digest(con) -> Path:
    since = con.execute("SELECT MIN(ts) FROM runs WHERE ts >= date('now','-1 day')").fetchone()[0] or now_iso()
    lines = [f"# GWS digest — {TODAY}", ""]
    stats = con.execute("SELECT source, SUM(fetched), SUM(inserted), MAX(error) FROM runs WHERE ts >= ? "
                        "GROUP BY source", (since,)).fetchall()
    lines += ["| Source | fetched | new | error |", "|---|---|---|---|"]
    lines += [f"| {s} | {f} | {i} | {(e or '')[:60]} |" for s, f, i, e in stats]
    for kind, label in (("tender", "Appels d'offres ouverts"), ("funded_project", "Projets financés à prospecter")):
        rows = con.execute(
            "SELECT * FROM items WHERE kind=? AND COALESCE(score, CASE WHEN prefilter=1 THEN 60 END) >= 60 AND status='new' AND (deadline IS NULL OR deadline >= ? "
            "OR kind='funded_project') ORDER BY score DESC, deadline LIMIT 25", (kind, TODAY.isoformat())).fetchall()
        lines += ["", f"## {label} ({len(rows)})", ""]
        for r in rows:
            v = json.loads(r["verdict"] or "{}")
            lines.append(f"- **{r['score']}** — [{r['title'][:120]}]({r['url']}) · {r['buyer'][:60]} · {r['country']} · "
                         f"{'deadline' if kind == 'tender' else 'start'} {r['deadline']}  \n"
                         f"  → {v.get('service', '')} · budget {v.get('budget_guess', '?')} · ⚠ {v.get('blockers', '')}")
            if kind == "tender" and "dce_status" in r.keys() and r["dce_status"]:
                g = json.loads(r["gates"] or "{}")
                lines.append(f"  📂 DCE: {r['dce_status']}" + (f" · éligible: {g.get('eligible_for_gws')} · CA min: "
                             f"{g.get('min_turnover')} · réf: {g.get('references_required')} · "
                             f"{g.get('blocking_reason', '')}" if g else ""))
    out = ROOT / "out" / f"digest-{TODAY}.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (ROOT / "out" / "latest.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sources", default=",".join(SOURCES))
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--dce", type=int, default=int(os.getenv("GWS_DCE", "40")), help="tenders to open DCE for (0=off)")
    ap.add_argument("--max-llm", type=int, default=int(os.getenv("GWS_MAX_LLM", "600")))
    a = ap.parse_args()
    con = db()
    collect(con, [s for s in a.sources.split(",") if s in SOURCES])
    if not a.no_llm:
        triage(con, a.max_llm)
    if a.dce:
        run_dce(con, llm_call, a.dce)
    print(f"[digest] {digest(con)}")
    compact(con)


def compact(con) -> None:
    """Keep the DB small enough for git: rejected rows keep only their id/title (for dedupe)."""
    con.execute("UPDATE items SET description=substr(description,1,300), raw=NULL WHERE prefilter=0")
    con.execute("UPDATE items SET raw=NULL, description=substr(description,1,300), dce_passages=NULL "
                "WHERE deadline < date('now','-14 day') AND kind='tender'")
    con.execute("UPDATE items SET description=substr(description,1,3000)")
    con.commit()
    con.execute("VACUUM")


if __name__ == "__main__":
    main()
