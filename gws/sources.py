"""Source adapters. Each returns a list of normalized dicts. One failing source never stops the others.

Normalized keys: id, kind, source, country, title, buyer, description, url, published, deadline,
value, currency, cpv (list, optional), raw.
"""
from __future__ import annotations

import csv
import io
import json
import os
import zipfile
from datetime import date, datetime, timedelta, timezone

from core import clean, http, http_json, iso_date

TODAY = datetime.now(timezone.utc).date()
LOOKBACK = int(os.getenv("GWS_LOOKBACK_DAYS", "3"))
SINCE = TODAY - timedelta(days=LOOKBACK)


def _future(d: str | None) -> bool:
    return d is None or d >= TODAY.isoformat()


# ---------------------------------------------------------------- TENDERS
def ted() -> list[dict]:
    """EU / EEA — TED Search API v3 (no key)."""
    fields = ["publication-number", "notice-title", "buyer-name", "buyer-country", "publication-date",
              "deadline-receipt-tender-date-lot", "deadline-receipt-request", "estimated-value-proc",
              "estimated-value-cur-proc", "description-proc", "classification-cpv", "document-url-lot",
              "document-url-part", "submission-url-lot"]
    query = f"PD >= {SINCE:%Y%m%d} AND form-type = competition"
    out, token = [], None
    for _ in range(60):  # hard cap ~15k notices
        body = {"query": query, "fields": fields, "limit": 250, "scope": "ACTIVE",
                "paginationMode": "ITERATION", "checkQuerySyntax": False}
        if token:
            body["iterationNextToken"] = token
        data = http_json("https://api.ted.europa.eu/v3/notices/search", body=body)
        for n in data.get("notices", []):
            pn = n.get("publication-number")
            dl = iso_date(n.get("deadline-receipt-tender-date-lot") or n.get("deadline-receipt-request"))
            if not pn or not _future(dl):
                continue
            val = n.get("estimated-value-proc")
            try:
                val = float(val[0] if isinstance(val, list) else val) if val else None
            except (TypeError, ValueError):
                val = None
            out.append({
                "id": f"ted:{pn}", "kind": "tender", "source": "TED",
                "country": clean(n.get("buyer-country"), 20), "title": clean(n.get("notice-title"), 400),
                "buyer": clean(n.get("buyer-name"), 300), "description": clean(n.get("description-proc")),
                "url": f"https://ted.europa.eu/en/notice/-/detail/{pn}",
                "published": iso_date(n.get("publication-date")), "deadline": dl, "value": val,
                "currency": clean(n.get("estimated-value-cur-proc"), 5) or None,
                "cpv": [str(c) for c in (n.get("classification-cpv") or [])],
                "raw": json.dumps({"doc_urls": _flat(n.get("document-url-lot")) + _flat(n.get("document-url-part"))
                                   + _flat(n.get("submission-url-lot"))}),
            })
        token = data.get("iterationNextToken")
        if not token or not data.get("notices"):
            break
    return out


def _flat(v) -> list[str]:
    if not v:
        return []
    if isinstance(v, str):
        return [v]
    if isinstance(v, dict):
        return [x for vv in v.values() for x in _flat(vv)]
    return [x for vv in v for x in _flat(vv)]


def uk_find_a_tender() -> list[dict]:
    """UK — Find a Tender OCDS (no key)."""
    out, url = [], "https://www.find-tender.service.gov.uk/api/1.0/ocdsReleasePackages"
    params = {"updatedFrom": f"{SINCE}T00:00:00", "stages": "tender", "limit": 100}
    for _ in range(50):
        data = http_json(url, params=params)
        for rel in data.get("releases", []):
            out.append(_ocds(rel, "UK-FTS", "GB"))
        nxt = (data.get("links") or {}).get("next")
        if not nxt:
            break
        url, params = nxt, None
    return [r for r in out if r and _future(r["deadline"])]


def uk_contracts_finder() -> list[dict]:
    """UK below-threshold — Contracts Finder OCDS search (no key). Many small contracts live here."""
    out, url = [], "https://www.contractsfinder.service.gov.uk/Published/Notices/OCDS/Search"
    params = {"publishedFrom": SINCE.isoformat(), "stages": "tender", "limit": 100}
    for _ in range(50):
        data = http_json(url, params=params)
        for rel in data.get("releases", []):
            out.append(_ocds(rel, "UK-CF", "GB"))
        nxt = (data.get("links") or {}).get("next")
        if not nxt:
            break
        url, params = nxt, None
    return [r for r in out if r and _future(r["deadline"])]


def _ocds(rel: dict, source: str, country: str) -> dict | None:
    t = rel.get("tender") or {}
    buyer = (rel.get("buyer") or {}).get("name") or ""
    val = (t.get("value") or {})
    docs = t.get("documents") or []
    url = next((d.get("url") for d in docs if d.get("url")), None)
    return {
        "id": f"{source.lower()}:{rel.get('ocid') or rel.get('id')}", "kind": "tender", "source": source,
        "country": country, "title": clean(t.get("title"), 400), "buyer": clean(buyer, 300),
        "description": clean(t.get("description")), "url": url or rel.get("uri") or "",
        "published": iso_date(rel.get("date")), "deadline": iso_date((t.get("tenderPeriod") or {}).get("endDate")),
        "value": val.get("amount"), "currency": val.get("currency"),
        "cpv": [str((i.get("classification") or {}).get("id", "")) for i in (t.get("items") or [])],
        "raw": json.dumps({"doc_urls": [d["url"] for d in docs if d.get("url")][:6]}),
    }


def fr_boamp() -> list[dict]:
    """France — BOAMP open data (no key), includes MAPA."""
    out, offset = [], 0
    where = f"dateparution >= date'{SINCE}' AND datelimitereponse >= date'{TODAY}'"
    while offset < 5000:
        data = http_json("https://www.boamp.fr/api/explore/v2.1/catalog/datasets/boamp/records",
                         params={"where": where, "limit": 100, "offset": offset})
        recs = data.get("results", [])
        for r in recs:
            idweb = r.get("idweb")
            out.append({
                "id": f"boamp:{idweb}", "kind": "tender", "source": "BOAMP", "country": "FR",
                "title": clean(r.get("objet"), 400), "buyer": clean(r.get("nomacheteur"), 300),
                "description": clean(r.get("descripteur_libelle") or r.get("objet")),
                "url": f"https://www.boamp.fr/pages/avis/?q=idweb:{idweb}",
                "published": iso_date(r.get("dateparution")), "deadline": iso_date(r.get("datelimitereponse")),
                "value": None, "currency": "EUR",
            })
        if len(recs) < 100:
            break
        offset += 100
    return out


def worldbank() -> list[dict]:
    """World Bank procurement notices (no key) — consulting/firm requests worldwide."""
    data = http_json("https://search.worldbank.org/api/v2/procnotices",
                     params={"format": "json", "rows": 500, "os": 0, "srt": "submission_date", "order": "desc",
                             "fl": "id,bid_description,project_name,notice_type,submission_deadline_date,"
                                   "contact_organization,project_ctry_name,noticedate,url"})
    out = []
    for n in (data.get("procnotices") or []):
        dl = iso_date(n.get("submission_deadline_date"))
        if not _future(dl):
            continue
        out.append({
            "id": f"wb:{n.get('id')}", "kind": "tender", "source": "WorldBank",
            "country": clean(n.get("project_ctry_name"), 60), "title": clean(n.get("bid_description"), 400),
            "buyer": clean(n.get("contact_organization") or n.get("project_name"), 300),
            "description": clean(f"{n.get('notice_type', '')} — {n.get('project_name', '')}"),
            "url": n.get("url") or f"https://projects.worldbank.org/en/projects-operations/procurement-detail/{n.get('id')}",
            "published": iso_date(n.get("noticedate")), "deadline": dl, "value": None, "currency": None,
        })
    return out


def us_sam() -> list[dict]:
    """US federal — SAM.gov (needs free API key in secret SAM_API_KEY; skipped otherwise)."""
    key = os.getenv("SAM_API_KEY")
    if not key:
        return []
    out, offset = [], 0
    while offset < 3000:
        data = http_json("https://api.sam.gov/opportunities/v2/search", params={
            "api_key": key, "postedFrom": SINCE.strftime("%m/%d/%Y"), "postedTo": TODAY.strftime("%m/%d/%Y"),
            "ptype": "o,k,p", "limit": 1000, "offset": offset})
        opps = data.get("opportunitiesData") or []
        for o in opps:
            dl = iso_date(o.get("responseDeadLine"))
            if not _future(dl):
                continue
            out.append({
                "id": f"sam:{o.get('noticeId')}", "kind": "tender", "source": "SAM.gov", "country": "US",
                "title": clean(o.get("title"), 400), "buyer": clean(o.get("fullParentPathName"), 300),
                "description": clean(f"NAICS {o.get('naicsCode')} set-aside {o.get('typeOfSetAsideDescription')}"),
                "url": o.get("uiLink"), "published": iso_date(o.get("postedDate")), "deadline": dl,
                "value": None, "currency": "USD", "set_aside": o.get("typeOfSetAside"),
            })
        if len(opps) < 1000:
            break
        offset += 1000
    # US set-asides for small US businesses exclude a Belgian supplier
    return [o for o in out if not o.pop("set_aside", None)]


# ------------------------------------------------------- FUNDED PROJECTS
def cordis_horizon() -> list[dict]:
    """EU — CORDIS Horizon Europe projects CSV dump (no key). Keeps projects starting in a -60/+120 day window."""
    blob = http("https://cordis.europa.eu/data/cordis-HORIZONprojects-csv.zip", timeout=300)
    zf = zipfile.ZipFile(io.BytesIO(blob))
    name = next(n for n in zf.namelist() if n.lower().endswith("project.csv"))
    text = zf.read(name).decode("utf-8-sig", "replace")
    lo, hi = (TODAY - timedelta(days=60)).isoformat(), (TODAY + timedelta(days=120)).isoformat()
    out = []
    for r in csv.DictReader(io.StringIO(text), delimiter=";"):
        start = iso_date(r.get("startDate"))
        if not start or not (lo <= start <= hi):
            continue
        try:
            val = float((r.get("ecMaxContribution") or "0").replace(",", "."))
        except ValueError:
            val = 0.0
        out.append({
            "id": f"cordis:{r.get('id')}", "kind": "funded_project", "source": "CORDIS", "country": "EU",
            "title": clean(f"{r.get('acronym', '')} — {r.get('title', '')}", 400),
            "buyer": "", "description": clean(r.get("objective")),
            "url": f"https://cordis.europa.eu/project/id/{r.get('id')}",
            "published": iso_date(r.get("ecSignatureDate")), "deadline": start, "value": val, "currency": "EUR",
        })
    return out


def us_nsf() -> list[dict]:
    """US — NSF awards starting recently (no key). Coordinator = PI + institution."""
    out, offset = [], 1
    start = (TODAY - timedelta(days=30)).strftime("%m/%d/%Y")
    while offset < 3000:
        data = http_json("https://api.nsf.gov/services/v1/awards.json", params={
            "startDateStart": start, "offset": offset, "rpp": 25,
            "printFields": "id,title,awardeeName,piFirstName,piLastName,piEmail,startDate,fundsObligatedAmt,"
                           "abstractText,awardeeStateCode"})
        awards = ((data.get("response") or {}).get("award")) or []
        for a in awards:
            try:
                val = float(a.get("fundsObligatedAmt") or 0)
            except ValueError:
                val = 0.0
            out.append({
                "id": f"nsf:{a.get('id')}", "kind": "funded_project", "source": "NSF", "country": "US",
                "title": clean(a.get("title"), 400),
                "buyer": clean(f"{a.get('awardeeName', '')} — PI {a.get('piFirstName', '')} {a.get('piLastName', '')}", 300),
                "description": clean(a.get("abstractText")),
                "url": f"https://www.nsf.gov/awardsearch/showAward?AWD_ID={a.get('id')}",
                "published": None, "deadline": iso_date(a.get("startDate")), "value": val, "currency": "USD",
            })
        if len(awards) < 25:
            break
        offset += 25
    return out


def us_nih() -> list[dict]:
    """US — NIH RePORTER projects starting in the last 30 days (no key)."""
    out, offset = [], 0
    lo = (TODAY - timedelta(days=30)).isoformat()
    while offset < 5000:
        data = http_json("https://api.reporter.nih.gov/v2/projects/search", body={
            "criteria": {"project_start_date": {"from_date": lo, "to_date": TODAY.isoformat()}},
            "include_fields": ["ApplId", "ProjectTitle", "Organization", "ContactPiName", "ProjectStartDate",
                               "AwardAmount", "AbstractText", "ProjectDetailUrl"],
            "offset": offset, "limit": 500})
        res = data.get("results") or []
        for p in res:
            org = (p.get("organization") or {})
            out.append({
                "id": f"nih:{p.get('appl_id')}", "kind": "funded_project", "source": "NIH", "country": "US",
                "title": clean(p.get("project_title"), 400),
                "buyer": clean(f"{org.get('org_name', '')} — PI {p.get('contact_pi_name', '')}", 300),
                "description": clean(p.get("abstract_text")), "url": p.get("project_detail_url") or "",
                "published": None, "deadline": iso_date(p.get("project_start_date")),
                "value": p.get("award_amount"), "currency": "USD"})
        if len(res) < 500:
            break
        offset += 500
    return out


def uk_ukri() -> list[dict]:
    """UK — UKRI Gateway to Research, projects starting recently (no key)."""
    out = []
    lo = (TODAY - timedelta(days=45)).isoformat()
    for page in range(1, 21):
        data, last = None, None
        for url, hdr in (("https://gtr.ukri.org/gtr/api/projects.json", {"Accept": "application/json"}),
                         ("https://gtr.ukri.org/api/projects", {"Accept": "application/vnd.rcuk.gtr.json-v7"})):
            try:
                data = http_json(url, params={"p": page, "s": 100, "sf": "pro.sd", "so": "D"}, headers=hdr, retries=1)
                break
            except Exception as e:  # noqa: BLE001
                last = e
        if data is None:
            raise last
        projs = data.get("project") or []
        stop = False
        for p in projs:
            fund = (p.get("fund") or {})
            start = iso_date(fund.get("start") or p.get("start"))
            if start and start < lo:
                stop = True
                continue
            out.append({
                "id": f"ukri:{p.get('id')}", "kind": "funded_project", "source": "UKRI", "country": "GB",
                "title": clean(p.get("title"), 400), "buyer": clean(p.get("leadOrganisationDepartment"), 300),
                "description": clean(p.get("abstractText")), "url": f"https://gtr.ukri.org/projects?ref={p.get('grantReference', '')}",
                "published": None, "deadline": start,
                "value": ((fund.get("valuePounds") or {}).get("amount") if isinstance(fund.get("valuePounds"), dict) else fund.get("valuePounds")),
                "currency": "GBP"})
        if stop or not projs:
            break
    return out


def us_usaspending_grants() -> list[dict]:
    """US — federal grants to non-profits/universities/local gov signed recently (USAspending, no key)."""
    body = {"filters": {"award_type_codes": ["02", "03", "04", "05"],
                        "time_period": [{"start_date": (TODAY - timedelta(days=30)).isoformat(),
                                         "end_date": TODAY.isoformat()}],
                        "award_amounts": [{"lower_bound": 200000}]},
            "subawards": False,
            "fields": ["Award ID", "Recipient Name", "Award Amount", "Description", "Start Date", "Awarding Agency",
                       "generated_internal_id"],
            "limit": 100, "page": 1, "sort": "Award Amount", "order": "desc"}
    out = []
    for page in range(1, 21):
        body["page"] = page
        data = http_json("https://api.usaspending.gov/api/v2/search/spending_by_award/", body=body)
        res = data.get("results") or []
        for a in res:
            out.append({
                "id": f"usas:{a.get('generated_internal_id')}", "kind": "funded_project", "source": "USAspending",
                "country": "US", "title": clean(a.get("Description"), 400) or clean(a.get("Award ID")),
                "buyer": clean(f"{a.get('Recipient Name', '')} (funder: {a.get('Awarding Agency', '')})", 300),
                "description": clean(a.get("Description")),
                "url": f"https://www.usaspending.gov/award/{a.get('generated_internal_id')}",
                "published": None, "deadline": iso_date(a.get("Start Date")), "value": a.get("Award Amount"),
                "currency": "USD"})
        if not (data.get("page_metadata") or {}).get("hasNext"):
            break
    return out


def canada_buys() -> list[dict]:
    """Canada federal — CanadaBuys open tender notices CSV (no key)."""
    text = http("https://canadabuys.canada.ca/opendata/pub/openTenderNotice-ouvertAvisAppelOffres.csv",
                timeout=180).decode("utf-8-sig", "replace")
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        g = lambda *ks: next((r[k] for k in r if k and any(x in k.lower() for x in ks) and r[k]), "")  # noqa: E731
        ref = g("referencenumber", "reference")
        dl = iso_date(g("tenderclosingdate", "closing"))
        if not ref or (dl and dl < TODAY.isoformat()):
            continue
        out.append({
            "id": f"canadabuys:{ref}", "kind": "tender", "source": "CanadaBuys", "country": "CA",
            "title": clean(g("title-titre-eng", "title-titre", "title"), 400),
            "buyer": clean(g("contractingentityname-nomentitcontractante-eng", "contractingentityname", "entity"), 300),
            "description": clean(g("tenderdescription-descriptionappeloffres-eng", "description")),
            "url": g("noticeurl-urlavis-eng", "noticeurl", "url"), "published": iso_date(g("publicationdate")),
            "deadline": dl, "value": None, "currency": "CAD",
            "cpv": [], "raw": json.dumps({"doc_urls": [g("noticeurl-urlavis-eng", "noticeurl")]})})
    return out


SOURCES = {
    "ted": ted, "uk_fts": uk_find_a_tender, "uk_cf": uk_contracts_finder, "boamp": fr_boamp,
    "worldbank": worldbank, "sam": us_sam, "cordis": cordis_horizon, "nsf": us_nsf,
    "nih": us_nih, "ukri": uk_ukri, "usaspending": us_usaspending_grants, "canadabuys": canada_buys,
}

# national connectors inherited from the v2 engine
from legacy import LEGACY, run_legacy  # noqa: E402

for _k in LEGACY:
    SOURCES[f"x_{_k}"] = (lambda k: (lambda: run_legacy(k)))(_k)
