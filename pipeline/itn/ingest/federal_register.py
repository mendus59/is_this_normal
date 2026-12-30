"""Presidential documents (executive orders, proclamations, memoranda, ...) from the
Federal Register API. No API key needed. https://www.federalregister.gov/developers

Queries one year at a time because the API stops paginating past 10,000 results.
"""

import datetime as dt
import re
import time
from collections.abc import Iterator

import httpx
from psycopg.types.json import Jsonb

from itn import db, http, ids, pagecheck
from itn.config import SCOPE_START
from itn.http import get

API = "https://www.federalregister.gov/api/v1/documents.json"
SOURCE = "federal_register"
FIELDS = [
    "document_number", "title", "type", "subtype", "executive_order_number",
    "signing_date", "publication_date", "html_url", "pdf_url", "raw_text_url", "abstract",
    "citation", "president", "disposition_notes", "proclamation_number",
]


def _slug(value: str | None) -> str | None:
    return re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_") if value else None


# GovInfo serves the same GPO text page as raw_text_url, which redirects there; it is the
# fallback when the Federal Register sends automated clients to its bot check instead.
GOVINFO_TEXT = "https://www.govinfo.gov/content/pkg/FR-{date}/html/{number}.htm"
_RAW_DATE = re.compile(r"/full_text/text/(\d{4})/(\d{2})/(\d{2})/")


def govinfo_url(metadata: dict) -> str | None:
    """GovInfo's copy of a document's text, dated by its raw_text_url (the publication date)."""
    m = _RAW_DATE.search(metadata.get("raw_text_url") or "")
    number = metadata.get("fr_document_number")
    return GOVINFO_TEXT.format(date="-".join(m.groups()), number=number) if m and number else None


def download_text(client: httpx.Client, metadata: dict) -> tuple[str, str | None]:
    """("ok", text), ("missing", None) when there is no plain-text rendition, or
    ("pending", None) when every source answered with an error or a page that is not
    the document (bot check, error page), so the text is fetched again on a later run."""
    status = "missing"
    for url in (metadata.get("raw_text_url"), govinfo_url(metadata)):
        if not url:
            continue
        resp = get(client, url)
        if resp.status_code == 404:
            continue
        if resp.is_error:
            # Still rate limited after retries.
            print(f"{resp.status_code} for {url}; trying the next source", flush=True)
            status = "pending"
            continue
        if reason := pagecheck.gpo_problem(resp.text, str(resp.url)):
            print(f"{url} did not return the document ({reason}); trying the next source", flush=True)
            status = "pending"
            continue
        return "ok", resp.text
    return status, None


# Pause between plain-text downloads so a full backfill stays under the site's rate limit.
TEXT_DELAY_SECONDS = 1.0


def fetch_year(client: httpx.Client, year: int) -> Iterator[dict]:
    params: list[tuple[str, str | int]] = [
        ("per_page", 1000),
        ("order", "oldest"),
        ("conditions[type][]", "PRESDOCU"),
        ("conditions[signing_date][gte]", f"{year}-01-01"),
        ("conditions[signing_date][lte]", f"{year}-12-31"),
    ] + [("fields[]", f) for f in FIELDS]
    url: str | None = API
    while url:
        resp = get(client, url, params=params if url == API else None)
        if resp.is_error:
            raise RuntimeError(
                f"Federal Register API returned {resp.status_code} for {year}: {resp.text[:1000]}"
            )
        page = resp.json()
        yield from page.get("results", [])
        url = page.get("next_page_url")


def is_order_correction(doc: dict) -> bool:
    """A correction notice printed under an executive order's own number (C1-2009-31418 for
    EO 13526). It would take the order's place, because an order's ID is its number."""
    return bool(doc.get("executive_order_number")) and (doc.get("title") or "").startswith("Correction")


def to_artifact(doc: dict) -> dict:
    """Map one Federal Register result to an artifact row."""
    subtype = _slug(doc.get("subtype")) or "other"
    eo_number = doc.get("executive_order_number")
    artifact_id = (
        ids.executive_order(eo_number)
        if subtype == "executive_order" and eo_number
        else ids.presidential_document(doc["document_number"])
    )
    effective = doc.get("signing_date") or doc.get("publication_date")
    sources = [
        {"label": "Federal Register", "url": doc["html_url"]},
        *([{"label": "PDF", "url": doc["pdf_url"]}] if doc.get("pdf_url") else []),
    ]
    president = doc.get("president") or {}
    return {
        "id": artifact_id,
        "type": "executive_document",
        "subtype": subtype,
        "title": doc["title"],
        "effective_date": effective,
        "in_scope": bool(effective and effective >= SCOPE_START),
        "closure_depth": 0,
        "sources": sources,
        "official_summary": doc.get("abstract"),
        "text_key": None,
        "text_sha256": None,
        "metadata": {
            "fr_document_number": doc["document_number"],
            "fr_citation": doc.get("citation"),
            "executive_order_number": eo_number,
            "president": president.get("name") if isinstance(president, dict) else president,
            "disposition_notes": doc.get("disposition_notes"),
            "proclamation_number": doc.get("proclamation_number"),
            "raw_text_url": doc.get("raw_text_url"),
        },
    }


NOTE_FIELDS = ["document_number", "disposition_notes", "proclamation_number"]


def refresh_notes(conn, client: httpx.Client) -> int:
    """Bring every document's disposition notes ("Revoked by: EO 14009") and proclamation
    number up to date. The notes of an old order change when a later one revokes it, but the
    daily run only re-reads the current year. One request per year, no text downloads."""
    rows = conn.execute("SELECT id, metadata->>'fr_document_number', metadata->>'disposition_notes',"
                        " metadata->>'proclamation_number' FROM artifact WHERE type = 'executive_document'").fetchall()
    conn.commit()
    by_number = {num: (aid, notes, proc) for aid, num, notes, proc in rows if num}
    changed = 0
    for year in range(int(SCOPE_START[:4]), dt.date.today().year + 1):
        params: list[tuple[str, str | int]] = [
            ("per_page", 1000), ("conditions[type][]", "PRESDOCU"),
            ("conditions[signing_date][gte]", f"{year}-01-01"), ("conditions[signing_date][lte]", f"{year}-12-31"),
        ] + [("fields[]", f) for f in NOTE_FIELDS]
        url: str | None = API
        while url:
            resp = get(client, url, params=params if url == API else None)
            if resp.is_error:
                print(f"Federal Register notes for {year}: {resp.status_code}; skipped", flush=True)
                break
            page = resp.json()
            for doc in page.get("results", []):
                have = by_number.get(doc.get("document_number"))
                if not have:
                    continue
                aid, notes, proc = have
                new_notes, new_proc = doc.get("disposition_notes"), doc.get("proclamation_number")
                if (new_notes or None) != (notes or None) or (str(new_proc) if new_proc else None) != proc:
                    conn.execute("UPDATE artifact SET metadata = metadata || %s, updated_at = now() WHERE id = %s",
                                 (Jsonb({"disposition_notes": new_notes, "proclamation_number": new_proc}), aid))
                    changed += 1
            url = page.get("next_page_url")
        conn.commit()
    print(f"Federal Register notes refreshed: {changed} documents changed", flush=True)
    return changed


def run(conn, r2=None, since_year: int | None = None, fetch_text: bool = True) -> int:
    """Ingest from since_year (or the stored cursor, or 2000) through the current year."""
    cursor = db.get_cursor(conn, SOURCE) or {}
    start = since_year or cursor.get("next_year") or int(SCOPE_START[:4])
    this_year = dt.date.today().year
    count = 0
    with http.client() as client:
        for year in range(start, this_year + 1):
            for doc in fetch_year(client, year):
                if is_order_correction(doc):
                    continue
                artifact = to_artifact(doc)
                raw_url = artifact["metadata"].get("raw_text_url")
                # A stored correction notice counts as no text, so the order itself replaces it.
                has_text = conn.execute(
                    "SELECT text_key IS NOT NULL AND NOT (subtype = 'executive_order' AND title LIKE 'Correction%%')"
                    " FROM artifact WHERE id = %s", (artifact["id"],)
                ).fetchone()
                if fetch_text and r2 and raw_url and not (has_text and has_text[0]):
                    time.sleep(TEXT_DELAY_SECONDS)
                    status, text = download_text(client, artifact["metadata"])
                    if status == "missing":
                        # Older documents often have no plain-text rendition; keep the PDF link.
                        artifact["metadata"]["text_missing"] = True
                    elif status == "pending":
                        print(f"{artifact['id']}: text deferred to a later run", flush=True)
                        artifact["metadata"]["text_pending"] = True
                    else:
                        key = ids.text_key(artifact["id"])
                        artifact["text_key"] = key
                        artifact["text_sha256"] = r2.put_text(key, text)
                        artifact["metadata"]["text_pending"] = False
                        if has_text:
                            # Scored before its text arrived: score it again with the text.
                            db.unscore(conn, artifact["id"])
                db.upsert_artifact(conn, artifact)
                # Commit per document: rate-limit backoff can outlast the database's
                # idle-in-transaction timeout.
                conn.commit()
                count += 1
            # Re-scan the current year every run so late publications are picked up.
            db.set_cursor(conn, SOURCE, {"next_year": min(year + 1, this_year)})
            conn.commit()
            print(f"{year}: done ({count} documents so far)", flush=True)
        refresh_notes(conn, client)
    return count
