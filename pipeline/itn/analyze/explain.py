"""Paid: an analysis section on each scored item's page that explains its rating.

One call per item reads what the rating was built from: the item's plain-language summary,
its rating on each dimension with the reason and evidence, the earlier items the rating
relied on or that look most alike, and how the laws and cases it cites were used before.
It answers in one of three ways:

- precedented: what earlier practice it follows, with links to the closest earlier items;
- new_use: the item itself breaks new ground, so it explains how the laws or cases it
  relies on are usually used and how it differs;
- new_situation: the circumstances themselves have no real precedent (a pandemic, a
  new technology), so it explains that, how the most similar earlier circumstances were
  handled, and how the approach here differs.

Every item the model sees is dated on or before the as-of date (the day before the item
took effect); that filter is applied here, in the data layer. Links are kept only when
they point at an item the model was shown.

An explanation belongs to the score it explains: it is published only while that score is
current (it was written after the score's analysis row), so a re-scored item shows no
stale explanation until the next run.
"""

import json
from concurrent.futures import ThreadPoolExecutor

from itn import db
from itn.analyze import data, prompts
from itn.analyze.actors import actor
from itn.analyze.estimate import CHARS_PER_TOKEN, cost

STAGE = "explanation"
TYPES = ("scotus_case", "public_law", "executive_document", "action_event")
SITUATIONS = ("precedented", "new_use", "new_situation")
MAX_RELATED = 14              # earlier items shown to the model (evidence first, then look-alikes)
RELATED_CHARS = 450
MAX_CITED = 8
TEXT_CHARS = 40_000           # read for executive documents and laws whose citations are not stored
SUMMARY_CHARS = 1_500
MAX_SIMILAR = 5
MAX_AUTHORITIES = 5
GATHERERS = 8                 # parallel database connections while gathering material
GATHER_SLICE = 50
RATING = {4: "routine", 3: "ordinary", 2: "unusual", 1: "novel", 0: "unprecedented",
          prompts.INSUFFICIENT: "not enough material"}

SYSTEM = """You write the analysis section of an item's page for IsThisNormal, a nonpartisan
project that rates how far each U.S. Supreme Court ruling, federal law and presidential
document departed from how such things were usually done. Readers are members of the public
with no legal training. Normal does not mean right or wrong: describe, do not judge.

You get the item, the rating it already received (overall and on each dimension, with the
analyst's reasons), earlier items it was compared with, and how the laws and cases it cites
were used before. Your job is to explain that rating, not to re-rate it.

First decide which situation applies:
- "precedented": earlier items did the same kind of thing. Explain the precedent: what it
  follows, how closely, and where it goes further or differs. Link the closest earlier items.
- "new_use": the circumstances are familiar but what the item does is new in an important
  respect. Explain how the laws or cases it relies on are usually used (from the citation
  history and the earlier items given) and how this use differs.
- "new_situation": the circumstances themselves had no real precedent (for example a
  pandemic, a new technology, an attack of a new kind). Say what is new about the situation,
  then explain how the most similar earlier circumstances were handled and how the approach
  here differs.

Rules:
- Nothing after the item: use only the material and well-established history from before
  the item's as-of date. Never mention later events, later rulings, later laws, or how the
  item was received, challenged, changed or overturned.
- Link only items given in the material, by their exact id. Never invent an id. For history
  that is not in the material (an older event or law), describe it in words without an id.
- "similar" lists only earlier rulings, laws or presidential documents that did the same kind
  of thing. A law that is merely large, or shares only a broad subject, is not similar: leave
  the list short or empty rather than pad it. Code sections and the cases or laws the item
  relies on belong in "authorities", not "similar".
- "authorities" says how each law or case is usually used, from its citation history, and how
  this item's use compares. Do not claim a use is common or rare beyond what the history shows.
- Write for the reader of the item's page. Never mention "the material", "the record", "the
  analyst", "dimensions", "the rating's evidence" or how this explanation was made; say what
  happened and why it is or is not normal. You may name the overall rating word once.
- Plain words: explain or avoid legal terms. No case reporter citations or docket numbers in
  the text; refer to items by a short name.
- Be even-handed across parties, presidents and courts. No loaded words for either side.
- Keep "why" to two to four sentences and each other text field to at most five sentences.
  Leave a field empty ("" or []) when it does not apply to the situation you chose.
- If the material is too thin to explain the rating, say so in "why" and leave the rest empty.

Answer only with the requested JSON."""


def schema() -> dict:
    s = {"type": "string"}
    link = lambda field: {"type": "array", "items": prompts._obj({"id": s, field: s})}  # noqa: E731
    return prompts._obj({
        "situation": {"type": "string", "enum": list(SITUATIONS)},
        "why": s,
        "precedent": s,
        "similar": link("how"),
        "authorities": link("usual_use"),
        "comparable": s,
    })


KIND = {"scotus_case": "Supreme Court ruling", "public_law": "federal law",
        "executive_document": "presidential document", "action_event": "presidential action"}


# ---- material (all filtered to the as-of date here) --------------------------------

def related_items(conn, item, evidence: list[str], candidates: list[dict], briefs: dict[str, str]) -> list[dict]:
    """The earlier items the rating relied on, then the closest look-alikes, each dated on
    or before the as-of date. Code sections (undated) may appear as evidence."""
    want = [e for e in dict.fromkeys(evidence) if e != item.id]
    want += [c["id"] for c in candidates if c["id"] not in want]
    want = want[:MAX_RELATED]
    if not want:
        return []
    rows = {r[0]: r for r in conn.execute(
        "SELECT id, type, title, effective_date, left(official_summary, %s), metadata FROM artifact"
        " WHERE id = ANY(%s) AND (effective_date IS NULL OR effective_date <= %s)",
        (SUMMARY_CHARS, want, item.as_of)).fetchall()}
    conn.commit()
    me = item.actor
    out = []
    for aid in want:
        if aid not in rows:
            continue
        _, typ, title, date, summary, meta = rows[aid]
        who = actor(typ, aid, date, meta or {})
        out.append({"id": aid, "title": title, "date": date.isoformat() if date else None,
                    "kind": KIND.get(typ, typ.replace("_", " ")),
                    "relied_on_by_rating": aid in evidence,
                    "same_actor": bool(me and who == me),
                    "summary": (briefs.get(aid) or summary or "")[:RELATED_CHARS]})
    return out


def use_history(conn, item, cited: list[dict]) -> list[dict]:
    """For each law or case the item cites: how many earlier in-scope items cited it, of
    which kinds, since when, and the latest few. Only material on or before the as-of date."""
    out = []
    for c in cited[:MAX_CITED]:
        rows = conn.execute(
            "SELECT DISTINCT a.id, a.type, a.title, a.effective_date FROM citation ct"
            " JOIN component f ON f.id = ct.from_component JOIN artifact a ON a.id = f.artifact_id"
            " WHERE ct.to_artifact = %s AND a.in_scope AND a.id <> %s AND a.effective_date <= %s"
            " ORDER BY a.effective_date", (c["to"], item.id, item.as_of)).fetchall()
        kinds: dict[str, int] = {}
        for r in rows:
            kinds[KIND.get(r[1], r[1])] = kinds.get(KIND.get(r[1], r[1]), 0) + 1
        out.append({"id": c["to"], "title": c.get("title"), "context_in_this_item": (c.get("context") or "")[:400],
                    "earlier_items_citing_it": len(rows), "by_kind": kinds,
                    "first_cited": rows[0][3].isoformat() if rows else None,
                    "latest_examples": [{"id": r[0], "title": r[2], "date": r[3].isoformat()} for r in rows[-3:]]})
    conn.commit()
    return out


def gather(conn, r2, item, dims: dict, briefs: dict[str, str]) -> dict:
    """Everything the prompt needs for one item, and the ids it may link."""
    evidence = [e for d in dims.values() for e in (d.get("evidence") or [])]
    candidates = data.analog_candidates(conn, item, 8)
    text = None
    if item.type != "scotus_case":
        has = conn.execute("SELECT 1 FROM citation c JOIN component f ON f.id = c.from_component"
                           " WHERE f.artifact_id = %s LIMIT 1", (item.id,)).fetchone()
        conn.commit()
        if not has:
            text = data.text_of(r2, item.text_keys, TEXT_CHARS)
    cited = data.citations(conn, r2, item, text)
    related = related_items(conn, item, evidence, candidates, briefs)
    history = use_history(conn, item, cited)
    allowed = {r["id"] for r in related} | {h["id"] for h in history}
    allowed |= {e["id"] for h in history for e in h["latest_examples"]}
    return {"related": related, "history": history, "allowed": allowed}


def user_prompt(item, brief: str | None, band: str | None, dims: dict, related: list[dict],
                history: list[dict]) -> str:
    sub = f", {item.subtype.replace('_', ' ')}" if item.subtype else ""
    about = brief or (item.summary or "")[:SUMMARY_CHARS] or "(no summary available)"
    rated = "\n".join(f"- {name}: {RATING.get(d.get('final', d.get('rating')), '?')}. {d.get('reason', '')}".rstrip()
                      for name, d in dims.items())
    return (f"Item {item.id}: {item.title}\n"
            f"Kind: {KIND.get(item.type, item.type)}{sub}; by {item.actor or 'unknown'};"
            f" effective {item.effective_date} (as of {item.as_of}).\n"
            f"What it does: {about}\n\n"
            f"Overall rating: {band or 'not banded yet'}.\nRating on each dimension, with the analyst's reason:\n{rated}\n\n"
            f"Earlier items it was compared with (relied_on_by_rating marks the rating's own evidence;"
            f" same_actor marks the same Court, president or Congress):\n{json.dumps(related, indent=1)}\n\n"
            f"How the laws and cases it cites were used before (earlier items in this collection):\n"
            f"{json.dumps(history, indent=1) if history else '(none found)'}\n\n"
            "Explain the rating. Choose the situation, then fill the fields that apply.")


def clean(output: dict | None, allowed: set[str] | None = None) -> dict | None:
    """Keep the explanation's text, and only links to items the model was shown."""
    o = output or {}
    why = " ".join((o.get("why") or "").split())
    if not why:
        return None
    ok = (lambda i: i in allowed) if allowed is not None else (lambda i: bool(i))

    def links(key: str, field: str, n: int) -> list[dict]:
        seen, out = set(), []
        for x in o.get(key) or []:
            i = (x.get("id") or "").strip()
            if key == "similar" and i.startswith("usc/"):   # a Code section is an authority, not a precedent
                continue
            t = " ".join((x.get(field) or "").split())
            if i and t and ok(i) and i not in seen:
                seen.add(i)
                out.append({"id": i, field: t[:600]})
        return out[:n]

    situation = o.get("situation") if o.get("situation") in SITUATIONS else "precedented"
    return {"situation": situation, "why": why[:1200],
            "precedent": " ".join((o.get("precedent") or "").split())[:1500],
            "similar": links("similar", "how", MAX_SIMILAR),
            "authorities": links("authorities", "usual_use", MAX_AUTHORITIES),
            "comparable": " ".join((o.get("comparable") or "").split())[:1500]}


# ---- scope -------------------------------------------------------------------------

# An explanation is current while it was written after the item's current score.
_FRESH = ("SELECT 1 FROM analysis ex WHERE ex.kind = 'explanation' AND ex.subject_id = s.artifact_id"
          " AND ex.rubric_version NOT LIKE '%%-compare' AND ex.created_at >= sa.created_at")


def scope_ids(conn, ids=None, types=None, years=None, missing=False) -> list[str]:
    """Scored, in-scope items (an unscored item has no rating to explain)."""
    q = ("SELECT a.id FROM artifact a JOIN score s ON s.artifact_id = a.id AND s.current"
         " JOIN analysis sa ON sa.id = s.analysis_id WHERE a.in_scope AND a.type = ANY(%s)")
    params: list = [list(types or TYPES)]
    if ids:
        q += " AND a.id = ANY(%s)"; params.append(ids)
    if years:
        lo, _, hi = years.partition("-")
        q += " AND extract(year FROM a.effective_date) BETWEEN %s AND %s"; params += [int(lo), int(hi or lo)]
    if missing:
        q += f" AND NOT EXISTS ({_FRESH})"
    out = [r[0] for r in conn.execute(q + " ORDER BY a.effective_date, a.id", params).fetchall()]
    conn.commit()
    return out


def current(conn, ids: list[str] | None = None) -> dict[str, dict]:
    """Published explanation per item: the newest non-trial one written after its current
    score. Stored answers were already cleaned by the run (see _store_clean)."""
    q = ("SELECT DISTINCT ON (ex.subject_id) ex.subject_id, ex.output FROM analysis ex"
         " JOIN score s ON s.artifact_id = ex.subject_id AND s.current"
         " JOIN analysis sa ON sa.id = s.analysis_id"
         " WHERE ex.kind = 'explanation' AND ex.rubric_version NOT LIKE '%%-compare'"
         " AND ex.created_at >= sa.created_at")
    params: list = []
    if ids is not None:
        q += " AND ex.subject_id = ANY(%s)"; params.append(ids)
    rows = conn.execute(q + " ORDER BY ex.subject_id, ex.id DESC", params).fetchall()
    conn.commit()
    return {aid: e for aid, o in rows if (e := clean(o))}


def bands(conn) -> dict[str, str]:
    """The band each scored item shows on the site."""
    from itn.publish.export import FINALS_SQL, band, label_score
    rows = conn.execute(f"SELECT a.id, s.raw, {FINALS_SQL} FROM artifact a JOIN score s ON s.artifact_id = a.id"
                        " AND s.current WHERE a.in_scope").fetchall()
    conn.commit()
    return {aid: band(label_score(finals, raw)) for aid, raw, finals in rows}


def score_dims(conn, ids: list[str]) -> dict[str, dict]:
    rows = conn.execute("SELECT artifact_id, dimensions FROM score WHERE current AND artifact_id = ANY(%s)",
                        (ids,)).fetchall()
    conn.commit()
    return dict(rows)


# ---- the run -----------------------------------------------------------------------

def materials(r2, ids: list[str], log=print) -> tuple[list, dict[str, dict], dict[str, str], dict[str, str]]:
    """The scored items among `ids`, each with its ratings (`dims`) and gathered material,
    and every item's band and summary."""
    from itn.analyze.overview import current as overviews
    from itn.analyze.stages import _with_retry
    items, dims = [], {}
    with db.connect() as c:
        band_of = bands(c)
        briefs = overviews(c)
    for k in range(0, len(ids), 500):
        with db.connect() as c:
            part = data.load_items(c, ids[k:k + 500])
            items += part
            dims.update(score_dims(c, [i.id for i in part]))
    items = [i for i in items if i.id in dims]
    got: dict[str, dict] = {}

    def slice_(c, part):     # one connection per slice; retried whole if the server drops it
        for i in part:
            got[i.id] = {**gather(c, r2, i, dims[i.id], briefs), "dims": dims[i.id]}

    slices = [items[k:k + GATHER_SLICE] for k in range(0, len(items), GATHER_SLICE)]
    with ThreadPoolExecutor(GATHERERS) as pool:
        list(pool.map(lambda part: _with_retry(slice_, part), slices))
    log(f"{STAGE}: material gathered for {len(items)} items")
    return items, got, band_of, briefs


def run(p, ids: list[str], show: int = 40) -> dict[str, dict]:
    """Explain the ratings of `ids` with the pipeline `p` (cache, batches, budget). Prints each
    explanation when there are at most `show` items, so a pilot can be read from the run log."""
    items, got_material, band_of, briefs = materials(p.r2, ids, p.log)
    sch = schema()
    jobs = []
    for i in items:
        m = got_material[i.id]
        jobs.append((i.id, i.as_of, user_prompt(i, briefs.get(i.id), band_of.get(i.id), m["dims"],
                                                m["related"], m["history"]), sch))
    got = p.call(STAGE, jobs)
    out = {}
    for i in items:
        if (e := clean(got.get(i.id, (None, None))[0], got_material[i.id]["allowed"])):
            out[i.id] = e
    _store_clean(got, out)
    p.log(f"{STAGE}: {len(out)} of {len(items)} items explained")
    if len(items) <= show:
        for i in items:
            e = out.get(i.id)
            p.log(f"\n[{i.id}] {i.title} ({i.type}, {i.effective_date}) band {band_of.get(i.id)}")
            if not e:
                p.log("  (no explanation)")
                continue
            p.log(f"  {e['situation']}: {e['why']}")
            for key in ("precedent", "comparable"):
                if e[key]:
                    p.log(f"  {key}: {e[key]}")
            for s in e["similar"]:
                p.log(f"  similar {s['id']}: {s['how']}")
            for a in e["authorities"]:
                p.log(f"  authority {a['id']}: {a['usual_use']}")
    return out


def _store_clean(got: dict, cleaned: dict) -> None:
    """Replace each stored answer with its cleaned form (links to items the model was not
    shown removed), so publishing reads it as is. Cleaning again is a no-op, so a cached
    answer reused by a later run stays the same."""
    from psycopg.types.json import Jsonb
    rows = [(Jsonb(cleaned[aid]), an_id) for aid, (_, an_id) in got.items() if an_id is not None and aid in cleaned]
    if not rows:
        return
    with db.connect() as c:
        with c.cursor() as cur:
            cur.executemany("UPDATE analysis SET output = %s WHERE id = %s", rows)
        c.commit()


# ---- free: written in a Claude session (see itn.analyze.review) ----------------------

REVIEW_SUFFIX = "-review"


def export_packets(r2, ids: list[str], out, log=print) -> int:
    """One packet per scored item: the same prompt a paid run would send, and the ids its
    answer may link. Calls no model."""
    from itn.analyze.stages import _hash
    items, got, band_of, briefs = materials(r2, ids, log)
    with out.open("w") as f:
        for i in items:
            m = got[i.id]
            user = user_prompt(i, briefs.get(i.id), band_of.get(i.id), m["dims"], m["related"], m["history"])
            f.write(json.dumps({"id": i.id, "type": i.type, "as_of": i.as_of.isoformat(), "title": i.title,
                                "band": band_of.get(i.id), "allowed": sorted(m["allowed"]), "system": SYSTEM,
                                "prompt": user, "schema": schema(), "prompt_hash": _hash(SYSTEM, user)}) + "\n")
    log(f"{STAGE}: {len(items)} packets")
    return len(items)


def import_answers(version: str, packets: list, answers: list, writer: str, log=print) -> int:
    """Each answer line: {"id", "prompt_hash", and the schema's fields}. An answer is stored
    only if it matches its packet and the item still shows the band the packet explained."""
    from psycopg.types.json import Jsonb

    from itn.analyze.stages import _hash
    lines = lambda paths: [json.loads(x) for p in paths for x in p.read_text().splitlines() if x.strip()]  # noqa: E731
    by_id = {p["id"]: p for p in lines(packets)}
    rows = []
    with db.connect() as c:
        band_of = bands(c)
        for a in lines(answers):
            pk = by_id.get(a.get("id"))
            if not pk or a.get("prompt_hash") != pk["prompt_hash"]:
                log(f"  skip {a.get('id')}: does not match a packet")
                continue
            if band_of.get(pk["id"]) != pk["band"]:
                log(f"  skip {pk['id']}: its label changed since export")
                continue
            e = clean(a, set(pk["allowed"]))
            if not e:
                log(f"  skip {pk['id']}: no explanation")
                continue
            rows.append((STAGE, pk["id"], pk["as_of"], _hash("review", STAGE, writer, pk["prompt_hash"]),
                         f"{version}-economy{REVIEW_SUFFIX}", writer, Jsonb(e)))
        with c.cursor() as cur:
            cur.executemany(
                "INSERT INTO analysis (kind, subject_id, as_of, input_hash, rubric_version, model, output)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (kind, input_hash) DO UPDATE SET output = EXCLUDED.output, created_at = now()", rows)
        c.commit()
    log(f"Imported {len(rows)} explanations")
    return len(rows)


# ---- the free estimate -------------------------------------------------------------

SYSTEM_IN = len(SYSTEM) // CHARS_PER_TOKEN
REQ_IN = 4_000                # summary, ratings, ~14 related items, ~8 citation histories
OUT = 450


def estimate(rows: list[str], tier: str = "haiku", batch: bool = True, caching: bool = True) -> dict:
    """`rows`: the type of each item in scope. Every item is assumed to carry a full prompt."""
    out = {"items": 0, "usd": 0.0, "by_type": {}}
    for typ in rows:
        usd = cost(tier, SYSTEM_IN + REQ_IN, OUT, SYSTEM_IN if caching else 0, batch, "low")
        out["items"] += 1
        out["usd"] += usd
        t = out["by_type"].setdefault(typ, {"items": 0, "usd": 0.0})
        t["items"] += 1
        t["usd"] += usd
    return out


def types_of(conn, ids: list[str]) -> list[str]:
    rows = conn.execute("SELECT type FROM artifact WHERE id = ANY(%s)", (ids,)).fetchall()
    conn.commit()
    return [t for (t,) in rows]

