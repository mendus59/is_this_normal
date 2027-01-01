"""Split each ruling's text into its opinions by their opening lines (`itn ingest opinion-split`).

The sources split rulings into opinions in different ways, and some got it wrong:

* preliminary prints were stored as a cover page ("PRELIMINARY PRINT ...") followed by one
  text holding the syllabus, the Court's opinion and every concurrence and dissent;
* some bulk-source rulings left a dissent inside the Court's opinion or inside another
  dissent (Iqbal, Windsor);
* a byline broken over two lines split an opinion in two and named the wrong author
  (Heller's Breyer dissent was filed under "Souter").

Every opinion the Court prints opens with a line of its own: "Justice Kennedy delivered
the opinion of the Court.", "Per Curiam.", or "Justice Souter, with whom Justice Stevens
... join, dissenting." This module finds those lines and re-cuts the texts there. It is a
pure function of the stored texts, so it is applied when rulings are loaded and, for
rulings already stored, by the repair job below.
"""

import re
import time
from concurrent.futures import ThreadPoolExecutor

from itn import db, ids
from itn.extract import citations

_JUSTICE = r"(?:Mr\.\s+|Ms\.\s+|Me\.\s+)?(?:Chief\s+Justice|CHIEF\s+JUSTICE|Justice|JUSTICE|J\s?USTICE)"
_NAME = r"(?P<name>[A-Z][A-Za-z’'-]+(?:\s+[A-Z][A-Za-z’'-]+)?)"
_ABBR = r"\b(?:Mr|Mrs|Ms|Me|J|JJ|C)\."   # periods inside a byline ("with whom Mr. Justice Harlan")
# A separate opinion's opening line, which may wrap: "Justice Alito, with whom Justice
# Thomas joins, and with whom Justice\nGorsuch joins as to Part I, dissenting."
SEPARATE = re.compile(
    rf"^{_JUSTICE}\s+{_NAME}\s*,(?P<rest>(?:[^.]|{_ABBR}){{0,500}}?\b(?:concurring|dissenting)\b(?:[^.]|{_ABBR}){{0,250}}\.)"
    r"(?:\s*[*†\d]{1,2})?[ \t]*$", re.M)
COURT = re.compile(
    rf"^{_JUSTICE}\s+{_NAME}\s+(?P<how>delivered\s+the\s+opinion\s+of\s+the\s+Court|announced\s+the\s+judgment\s+of\s+the\s+Court)"
    r"|^(?P<pc>PER\s+CURIAM|Per\s+Curiam)\.?[ \t]*$", re.M)
COVER = re.compile(r"\A[^\n]{0,40}\n?(?:[^\n]{0,60}\n)?\s*PRELIMINARY PRINT\b")
COVER_MAX = 3000
# Text before the Court's opinion in the first stored part (counsel, the syllabus, a print's
# page-proof notice) is a preamble when it is short; a long one is an opinion whose opening
# line has an unusual form, so it keeps its place.
PREAMBLE_MAX = 12_000
PREAMBLE_MIN = 200           # less is a page-proof notice, not worth a part of its own
# A part this short that is only the start of a byline was cut off in the middle of it.
FRAGMENT_MAX = 300
READERS = 8
# The end of one opinion filed at the top of the next (it began partway down a page): at
# most a printed page, and only when the next opinion's opening line follows it.
MISPLACED_MAX = 4500


def _title(name: str) -> str:
    name = " ".join(name.split())
    return name.title() if name.isupper() else name


def _opening(m: re.Match) -> tuple[str, str]:
    """(kind, author) from an opening line."""
    if m.re is COURT:
        if m["pc"]:
            return "majority", "Per Curiam"
        return ("plurality" if m["how"].lower().startswith("announced") else "majority"), _title(m["name"])
    rest = " ".join(m["rest"].split()).lower()
    if "concurring" in rest and "dissenting" in rest:
        kind = "concurrence_in_part"
    elif "dissenting" in rest:
        kind = "dissent"
    else:
        kind = "concurrence"
    return kind, _title(m["name"])


def openings(text: str) -> list[tuple[int, str, str]]:
    """(position, kind, author) of every opinion's opening line in `text`."""
    found = {}
    for rx in (COURT, SEPARATE):
        for m in rx.finditer(text):
            if m.start() not in found:
                found[m.start()] = (m.end(), *_opening(m))
    out, end = [], -1
    for p in sorted(found):
        if p >= end:                  # not a line inside an earlier opening line
            e, k, a = found[p]
            out.append((p, k, a))
            end = e
    return out


_TITLES = {"mr", "mrs", "ms", "me", "chief", "justice", "the", "per", "curiam"}


def _same(a: str | None, b: str | None) -> bool:
    """Same Justice: the stored author and the byline share a first or last name word
    (stored names can carry scraps: "Breyer V", "Scalia Justice Breyer")."""
    if a and b and a.strip().lower() == b.strip().lower():
        return True
    words = lambda s: {w for w in re.findall(r"[a-z’'-]{3,}", (s or "").lower()) if w not in _TITLES}  # noqa: E731
    x, y = words(a), words(b)
    return bool(x & y)


def resplit(parts: list[tuple[str, str | None, str]]) -> list[tuple[str, str | None, str]]:
    """[(kind, author, text), ...] of one ruling, re-cut at each opinion's opening line."""
    parts = [(k, a, t or "") for k, a, t in parts]
    # A print's cover page is not an opinion.
    parts = [p for p in parts if not (COVER.match(p[2]) and len(p[2]) < COVER_MAX)] or parts
    # A byline cut in two: put its first half back in front of the rest.
    joined: list[list] = []
    for k, a, t in parts:
        last = joined[-1][2].strip() if joined else ""
        if last and len(last) < FRAGMENT_MAX and not openings(last) and re.match(_JUSTICE, last) \
                and not last.endswith(".") and not re.search(r"concur|dissent", last, re.I):
            joined[-1] = [k, a or joined[-1][1], joined[-1][2].rstrip() + "\n" + t.lstrip()]
        else:
            joined.append([k, a, t])
    out: list[list] = []
    for n, (kind, author, text) in enumerate(joined):
        marks = [(p, k, a) for p, k, a in openings(text) if text[:p].strip()]
        if n == 0 and marks and len(text[:marks[0][0]].strip()) < PREAMBLE_MIN:
            # A caption line or page-proof notice opens the first opinion.
            if author is None:
                kind, author = (kind if kind != "other" else marks[0][1]), marks[0][2]
            marks = marks[1:]
        head = text[:marks[0][0]] if marks else text
        top = openings(text[:600])
        own = bool(top) and not text[:top[0][0]].strip()
        if own:
            # The part opens with its own opening line: that line names it.
            k0, a0 = top[0][1], top[0][2]
            if author is None or not _same(author, a0):
                keep = kind in ("majority", "unanimous", "per_curiam") and k0 == "majority"
                kind, author = (kind if keep else k0), a0
        if head.strip():
            if own:
                out.append([kind, author, head.strip(), True])
            elif out and n > 0 and marks and len(head) <= MISPLACED_MAX:
                out[-1][2] = out[-1][2].rstrip() + "\n" + head.strip()      # the end of the last opinion
            elif marks and len(head) <= PREAMBLE_MAX and any(m[1] in ("majority", "plurality") for m in marks):
                out.append(["syllabus", None, head.strip(), True])
            else:
                out.append([kind, author, head.strip(), False])
        for i, (p, k, a) in enumerate(marks):
            end = marks[i + 1][0] if i + 1 < len(marks) else len(text)
            out.append([k, a, text[p:end].strip(), True])
    # One opinion stored page by page: parts with the same kind and author, where the later
    # one does not open with an opening line of its own, are one opinion.
    merged: list[list] = []
    for k, a, t, opens in out:
        if merged and not opens and k == merged[-1][0] and a and _same(a, merged[-1][1]):
            merged[-1][2] = merged[-1][2].rstrip() + "\n" + t.lstrip()
        else:
            merged.append([k, a, t, opens])
    return [(k, a, t) for k, a, t, _ in merged if t]


def changed(old, new) -> bool:
    """True when the opinions differ in number, kind, text or a named author (an author
    only filled in where none was stored does not count)."""
    if len(old) != len(new):
        return True
    for (k0, a0, t0), (k1, a1, t1) in zip(old, new):
        if k0 != k1 or " ".join(t0.split()) != " ".join(t1.split()) or (a0 and not _same(a0, a1)):
            return True
    return False


def components(aid: str, comps: list[tuple[dict, str]]) -> list[tuple[dict, str]]:
    """A loader's [(component row, text), ...] for one ruling, re-cut where needed. Rows
    keep their joined_by when the same Justice's opinion is still there."""
    old = [(c["kind"], c.get("author"), t or "") for c, t in comps]
    new = resplit(old)
    if not changed(old, new):
        return comps
    joined = {(c.get("author") or "").lower(): c.get("joined_by") or [] for c, _ in comps}
    return [({"id": ids.component(aid, i, k), "artifact_id": aid, "kind": k, "author": a,
              "joined_by": joined.get((a or "").lower(), []), "ord": i, "text_key": None}, t)
            for i, (k, a, t) in enumerate(new)]


# ---- repair of rulings already stored ----------------------------------------------------

def run(conn, r2, max_minutes: float = 95, dry_run: bool = False, ids_only: list[str] | None = None,
        log=print) -> int:
    """Free: re-cut stored rulings whose opinions were split wrongly. Rewrites their
    components, texts and citations (so their citation checks start afresh). Safe to re-run."""
    deadline = time.monotonic() + max_minutes * 60
    q = ("SELECT a.id, a.effective_date, c.kind, c.author, c.text_key FROM component c"
         " JOIN artifact a ON a.id = c.artifact_id WHERE a.type = 'scotus_case'")
    params: list = []
    if ids_only:
        q += " AND a.id = ANY(%s)"; params.append(ids_only)
    cases: dict[str, list] = {}
    for aid, day, kind, author, key in conn.execute(q + " ORDER BY a.id, c.ord", params).fetchall():
        cases.setdefault(aid, []).append((day, kind, author, key))
    conn.commit()
    fixed = 0

    def plan(item):
        aid, comps = item
        if time.monotonic() > deadline or not all(c[3] for c in comps):
            return aid, comps, None, None
        old = [(k, a, r2.get_text(key) or "") for _, k, a, key in comps]
        new = resplit(old)
        return aid, comps, old, (new if changed(old, new) else None)

    # Texts are read in parallel; each ruling is written on a fresh connection, because the
    # server drops one left open through a long run.
    with ThreadPoolExecutor(READERS) as pool:
        for aid, comps, old, new in pool.map(plan, cases.items()):
            if new is None:
                continue
            fixed += 1
            log(f"  {aid}: {' | '.join(f'{k}:{a}' for k, a, _ in old)}  ->  {' | '.join(f'{k}:{a}' for k, a, _ in new)}")
            if dry_run:
                continue
            with db.connect() as c:
                texts = write(c, r2, aid, comps[0][0], new)
                c.commit()
            # Texts go up only once the database holds the new opinions: a new opinion's key
            # can be an old one's, and a failed write must not leave the old rows reading it.
            for key, text in texts:
                r2.put_text(key, text)
    if time.monotonic() > deadline:
        log("Time budget reached; the next run picks up the rest")
    log(f"Rulings re-split{' (dry run, nothing written)' if dry_run else ''}: {fixed}")
    return fixed


_KEPT = ("SELECT c.to_artifact, c.pinpoint, c.raw_text, c.context_snippet, u.analysis_id, u.first_verdict,"
         " u.second_verdict, u.second_analysis, u.verdict, u.reason, u.quote_found, c.id"
         " FROM citation c JOIN component f ON f.id = c.from_component"
         " JOIN citation_use u ON u.citation_id = c.id WHERE f.artifact_id = %s ORDER BY f.ord, c.id")


def write(conn, r2, aid: str, day, parts) -> list[tuple[str, str]]:
    """Replace a ruling's opinions and their citations. A citation whose passage is
    unchanged (same authority, pinpoint, wording and surrounding text) keeps its check, and
    notes on it keep pointing at it; the rest are checked afresh by the next citation run.
    Returns the (R2 key, text) pairs for the caller to upload after committing."""
    kept: dict[tuple, list] = {}
    for r in conn.execute(_KEPT, (aid,)).fetchall():
        kept.setdefault(tuple(r[:4]), []).append(r)
    conn.execute("DELETE FROM component WHERE artifact_id = %s", (aid,))
    texts: list[tuple[str, str]] = []
    for i, (kind, author, text) in enumerate(parts):
        comp = {"id": ids.component(aid, i, kind), "artifact_id": aid, "kind": kind, "author": author,
                "joined_by": [], "ord": i, "text_key": None}
        if r2 is not None:
            comp["text_key"] = ids.component_text_key(comp["id"])
            texts.append((comp["text_key"], text))
        db.upsert_component(conn, comp)
        db.replace_citations(conn, comp["id"], citations.EXTRACTOR,
                             citations.extract(text, day.isoformat() if day else None))
    conn.execute("UPDATE artifact SET metadata = jsonb_set(coalesce(metadata, '{}'), '{opinions}', to_jsonb(%s::int))"
                 " WHERE id = %s", (len(parts), aid))
    if kept:
        carry(conn, aid, kept)
    return texts


def carry(conn, aid: str, kept: dict[tuple, list]) -> None:
    moved: dict[str, str] = {}
    rows = []
    for (cid, *key) in conn.execute(
            "SELECT c.id, c.to_artifact, c.pinpoint, c.raw_text, c.context_snippet FROM citation c"
            " JOIN component f ON f.id = c.from_component WHERE f.artifact_id = %s ORDER BY f.ord, c.id",
            (aid,)).fetchall():
        old = kept.get(tuple(key))
        if old:
            r = old.pop(0)
            rows.append((cid, *r[4:11]))
            moved[str(r[11])] = str(cid)
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO citation_use (citation_id, analysis_id, first_verdict, second_verdict, second_analysis,"
            " verdict, reason, quote_found) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING", rows)
    # Notes on flagged citations are keyed by citation id.
    for an_id, out in conn.execute(
            "SELECT id, output FROM analysis WHERE kind = 'citation_note' AND subject_id = %s", (aid,)).fetchall():
        if not isinstance(out, dict):
            continue
        notes = {moved[k]: v for k, v in (out.get("notes") or {}).items() if k in moved}
        cites = sorted(int(moved[str(c)]) for c in out.get("cites") or [] if str(c) in moved)
        from psycopg.types.json import Jsonb
        conn.execute("UPDATE analysis SET output = %s WHERE id = %s",
                     (Jsonb({**out, "notes": notes, "cites": cites}), an_id))
