"""Reuse the national connectors from the v2 engine (pipeline/discover_*.py).

Each legacy script writes <DISCOVERY_OUT>/current.jsonl with candidate dicts
(candidate_id, title, buyer, deadline, published, cpv, description, notice_url, ...).
We run them as isolated subprocesses (time-boxed) and map their rows into GWS items.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from core import clean, iso_date

REPO = Path(__file__).resolve().parent.parent
TODAY = datetime.now(timezone.utc).date().isoformat()

# key -> (script, country, extra env)
LEGACY = {
    "be": ("discover_be_eproc_public.py", "BE", {"BE_SCAN_DAYS": "60", "BE_MAX_PAGES": "400"}),
    "nl": ("discover_nl_tenderned_rss.py", "NL", {}),
    "de": ("discover_de_doe_ocds.py", "DE", {"DE_DOE_DELTA_MONTHS": "2"}),
    "ch": ("discover_ch_simap.py", "CH", {}),
    "at": ("discover_at_datagv.py", "AT", {}),
    "lu": ("discover_lux_pmp.py", "LU", {}),
    "ie": ("discover_etenders_ie_async.py", "IE", {}),
    "es": ("discover_es_placsp_atom_v2.py", "ES", {}),
    "pt": ("discover_pt_base_open.py", "PT", {}),
    "it": ("discover_it_anac_delta.py", "IT", {}),
    "dk": ("discover_dk_udbud_public.py", "DK", {}),
    "no": ("discover_no_doffin.py", "NO", {}),
    "fi": ("discover_fi_hilma_public.py", "FI", {}),
    "ee": ("discover_ee_rhr.py", "EE", {}),
    "lt": ("discover_lt_cvp_api.py", "LT", {}),
    "lv": ("discover_lv_iub.py", "LV", {}),
    "pl": ("discover_pl_bzp.py", "PL", {}),
    "cz": ("discover_cz_zakazky_public.py", "CZ", {}),
    "sk": ("discover_sk_uvo.py", "SK", {}),
    "gr": ("discover_gr_khmdhs_v3.py", "GR", {}),
    "cy": ("discover_cy_epps_published_global_v3.py", "CY", {}),
    "mt": ("discover_mt_epps_ocds.py", "MT", {}),
    "uk_pcs": ("discover_uk_pcs_api_current.py", "GB", {}),
    "uk_proactis": ("discover_uk_proactis_ocds.py", "GB", {}),
    "ca_qc": ("discover_qc_seao_latest.py", "CA", {}),
    "ungm": ("discover_ungm_public.py", "INT", {}),
    "za": ("discover_za_etenders_ocds_resilient.py", "ZA", {}),
    "au": ("discover_austender_production.py", "AU", {}),
}
TIMEOUT = int(os.getenv("GWS_LEGACY_TIMEOUT", "900"))
SLOW = {"es": 2400, "uk_pcs": 2400, "za": 2400, "de": 2400, "it": 1800}


def _first(d: dict, *keys):
    for k in keys:
        v = d.get(k)
        if v not in (None, "", [], {}):
            return v
    return None


def _map(row: dict, key: str, country: str) -> dict | None:
    cid = clean(_first(row, "candidate_id", "id", "notice_id", "ocid"), 300)
    title = clean(_first(row, "title", "name", "subject"), 400)
    if not cid or not title:
        return None
    deadline = iso_date(_first(row, "deadline", "deadline_at", "submission_deadline", "closing_date", "tender_deadline"))
    if row.get("current") is False or (deadline and deadline < TODAY):
        return None
    cpv = _first(row, "cpv", "cpv_codes", "cpvs") or []
    if isinstance(cpv, str):
        cpv = [cpv]
    url = _first(row, "notice_url", "url", "source_url", "official_url") or ""
    docs = _first(row, "document_urls", "documents_url", "dce_url", "docs_url") or []
    if isinstance(docs, str):
        docs = [docs]
    val = _first(row, "value", "estimated_value", "amount")
    try:
        val = float(val) if val is not None else None
    except (TypeError, ValueError):
        val = None
    return {
        "id": f"{key}:{cid}", "kind": "tender", "source": f"legacy-{key}",
        "country": clean(_first(row, "country", "country_code"), 10) or country, "title": title,
        "buyer": clean(_first(row, "buyer", "buyer_name", "organisation", "authority"), 300),
        "description": clean(_first(row, "description", "summary", "short_description")),
        "url": url if isinstance(url, str) else "", "published": iso_date(_first(row, "published", "publication_date")),
        "deadline": deadline, "value": val, "currency": clean(_first(row, "currency"), 5) or None,
        "cpv": [str(c) for c in cpv if c][:10],
        "raw": json.dumps({"doc_urls": [d for d in docs if isinstance(d, str)][:6] + ([url] if isinstance(url, str) and url else [])}),
    }


def run_legacy(key: str) -> list[dict]:
    script, country, extra = LEGACY[key]
    path = REPO / "pipeline" / script
    if not path.exists():
        raise FileNotFoundError(script)
    out = Path(tempfile.mkdtemp(prefix=f"gws-{key}-"))
    env = {**os.environ, "DISCOVERY_OUT": str(out), "LOOKBACK_DAYS": os.getenv("GWS_LOOKBACK_DAYS", "45"),
           "DISCOVERY_MODE": "delta", "PYTHONPATH": f"{REPO}:{REPO / 'pipeline'}", **extra}
    if not env.get("CHROME_BIN"):
        env["CHROME_BIN"] = shutil.which("google-chrome") or shutil.which("chromium") or ""
    proc = subprocess.run([sys.executable, str(path)], cwd=REPO, env=env, capture_output=True, text=True,
                          timeout=SLOW.get(key, TIMEOUT))
    rows = []
    for name in ("current.jsonl", "raw.jsonl"):
        f = out / name
        if f.exists():
            for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    pass
            if rows:
                break
    stats = ""
    if (out / "stats.json").exists():
        try:
            st = json.loads((out / "stats.json").read_text())
            stats = json.dumps({k: st.get(k) for k in ("errors", "raw_materialized", "current_materialized")})[:600]
        except ValueError:
            pass
    shutil.rmtree(out, ignore_errors=True)
    if not rows:
        tail = [ln for ln in (proc.stderr or "").splitlines() if ln.strip()][-6:]
        msg = f"exit {proc.returncode} | stats {stats} | stderr {' / '.join(tail)[-700:]}"
        if proc.returncode != 0:
            raise RuntimeError(msg)
        print(f"[{key}] empty: {msg}", flush=True)
    return [m for m in (_map(r, key, country) for r in rows) if m]
