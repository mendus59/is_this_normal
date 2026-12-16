"""Free, on demand (`itn ingest fix-pages`): find stored texts that are an error,
bot-check or script page instead of the document (see itn.pagecheck), and fetch the
real text again. Safe to re-run; texts that are already right are left alone.

- Executive documents: the Federal Register's text again, else GovInfo's copy.
- Laws: GovInfo's text again.
- When the real text is not available yet, the bad text is unlinked so the reader shows
  none, and the daily ingest keeps looking for it.

An item whose text changed has its score retired, so the Analyze run after this Ingest
scores it again, and its citations are extracted again (run `text-citations` after this).
Bad texts of other kinds (rulings) are only reported.
"""

import hashlib
import time
from concurrent.futures import ThreadPoolExecutor

from psycopg.types.json import Jsonb

from itn import db, http, pagecheck
from itn.http import get
from itn.ingest import congress_laws, federal_register

WORKERS = 16


def find_bad(conn, r2, deadline: float, log=print) -> tuple[list[tuple], list[tuple]]:
    """(artifacts, components) whose stored text is not a document, each with the reason."""
    arts = conn.execute("SELECT id, type, text_key, metadata FROM artifact WHERE text_key IS NOT NULL"
                        " ORDER BY id").fetchall()
    # A document's 'text' component shares the document's key, so it is checked as the document.
    comps = conn.execute("SELECT id, artifact_id, text_key FROM component"
                         " WHERE text_key IS NOT NULL AND kind <> 'text' ORDER BY id").fetchall()
    conn.commit()
    log(f"Checking {len(arts)} item texts and {len(comps)} opinion texts")

    def check(key):
        if time.monotonic() > deadline:
            return None
        return pagecheck.problem(r2.get_text(key)) or False

    with ThreadPoolExecutor(WORKERS) as pool:
        art_reasons = list(pool.map(check, [a[2] for a in arts]))
        comp_reasons = list(pool.map(check, [c[2] for c in comps]))
    unchecked = sum(1 for r in art_reasons + comp_reasons if r is None)
    if unchecked:
        log(f"  {unchecked} texts left unchecked (time budget); run again to finish")
    bad_arts = [(*a, r) for a, r in zip(arts, art_reasons) if r]
    bad_comps = [(*c, r) for c, r in zip(comps, comp_reasons) if r]
    return bad_arts, bad_comps


def refetch(client, typ: str, aid: str, metadata: dict) -> str | None:
    """The document's real text in the form ingest stores it, or None when unavailable."""
    if typ == "executive_document":
        status, text = federal_register.download_text(client, metadata)
        return text if status == "ok" else None
    if typ == "public_law":
        c, _, n = aid.removeprefix("pl/").partition("-")
        resp = get(client, congress_laws.GOVINFO_TEXT.format(c=c, n=n))
        if resp.is_success and not pagecheck.gpo_problem(resp.text, str(resp.url)):
            return congress_laws.law_text(resp.text)
    return None


def text_changed(conn, aid: str) -> None:
    """Score the item again and re-extract its citations from the new text."""
    db.unscore(conn, aid)
    conn.execute("DELETE FROM component WHERE artifact_id = %s AND kind = 'text'", (aid,))


def run(conn, r2, max_minutes: float = 95, log=print, ids: list[str] | None = None) -> int:
    """ids: items to treat as changed even though their stored text now looks right (one
    whose real text was stored by a run that stopped before recording it)."""
    deadline = time.monotonic() + max_minutes * 60
    bad_arts, bad_comps = find_bad(conn, r2, deadline, log)
    log(f"Texts that are a web page, not the document: {len(bad_arts)} items, {len(bad_comps)} opinions")
    for aid, typ, key, metadata, reason in bad_arts:
        log(f"  {aid} ({typ}): {reason}")
    for cid, aid, key, reason in bad_comps:
        log(f"  {cid}: {reason}; left as it was")
    fixed = unlinked = 0
    # The check above can take long enough for the server to drop an idle connection.
    with db.connect() as wconn, http.client() as client:
        for aid in ids or []:
            text_changed(wconn, aid)
            wconn.commit()
            log(f"  {aid}: marked to be scored again")
        for aid, typ, key, metadata, reason in bad_arts:
            if typ not in ("executive_document", "public_law"):
                log(f"  {aid}: no refetch for {typ}, left as it was")
                continue
            text = refetch(client, typ, aid, metadata or {})
            # Record the change before storing the text, so a run that stops part way
            # leaves the bad text in place to be found and fixed by the next run.
            text_changed(wconn, aid)
            if text:
                digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
                wconn.execute("UPDATE artifact SET text_sha256 = %s,"
                              " metadata = metadata || %s WHERE id = %s",
                              (digest, Jsonb({"text_pending": False}), aid))
                r2.put_text(key, text)
                fixed += 1
                log(f"  {aid}: real text stored")
            else:
                # Show no text rather than the page; ingest fetches it once it is posted.
                wconn.execute("UPDATE artifact SET text_key = NULL, text_sha256 = NULL,"
                              " metadata = (metadata - 'text_missing') || %s WHERE id = %s",
                              (Jsonb({"text_pending": True}), aid))
                unlinked += 1
                log(f"  {aid}: real text not available yet, unlinked for now")
            wconn.commit()
    log(f"Fixed {fixed} texts, unlinked {unlinked} until their text is posted")
    return fixed + unlinked
