"""Free: federal court opinions on GovInfo (USCOURTS) that name a recent presidential order,
and what each one decided about the order it is about, read from its conclusion by rule.

Feeds the "paused by a court" flag. GovInfo carries the opinions courts choose to publish
there, not every docket order, so the flag can lag or miss a ruling; the site says so.
Search uses the api.data.gov key (DATA_GOV_API_KEY); PDFs come from GovInfo's public
content links.
"""

import datetime as dt
import io
import time

import httpx
from psycopg.types.json import Jsonb
from pypdf import PdfReader

from itn import http, standing
from itn.analyze.presort import routine_reason
from itn.config import require

SEARCH = "https://api.govinfo.gov/search"
CONTENT_PDF = "https://www.govinfo.gov/content/pkg/{package}/pdf/{granule}.pdf"
# Orders signed within this many days are searched; older ones only if an opinion was found before.
RECENT_DAYS = 4 * 365
RECHECK_DAYS = 7
PAGE_SIZE = 25
SEARCH_DELAY_SECONDS = 4.0   # api.data.gov allows 1,000 requests an hour


def query_for(artifact_id: str, metadata: dict) -> str | None:
    """GovInfo search for opinions naming the order by number, in the usual citation forms."""
    if artifact_id.startswith("eo/"):
        n = artifact_id.split("/", 1)[1]
        forms = [f'"Executive Order {n}"', f'"Order No. {n}"', f'"EO {n}"', f'"E.O. {n}"']
    elif metadata.get("proclamation_number"):
        n = metadata["proclamation_number"]
        forms = [f'"Proclamation {n}"', f'"Proclamation No. {n}"', f'"Proc. No. {n}"']
    else:
        return None
    return f"collection:(USCOURTS) AND ({' OR '.join(forms)})"


def todo(conn) -> list[tuple[str, dict]]:
    """Orders due a search: recent executive orders and non-routine proclamations, and any
    order an opinion was found for before, least recently searched first."""
    since = dt.date.today() - dt.timedelta(days=RECENT_DAYS)
    rows = conn.execute(
        "SELECT a.id, a.subtype, a.title, a.metadata FROM artifact a"
        " LEFT JOIN court_search s ON s.artifact_id = a.id"
        " WHERE a.type = 'executive_document' AND a.in_scope"
        " AND a.subtype IN ('executive_order', 'proclamation')"
        " AND (a.effective_date >= %s OR coalesce(s.found, 0) > 0)"
        " AND (s.searched_at IS NULL OR s.searched_at < now() - make_interval(days => %s))"
        " ORDER BY s.searched_at NULLS FIRST, a.effective_date DESC", (since, RECHECK_DAYS)).fetchall()
    conn.commit()
    return [(aid, meta or {}) for aid, subtype, title, meta in rows
            if subtype == "executive_order" or not routine_reason(subtype, title)]


def search(client: httpx.Client, key: str, query: str) -> list[dict]:
    resp = client.post(SEARCH, params={"api_key": key}, json={
        "query": query, "pageSize": PAGE_SIZE, "offsetMark": "*",
        "sorts": [{"field": "publishdate", "sortOrder": "DESC"}]})
    if resp.status_code == 429:
        raise RuntimeError("GovInfo rate limit reached")
    resp.raise_for_status()
    return resp.json().get("results", [])


def pdf_text(client: httpx.Client, url: str) -> str | None:
    resp = http.get(client, url)
    if resp.is_error or not resp.content.startswith(b"%PDF"):
        return None
    try:
        return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(resp.content)).pages)
    except Exception as err:   # a malformed PDF is skipped, not fatal
        print(f"Could not read {url}: {err}", flush=True)
        return None


def order_ids(conn) -> dict[tuple, str]:
    """("eo", n) / ("proc", n) -> artifact id, for resolving the orders an opinion names."""
    out = {}
    for aid, meta in conn.execute(
            "SELECT id, metadata FROM artifact WHERE type = 'executive_document'"
            " AND subtype IN ('executive_order', 'proclamation')").fetchall():
        if aid.startswith("eo/"):
            out[("eo", int(aid.split("/")[1]))] = aid
        elif (meta or {}).get("proclamation_number"):
            out[("proc", int(meta["proclamation_number"]))] = aid
    conn.commit()
    return out


def run(conn, r2=None, max_minutes: float = 30, **_) -> int:
    key = require("DATA_GOV_API_KEY")
    deadline = time.monotonic() + max_minutes * 60
    items = todo(conn)
    ids = order_ids(conn)
    print(f"Orders due a court-opinion search: {len(items)}", flush=True)
    known = {g for (g,) in conn.execute("SELECT granule_id FROM court_opinion WHERE rules_version = %s",
                                        (standing.COURT_RULES_VERSION,)).fetchall()}
    conn.commit()
    searched = new = 0
    with http.client() as client:
        for aid, meta in items:
            if time.monotonic() > deadline:
                print(f"Time budget reached; {len(items) - searched} orders left for the next run", flush=True)
                break
            query = query_for(aid, meta)
            if not query:
                continue
            time.sleep(SEARCH_DELAY_SECONDS)
            try:
                results = search(client, key, query)
            except (httpx.HTTPError, RuntimeError) as err:
                print(f"GovInfo search failed at {aid}: {err}; stopping for this run", flush=True)
                break
            searched += 1
            for r in results:
                granule, package = r.get("granuleId"), r.get("packageId")
                if not granule or not package or granule in known:
                    continue
                url = CONTENT_PDF.format(package=package, granule=granule)
                text = pdf_text(client, url)
                if text is None:
                    continue
                subjects = [ids[t] for t in standing.subject_orders(text) if t in ids]
                outcome, quote = standing.court_outcome(text) if subjects else (None, "")
                conn.execute(
                    "INSERT INTO court_opinion (granule_id, package_id, court, title, date_issued, url, subjects,"
                    " outcome, quote, rules_version) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                    " ON CONFLICT (granule_id) DO UPDATE SET subjects = EXCLUDED.subjects, outcome = EXCLUDED.outcome,"
                    " quote = EXCLUDED.quote, rules_version = EXCLUDED.rules_version, fetched_at = now()",
                    (granule, package, ", ".join(r.get("governmentAuthor") or []) or None, r.get("title"),
                     r.get("dateIssued"), url, Jsonb(subjects), outcome, quote, standing.COURT_RULES_VERSION))
                known.add(granule)
                new += 1
                if outcome and subjects:
                    print(f"  {r.get('dateIssued')} {r.get('title', '')[:60]}: {outcome} {subjects[:2]}", flush=True)
            conn.execute(
                "INSERT INTO court_search (artifact_id, searched_at, found) VALUES (%s, now(), %s)"
                " ON CONFLICT (artifact_id) DO UPDATE SET searched_at = now(), found = EXCLUDED.found",
                (aid, len(results)))
            conn.commit()
    print(f"Searched {searched} orders; read {new} new opinions", flush=True)
    return new
