"""Free: docket entries for the court cases behind the "paused by a court" flag, from
CourtListener's RECAP archive, so orders that never came out as opinions count too: a
preliminary injunction granted by a short order, or an appeals court's stay recorded on the
district docket ("ORDER of USCA ... granting motion for stay pending appeal").

Cases come from the GovInfo opinions `court-opinions` found (each GovInfo package is one
docket). RECAP holds the entries someone has bought from PACER or a court has sent, which for
cases against the President is usually most of them, but not always.

CourtListener allows this project's token about 50 requests an hour and 125 a day, so each
run spends at most REQUESTS_PER_RUN, re-checking the least recently checked cases first.
"""

import datetime as dt
import re
import time

import httpx

from itn import http, standing
from itn.config import require

API = "https://www.courtlistener.com/api/rest/v4"
SITE = "https://www.courtlistener.com"
REQUESTS_PER_RUN = 90
REQUEST_DELAY_SECONDS = 13     # stays under 5 a minute
RECHECK_DAYS = 3
ENTRIES_PER_CHECK = 40
_COURTS = {"ca13": "cafc"}   # GovInfo court code -> CourtListener id, where they differ
_PACKAGE = re.compile(r"^USCOURTS-(?P<court>[a-z0-9]+)-(?P<docket>.+)$")


def parse_package(package_id: str) -> tuple[str, str] | None:
    """(court, docket number) from a GovInfo package id: "USCOURTS-dcd-1_25-cv-01775" ->
    ("dcd", "1:25-cv-01775"); "USCOURTS-ca5-26-40024" -> ("ca5", "26-40024")."""
    m = _PACKAGE.match(package_id or "")
    if not m:
        return None
    court, docket = m.group("court"), m.group("docket")
    court = _COURTS.get(court, court)
    if court.startswith("ca"):
        # Appeals dockets: GovInfo pads the number ("25-01527"), CourtListener doesn't ("25-1527").
        docket = re.sub(r"-0+(\d)", r"-\1", docket)
    docket = re.sub(r"^(\d+)_", r"\1:", docket)
    return court, docket


class Budget(Exception):
    pass


class Client:
    def __init__(self, token: str, budget: int):
        self.http = http.client()
        self.http.headers["Authorization"] = f"Token {token}"
        self.left = budget

    def get(self, path: str, params: dict) -> dict:
        if self.left <= 0:
            raise Budget("request budget for this run spent")
        time.sleep(REQUEST_DELAY_SECONDS)
        self.left -= 1
        # Don't wait out an hourly limit; the next run carries on.
        resp = http.get(self.http, f"{API}/{path}/", params=params, attempts=3, max_wait=120)
        if resp.status_code == 429:
            raise Budget("CourtListener rate limit reached")
        if resp.status_code in (401, 403):
            raise Budget(f"CourtListener refused {path} ({resp.status_code}): {resp.text[:200]}")
        resp.raise_for_status()
        return resp.json()


def cases_due(conn) -> list[tuple[str, str, str, int | None]]:
    """GovInfo cases whose opinions are about an order, with their CourtListener docket when
    known, least recently checked first. Cases with a blocking opinion come first."""
    rows = conn.execute(
        "SELECT p.package_id, bool_or(p.outcome = 'blocked') AS blocked, d.docket_id, d.checked_at"
        " FROM court_opinion p LEFT JOIN court_docket d ON d.case_key = p.package_id"
        " WHERE jsonb_array_length(p.subjects) > 0"
        " GROUP BY p.package_id, d.docket_id, d.checked_at"
        " HAVING d.checked_at IS NULL OR d.checked_at < now() - make_interval(days => %s)"
        " ORDER BY d.checked_at NULLS FIRST, bool_or(p.outcome = 'blocked') DESC", (RECHECK_DAYS,)).fetchall()
    conn.commit()
    out = []
    for package, _, docket_id, _ in rows:
        parsed = parse_package(package)
        if parsed:
            out.append((package, parsed[0], parsed[1], docket_id))
    return out


def find_docket(cl: Client, court: str, number: str) -> tuple[int | None, str | None]:
    data = cl.get("dockets", {"court": court, "docket_number": number, "fields": "id,absolute_url,docket_number"})
    results = data.get("results") or []
    if not results:
        return None, None
    d = results[0]
    return d.get("id"), f"{SITE}{d['absolute_url']}" if d.get("absolute_url") else None


def entry_text(entry: dict) -> str:
    """An entry's description, or its documents' descriptions when the entry has none."""
    text = (entry.get("description") or "").strip()
    if not text:
        text = " ".join((d.get("description") or d.get("short_description") or "").strip()
                        for d in entry.get("recap_documents") or []).strip()
    return text


def run(conn, r2=None, max_minutes: float = 30, **_) -> int:
    # Re-read stored entries when the rules change; no requests needed.
    stale = conn.execute("SELECT case_key, entry_number, description FROM court_order WHERE rules_version <> %s",
                         (standing.DOCKET_RULES_VERSION,)).fetchall()
    for case_key, entry, text in stale:
        conn.execute("UPDATE court_order SET outcome = %s, rules_version = %s WHERE case_key = %s AND entry_number = %s",
                     (standing.docket_outcome(text), standing.DOCKET_RULES_VERSION, case_key, entry))
    conn.commit()
    if stale:
        print(f"Re-read {len(stale)} stored docket entries under rules {standing.DOCKET_RULES_VERSION}", flush=True)
    # Appeals cases looked up under GovInfo's padded number ("25-01527") before that was fixed.
    conn.execute("DELETE FROM court_docket WHERE docket_id IS NULL AND (court LIKE 'ca%%' AND docket_number ~ '-0')")
    conn.commit()
    cl = Client(require("COURTLISTENER_TOKEN"), REQUESTS_PER_RUN)
    deadline = time.monotonic() + max_minutes * 60
    cases = cases_due(conn)
    print(f"Court cases due a docket check: {len(cases)}", flush=True)
    checked = stored = 0
    try:
        for package, court, number, docket_id in cases:
            if time.monotonic() > deadline:
                break
            url = None
            if docket_id is None:
                try:
                    docket_id, url = find_docket(cl, court, number)
                except httpx.HTTPStatusError as err:
                    if err.response.status_code != 400:
                        raise
                    print(f"  {package}: CourtListener rejected the lookup ({court} {number})", flush=True)
                conn.execute(
                    "INSERT INTO court_docket (case_key, court, docket_number, docket_id, url, checked_at)"
                    " VALUES (%s, %s, %s, %s, %s, %s)"
                    " ON CONFLICT (case_key) DO UPDATE SET docket_id = EXCLUDED.docket_id, url = EXCLUDED.url,"
                    " checked_at = EXCLUDED.checked_at",
                    # A case not in RECAP counts as checked; a found one is marked once its entries are read.
                    (package, court, number, docket_id, url, None if docket_id else dt.datetime.now(dt.timezone.utc)))
                conn.commit()
                if docket_id is None:
                    print(f"  {package}: not in RECAP", flush=True)
                    continue
            data = cl.get("docket-entries", {"docket": docket_id, "order_by": "-date_filed",
                                             "page_size": ENTRIES_PER_CHECK})
            for entry in data.get("results") or []:
                text = entry_text(entry)
                number_ = str(entry.get("entry_number") or entry.get("id"))
                if not text:
                    continue
                outcome = standing.docket_outcome(text)
                conn.execute(
                    "INSERT INTO court_order (case_key, entry_number, date_filed, description, outcome, rules_version)"
                    " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (case_key, entry_number) DO UPDATE SET"
                    " date_filed = EXCLUDED.date_filed, description = EXCLUDED.description,"
                    " outcome = EXCLUDED.outcome, rules_version = EXCLUDED.rules_version",
                    (package, number_, entry.get("date_filed"), text[:4000], outcome, standing.DOCKET_RULES_VERSION))
                stored += 1
                if outcome:
                    print(f"  {package} #{number_} {entry.get('date_filed')}: {outcome}: {text[:140]}", flush=True)
            conn.execute("UPDATE court_docket SET checked_at = now() WHERE case_key = %s", (package,))
            conn.commit()
            checked += 1
    except (Budget, httpx.HTTPError) as err:
        print(f"Stopping: {err}", flush=True)
    finally:
        cl.http.close()
    print(f"Checked {checked} dockets; stored {stored} entries; {cl.left} requests left", flush=True)
    return stored
