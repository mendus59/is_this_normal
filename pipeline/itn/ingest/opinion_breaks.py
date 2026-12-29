"""Put an opinion's last lines back where they belong (`itn ingest opinion-breaks`).

In the bound volumes and preliminary prints a concurrence or dissent can begin partway
down a page. That page carries the new opinion's running head, so splitting by page filed
the end of the opinion before it ("It is so ordered.") at the top of the new one. The
new opinion's opening line ("Justice Kagan, with whom Justice Ginsburg joins,
concurring.") marks the real break.
"""

import re
import time
from concurrent.futures import ThreadPoolExecutor

from itn import db
from itn.extract import citations

SEPARATE = ("concurrence", "concurrence_in_part", "dissent", "plurality", "other")
SINCE = "2014-01-01"  # no older ruling was loaded from these PDFs
# One printed page: a break further in is a quotation, not the opinion's opening line.
MAX_HEAD = 4500
WORKERS = 8
_OPENING = re.compile(
    r"^(?:Mr\. |Ms\. )?(?:Chief\s+Justice|Justice)\s+(?P<name>[A-Z][\w’'-]+)\s*,"
    r"(?P<rest>[^.]{0,500}?\b(?:concurring|dissenting)\b[^.]{0,250}\.(?:\s*[*†\d]{1,2})?[ \t]*(?:\n|$))",
    re.M | re.I)


def break_at(text: str, author: str | None) -> int:
    """Where the separate opinion really starts in its stored text; 0 when at the top."""
    for m in _OPENING.finditer(text[:MAX_HEAD + 800]):
        if m.start() > MAX_HEAD:
            break
        if text[m.start()] in "JCM" and (not author or m["name"].lower() == author.split()[-1].lower()):
            return m.start()
    return 0


def rejoin(parts: list[tuple[str, str | None, str]]) -> list[str]:
    """Texts of [(kind, author, text), ...] with each misplaced ending moved back."""
    texts = [text for _, _, text in parts]
    for i in range(1, len(parts)):
        kind, author, _ = parts[i]
        cut = break_at(texts[i], author) if kind in SEPARATE else 0
        if cut and texts[i][:cut].strip():
            texts[i - 1] = texts[i - 1].rstrip() + "\n" + texts[i][:cut].strip()
            texts[i] = texts[i][cut:]
    return texts


def run(conn, r2, max_minutes: float = 95, log=print) -> int:
    """Free: repair texts already stored. Safe to re-run."""
    deadline = time.monotonic() + max_minutes * 60
    cases: dict[str, list] = {}
    for aid, day, cid, kind, author, key in conn.execute(
            "SELECT a.id, a.effective_date, c.id, c.kind, c.author, c.text_key"
            " FROM component c JOIN artifact a ON a.id = c.artifact_id"
            " WHERE a.type = 'scotus_case' AND a.effective_date >= %s AND c.text_key IS NOT NULL"
            " ORDER BY a.id, c.ord", (SINCE,)).fetchall():
        cases.setdefault(aid, []).append((day, cid, kind, author, key))
    conn.commit()

    def check(item):
        aid, comps = item
        if time.monotonic() > deadline or not any(c[2] in SEPARATE for c in comps[1:]):
            return aid, []
        old = [r2.get_text(c[4]) or "" for c in comps]
        new = rejoin([(c[2], c[3], t) for c, t in zip(comps, old)])
        return aid, [(c, t) for c, o, t in zip(comps, old, new) if o != t]

    fixed = 0
    with ThreadPoolExecutor(WORKERS) as pool:
        for aid, changed in pool.map(check, cases.items()):
            for (day, cid, _, _, key), text in changed:
                r2.put_text(key, text)
                db.replace_citations(conn, cid, citations.EXTRACTOR,
                                     citations.extract(text, day.isoformat() if day else None))
            if changed:
                conn.commit()
                fixed += 1
                log(f"  {aid}: {len(changed)} opinions")
    log(f"Opinion breaks: {fixed} of {len(cases)} rulings since {SINCE[:4]} repaired")
    return fixed
