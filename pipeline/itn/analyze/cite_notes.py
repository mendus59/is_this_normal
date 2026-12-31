"""Paid: for every item with citations judged a stretch or improper, a plain-language note
on why each of those citations was judged that way, and a short summary for the item.
Shown on the item's page next to the citation marks.

The writer sees, for each flagged citation, what the citation check saw (the passage
around it, the cited authority's official summary and the best-matching part of its text,
from itn.analyze.citation_use, so nothing dated after the item) and the check's verdict and
short reason. It explains that verdict; it does not re-judge it.

Results are cached in `analysis` (kind `citation_note`) by a hash of their input. The
newest non-trial row per item is published; each note is shown only while its citation's
verdict is still stretch or improper.
"""

import json

from itn import db
from itn.analyze import citation_use as cu
from itn.analyze import data
from itn.analyze.estimate import CHARS_PER_TOKEN, cost

STAGE = "citation_note"
FLAGGED = ("stretch", "improper")
NOTE_WORDS = 80
SUMMARY_WORDS = 90
REVIEW_SUFFIX = "-review"

SYSTEM = f"""You explain, for readers of IsThisNormal (a nonpartisan project about U.S. Supreme
Court rulings and presidential documents), why particular citations in an item were judged
a stretch or improper. Readers are members of the public with no legal training.

A citation check already judged each citation:
- stretch: not technically wrong, but beyond what the cited authority held or says (for
  example dicta treated as a holding, a holding carried into a different setting, a
  quotation that loses its qualifying context, indirect support, or a statute read more
  broadly than its words);
- improper: the authority does not say this or says the opposite (two independent checks
  agreed).

For each citation you get the passage that cites it (the reference is marked with ⟦ ⟧),
what the cited authority says (its official summary and the best-matching part of its
text), and the check's verdict and short reason.

Write:
- for each citation, a note of one to three sentences (at most {NOTE_WORDS} words) that says,
  in plain words, what the passage uses the authority for, what the authority actually held
  or says, and where the gap is;
- a summary of one to three sentences (at most {SUMMARY_WORDS} words) of the item's flagged
  citations together: how many, which part of the item they are in (the Court's opinion, a
  concurrence, a dissent, the document's text) and the common thread, if there is one.

Rules:
- Explain the verdict given; do not re-judge it or say it is wrong. If the material does
  not show the gap clearly, say what the check found and what the material does show.
- Use only the material given. Do not add later events, later cases, or how the item was
  received.
- Plain words. Name cases and laws by a short name, not by reporter citation or section
  number alone; explain legal terms you use.
- Neutral: a stretch is common in legal writing and is not an accusation. No loaded words,
  and be even-handed across courts, justices, parties and presidents.
- Do not mention "the material", "the excerpt", "the check" or how this note was made in
  the notes or summary; say what the passage does and what the authority says.

Answer only with the requested JSON, one note per citation number."""


def schema() -> dict:
    note = {"type": "object", "properties": {"n": {"type": "integer"}, "note": {"type": "string"}},
            "required": ["n", "note"], "additionalProperties": False}
    return {"type": "object", "properties": {"summary": {"type": "string"},
                                             "notes": {"type": "array", "items": note}},
            "required": ["summary", "notes"], "additionalProperties": False}


# ---- data --------------------------------------------------------------------------

def flagged(conn, ids: list[str] | None = None) -> dict[str, dict[int, tuple[str, str]]]:
    """Item -> citation id -> (verdict, reason) for its citations judged stretch or improper."""
    q = ("SELECT f.artifact_id, c.id, u.verdict, u.reason FROM citation_use u"
         " JOIN citation c ON c.id = u.citation_id JOIN component f ON f.id = c.from_component"
         " JOIN artifact a ON a.id = f.artifact_id"
         " WHERE a.in_scope AND u.verdict = ANY(%s)")
    params: list = [list(FLAGGED)]
    if ids is not None:
        q += " AND f.artifact_id = ANY(%s)"; params.append(ids)
    out: dict[str, dict[int, tuple[str, str]]] = {}
    for aid, cid, v, why in conn.execute(q + " ORDER BY 1, 2", params).fetchall():
        out.setdefault(aid, {})[cid] = (v, why or "")
    conn.commit()
    return out


def clean(output: dict | None, numbers: list[int]) -> dict | None:
    """The stored form: the summary and a note per citation id (`numbers[n - 1]` is the id of
    citation #n). None when nothing usable came back."""
    out = output or {}
    if isinstance(out.get("notes"), dict):      # already stored in this form (a cache hit)
        return out if out.get("cites") == sorted(numbers) else None
    notes = {}
    for e in out.get("notes") or []:
        n, text = e.get("n"), " ".join((e.get("note") or "").split())
        if isinstance(n, int) and 1 <= n <= len(numbers) and text:
            notes.setdefault(str(numbers[n - 1]), text[:900])
    summary = " ".join((out.get("summary") or "").split())[:1000]
    if not notes and not summary:
        return None
    return {"summary": summary, "notes": notes, "cites": sorted(numbers)}


def current(conn, ids: list[str] | None = None) -> dict[str, dict]:
    """Published notes per item: the newest non-trial `citation_note` analysis."""
    q = ("SELECT DISTINCT ON (subject_id) subject_id, output FROM analysis"
         " WHERE kind = %s AND rubric_version NOT LIKE '%%-compare'")
    params: list = [STAGE]
    if ids is not None:
        q += " AND subject_id = ANY(%s)"; params.append(ids)
    rows = conn.execute(q + " ORDER BY subject_id, id DESC", params).fetchall()
    conn.commit()
    return {aid: out for aid, out in rows if isinstance(out, dict)}


def scope_ids(conn, ids=None, missing=False) -> list[str]:
    """Items with flagged citations; with `missing`, only those whose newest notes do not
    cover exactly their flagged citations now (new item, or verdicts changed)."""
    flags = flagged(conn, ids)
    if not missing:
        return sorted(flags)
    have = current(conn, sorted(flags))
    return sorted(a for a, cites in flags.items() if sorted(cites) != (have.get(a) or {}).get("cites"))


def build(r2, items: list, flags: dict[str, dict[int, tuple[str, str]]], log=print) -> dict[str, list]:
    """Item -> its flagged citations as citation_use.Cite with the group label, in order."""
    groups, _ = cu.build_groups(r2, items, log)
    out: dict[str, list] = {}
    for g in groups:
        mine = flags.get(g.item.id, {})
        for c in g.cites:
            if c.citation_id in mine:
                out.setdefault(g.item.id, []).append((g.label, c, *mine[c.citation_id]))
    return out


def user_prompt(item, cites: list) -> str:
    lines = [f"Item {item.id}: {item.title} ({item.type.replace('_', ' ')}, effective {item.effective_date}).",
             f"Citations judged a stretch or improper: {len(cites)}.", ""]
    for n, (label, c, verdict, reason) in enumerate(cites, 1):
        q = {True: "a quotation in the passage was found in the cited text; excerpt starts there",
             False: "a quotation in the passage was not found in the cited text available here",
             None: "best-matching part of the cited text"}[c.quote_found]
        lines += [f"#{n} in the {label}: cites [{c.to}] {c.title} ({c.cited_type.replace('_', ' ')}"
                  f"{', ' + c.cited_date if c.cited_date else ''}) as \"{c.raw}{', ' + c.pin if c.pin else ''}\"",
                  f"Verdict: {verdict}. Check's reason: {reason or '(none given)'}",
                  f"Passage: {c.passage}"]
        if c.summary:
            lines.append(f"Cited authority's summary: {c.summary}")
        if c.excerpt:
            lines.append(f"Cited text ({q}): {c.excerpt}")
        lines.append("")
    lines.append("Write a note for each citation number and the item's summary.")
    return "\n".join(lines)


def _prepare(r2, ids: list[str], log):
    with db.connect() as c:
        flags = flagged(c, ids)
        items = data.load_items(c, sorted(flags))
    cites = build(r2, items, flags, log)
    return [(i, cites[i.id]) for i in items if cites.get(i.id)]


# ---- the run -----------------------------------------------------------------------

def run(p, ids: list[str], show: int = 30) -> dict[str, dict]:
    """Write notes for `ids` with the pipeline `p` (cache, batches, budget)."""
    todo = _prepare(p.r2, ids, p.log)
    sch = schema()
    got = p.call(STAGE, [(i.id, i.as_of, user_prompt(i, cs), sch) for i, cs in todo])
    out = {}
    for i, cs in todo:
        output, aid = got.get(i.id, (None, None))
        note = clean(output, [c.citation_id for _, c, _, _ in cs])
        if note and aid is not None:
            out[i.id] = note
            if not p.compare:
                _store_clean(aid, note)
    p.log(f"{STAGE}: {len(out)} of {len(todo)} items with flagged citations explained")
    if len(todo) <= show:
        for i, _ in todo:
            p.log(f"\n[{i.id}] {i.title}\n  {json.dumps(out.get(i.id), ensure_ascii=False)}")
    return out


def _store_clean(analysis_id: int, note: dict) -> None:
    """Keep the cleaned form (citation ids, not prompt numbers) as the row's output."""
    from psycopg.types.json import Jsonb
    with db.connect() as c:
        c.execute("UPDATE analysis SET output = %s WHERE id = %s", (Jsonb(note), analysis_id))
        c.commit()


# ---- free: written in a Claude session (see itn.analyze.review) ------------------------

def export_packets(r2, ids: list[str] | None, out, log=print, missing: bool = False) -> int:
    """One packet per item with flagged citations (all of them when `ids` is None): the
    prompt the paid pass would get and the citation ids its numbers stand for."""
    from itn.analyze.stages import _hash
    if ids is None or missing:
        with db.connect() as c:
            ids = scope_ids(c, ids, missing)
    todo = _prepare(r2, ids, log)
    with out.open("w") as f:
        for i, cs in todo:
            prompt = user_prompt(i, cs)
            f.write(json.dumps({"id": i.id, "title": i.title, "as_of": i.as_of.isoformat(),
                                "cites": [c.citation_id for _, c, _, _ in cs], "prompt": prompt,
                                "prompt_hash": _hash(SYSTEM, i.id, prompt)}, ensure_ascii=False) + "\n")
    log(f"{STAGE}: {len(todo)} packets")
    return len(todo)


def import_answers(version: str, packets: list, answers: list, writer: str, log=print) -> int:
    """Each answer line: {"id", "prompt_hash", "summary", "notes": [{"n", "note"}]}."""
    from psycopg.types.json import Jsonb

    from itn.analyze.stages import _hash
    lines = lambda paths: [json.loads(x) for p in paths for x in p.read_text().splitlines() if x.strip()]  # noqa: E731
    by_id = {p["id"]: p for p in lines(packets)}
    rows = []
    for a in lines(answers):
        pk = by_id.get(a.get("id"))
        note = clean(a, pk["cites"]) if pk and a.get("prompt_hash") == pk["prompt_hash"] else None
        if not note or len(note["notes"]) != len(pk["cites"]):
            log(f"  skip {a.get('id')}: no matching packet, or not every citation has a note")
            continue
        rows.append((STAGE, pk["id"], pk["as_of"], _hash("review", STAGE, writer, pk["prompt_hash"]),
                     f"{version}-economy{REVIEW_SUFFIX}", writer, Jsonb(note)))
    with db.connect() as c:
        with c.cursor() as cur:
            cur.executemany(
                "INSERT INTO analysis (kind, subject_id, as_of, input_hash, rubric_version, model, output)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (kind, input_hash) DO UPDATE SET output = EXCLUDED.output, created_at = now()", rows)
        c.commit()
    log(f"Imported notes for {len(rows)} items")
    return len(rows)


# ---- the free estimate -------------------------------------------------------------

SYSTEM_IN = len(SYSTEM) // CHARS_PER_TOKEN
CITE_IN = (cu.BEFORE_CHARS + cu.AFTER_CHARS + cu.EXCERPT_CHARS + cu.SUMMARY_CHARS + 300) // CHARS_PER_TOKEN
CITE_OUT, ITEM_OUT = 120, 130


def estimate(counts: list[int], tier: str = "haiku", batch: bool = True, caching: bool = True) -> dict:
    """`counts`: flagged citations per item."""
    usd = sum(cost(tier, SYSTEM_IN + 80 + n * CITE_IN, ITEM_OUT + n * CITE_OUT, SYSTEM_IN if caching else 0,
                   batch, "low") for n in counts)
    return {"items": len(counts), "citations": sum(counts), "usd": usd}


def counts_for(conn, ids: list[str]) -> list[int]:
    return [len(v) for v in flagged(conn, ids).values()]

