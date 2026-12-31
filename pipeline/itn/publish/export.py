"""Export the database to static files in R2 for the front end.

Each publish writes under a new version prefix, then replaces manifest.json, so a
reader never sees a half-written update. Rolling back means pointing the manifest
at an older prefix.
"""

import datetime as dt
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from bisect import bisect_right

from itn.analyze.cite_notes import current as cite_notes
from itn.analyze.explain import current as explanations
from itn.analyze.overview import current as briefs
from itn import standing
from itn.storage import R2

BANDS = [(80, "routine"), (60, "ordinary"), (40, "unusual"), (20, "novel"), (0, "unprecedented")]


# Share of an item's score that its two least normal dimensions make up; the rest is the
# mean of all its dimensions. A plain mean hides an extreme departure (Dobbs came out
# novel), and a rank calls ordinary items unprecedented because most items are routine.
# Patrick chose this 2026-12-28.
WEAKEST_WEIGHT = 0.67

# Each dimension's final rating, without the reasons: the free database plan meters transfer.
FINALS_SQL = ("(SELECT jsonb_object_agg(key, coalesce(value->'final', value->'rating'))"
              " FROM jsonb_each(s.dimensions))")


def label_score(finals: dict | None, raw: float) -> float:
    """An item's published score, 0-100, from its own dimension ratings (0-4; -1 = could not
    rate). Its band and its rank both come from this."""
    rated = sorted(v for v in (finals or {}).values() if v is not None and v >= 0)
    if not rated:
        return round(raw * 100, 3)
    weakest = rated[:2]
    points = WEAKEST_WEIGHT * sum(weakest) / len(weakest) + (1 - WEAKEST_WEIGHT) * sum(rated) / len(rated)
    return round(points * 25, 3)


def band(score: float) -> str:
    return next(name for floor, name in BANDS if score >= floor)


def percentiles_by_type(raw_scores: dict[str, float], types: dict[str, str]) -> dict[str, float]:
    """Percentiles ranked within each artifact type (rubric v1: percentile_pool within_type)."""
    pools: dict[str, dict[str, float]] = {}
    for aid, raw in raw_scores.items():
        pools.setdefault(types[aid], {})[aid] = raw
    out: dict[str, float] = {}
    for pool in pools.values():
        out.update(percentiles(pool))
    return out


def percentiles(raw_scores: dict[str, float]) -> dict[str, float]:
    """Percentile of each score among all scores (0-100, higher = more normal)."""
    ordered = sorted(raw_scores.values())
    n = len(ordered)
    if n == 0:
        return {}
    if n == 1:
        return {k: 50.0 for k in raw_scores}
    return {k: round(100 * (bisect_right(ordered, v) - 1) / (n - 1), 1) for k, v in raw_scores.items()}


STANDING_COLS = ["artifact_id", "action", "partial", "by_id", "by_title", "by_date", "by_url", "quote", "rule"]


def standing_events(conn) -> dict[str, list[dict]]:
    """Each item's standing events (what later items did to it), from `itn standing`."""
    out: dict[str, list[dict]] = {}
    for row in conn.execute(f"SELECT {', '.join(STANDING_COLS)} FROM standing_event").fetchall():
        e = dict(zip(STANDING_COLS, row))
        out.setdefault(e["artifact_id"], []).append(e)
    return out


def build_catalog(conn) -> list[dict]:
    rows = conn.execute(
        """
        SELECT a.id, a.type, a.subtype, a.title, a.effective_date, a.in_scope, a.contentious,
               a.official_summary, a.sources, s.raw, s.confidence, """ + FINALS_SQL + """
        FROM artifact a
        LEFT JOIN score s ON s.artifact_id = a.id AND s.current
        WHERE a.in_scope
        ORDER BY a.effective_date DESC NULLS LAST, a.id
        """
    ).fetchall()
    scores = {r[0]: label_score(r[11], r[9]) for r in rows if r[9] is not None}
    # Items the model read but could not rate on any dimension (too little material):
    # analyzed, so the site should not call them "not yet analyzed".
    unrated = {r[0] for r in rows if r[9] is None}
    insufficient = {r[0] for r in conn.execute(
        "SELECT DISTINCT subject_id FROM analysis WHERE kind IN ('type_assessment', 'verification')"
        " AND subject_id = ANY(%s)", (sorted(unrated),)).fetchall()} if unrated else set()
    pct = percentiles_by_type(scores, {r[0]: r[1] for r in rows})
    # How each item's citations were judged (appropriate, stretch, improper, insufficient),
    # so the list can flag improper ones and filter by them.
    uses: dict[str, dict[str, int]] = {}
    for (aid, verdict, n) in conn.execute(
            "SELECT f.artifact_id, u.verdict, count(*) FROM citation_use u"
            " JOIN citation c ON c.id = u.citation_id JOIN component f ON f.id = c.from_component"
            " WHERE u.verdict IS NOT NULL GROUP BY 1, 2").fetchall():
        uses.setdefault(aid, {})[verdict] = n
    brief = briefs(conn)   # plain-language summaries (itn analyze --overview)
    later = standing_events(conn)   # no longer in effect / paused, from later items
    catalog = []
    for (aid, typ, subtype, title, date, in_scope, contentious, summary, sources, _raw, conf, _finals) in rows:
        entry = {
            "id": aid, "type": typ, "subtype": subtype, "title": title,
            "date": date.isoformat() if date else None,
            "summary": summary, "sources": sources,
        }
        if aid in pct:
            entry.update(percentile=pct[aid], band=band(scores[aid]), confidence=conf)
        elif aid in insufficient:
            entry["analysis"] = "insufficient"
        if aid in uses:
            entry["citation_use"] = uses[aid]
        if aid in brief:
            entry["brief"] = brief[aid]
        if aid in later and (flag := standing.summarize(later[aid])):
            entry["standing"] = flag
        catalog.append(entry)
    return catalog


MAX_CITED_BY = 300


DIM_RATING = {4: "routine", 3: "ordinary", 2: "unusual", 1: "novel", 0: "unprecedented", -1: "insufficient"}


def rating_detail(entry: dict, dims: dict | None) -> dict:
    """What the reader shows about an item's rating: its band and percentile, and each
    dimension's final rating with the analyst's reason."""
    out = {"band": entry.get("band"), "percentile": entry.get("percentile")}
    if dims:
        out["dimensions"] = [{"name": name, "rating": DIM_RATING.get(d.get("final", d.get("rating")), "insufficient"),
                              "reason": d.get("reason") or ""} for name, d in dims.items()]
    return out


def build_details(conn, catalog: list[dict] | None = None) -> dict[str, dict]:
    """One reader file per artifact that is in scope or cited by one: its opinions (with
    the R2 key of each one's text), what it cites, what cites it, and for a scored item
    its rating with the analysis that explains it. `catalog` gives each item's band."""
    arts = {}
    for (aid, typ, subtype, title, date, in_scope, summary, sources, text_key) in conn.execute(
            "SELECT id, type, subtype, title, effective_date, in_scope, official_summary, sources,"
            " text_key FROM artifact WHERE in_scope OR closure_depth = 1"):
        arts[aid] = {"id": aid, "type": typ, "subtype": subtype, "title": title,
                     "date": date.isoformat() if date else None, "in_scope": in_scope,
                     "summary": summary, "sources": sources, "text": text_key,
                     "opinions": [], "cites": [], "cited_by": [], "citation_use": {}}
    for (cid, aid, kind, author, joined, text_key) in conn.execute(
            "SELECT id, artifact_id, kind, author, joined_by, text_key FROM component"
            " ORDER BY artifact_id, ord"):
        if aid in arts and kind != "text":  # a document's single text is shown as the document
            arts[aid]["opinions"].append({"id": cid, "kind": kind, "author": author,
                                          "joined_by": joined, "text": text_key})
    for aid, text in briefs(conn).items():
        if aid in arts:
            arts[aid]["brief"] = text
    for aid, evs in standing_events(conn).items():
        if aid in arts and (shown := standing.public_events(evs)):
            arts[aid]["standing"] = {"flag": standing.summarize(evs), "events": shown}
    titles = dict(conn.execute("SELECT id, title FROM artifact").fetchall())
    rated = {e["id"]: e for e in (catalog or []) if e.get("band")}
    if rated:
        # Only what the reader shows (no evidence lists): the free Neon plan meters transfer.
        dims = dict(conn.execute(
            "SELECT artifact_id, (SELECT jsonb_object_agg(k, jsonb_build_object('final', v->'final',"
            " 'rating', v->'rating', 'reason', left(v->>'reason', 600))) FROM jsonb_each(dimensions) e(k, v))"
            " FROM score WHERE current").fetchall())
        for aid, entry in rated.items():
            if aid in arts:
                arts[aid]["rating"] = rating_detail(entry, dims.get(aid))
        dates = dict(conn.execute("SELECT id, effective_date FROM artifact").fetchall())
        for aid, ex in explanations(conn).items():
            if aid in arts and aid in rated:
                arts[aid]["rating"]["analysis"] = with_titles(ex, titles, dates)
    notes = cite_notes(conn)   # why flagged citations were judged so (itn analyze --cite-notes)
    seen = set()
    for (cid, from_comp, from_art, to, pin, raw, verdict, reason) in conn.execute(
            "SELECT c.id, c.from_component, f.artifact_id, c.to_artifact, c.pinpoint, c.raw_text, u.verdict, u.reason"
            " FROM citation c JOIN component f ON f.id = c.from_component"
            " LEFT JOIN citation_use u ON u.citation_id = c.id"
            " ORDER BY f.artifact_id, f.ord, c.id"):
        if from_art in arts:
            cite = {"from": from_comp, "to": to, "pin": pin, "raw": raw, "title": titles.get(to)}
            if verdict:
                # How the citation is used (appropriate, stretch, improper, insufficient) and why.
                cite.update(use=verdict, why=reason)
                note = (notes.get(from_art) or {}).get("notes", {}).get(str(cid))
                if verdict in ("stretch", "improper"):
                    cite["_id"] = cid
                    if note:
                        cite["note"] = note
                tally = arts[from_art]["citation_use"]
                tally[verdict] = tally.get(verdict, 0) + 1
            arts[from_art]["cites"].append(cite)
        if to in arts and (to, from_art) not in seen and len(arts[to]["cited_by"]) < MAX_CITED_BY:
            seen.add((to, from_art))
            arts[to]["cited_by"].append({"id": from_art, "title": titles.get(from_art)})
    for aid, n in notes.items():
        # The item-level summary only while it covers exactly the citations flagged now.
        flagged = sorted(int(k) for c in arts.get(aid, {}).get("cites", []) if (k := c.get("_id")) is not None)
        if aid in arts and n.get("summary") and flagged and flagged == n.get("cites"):
            arts[aid]["citation_notes"] = n["summary"]
    for a in arts.values():
        for c in a["cites"]:
            c.pop("_id", None)
    conn.commit()
    return arts


def detail_key(artifact_id: str) -> str:
    return f"a/{artifact_id}.json"


DETAIL_HASHES = "a/_hashes.json"
UPLOAD_WORKERS = 24


def changed_details(details: dict[str, dict], known: dict[str, str]) -> dict[str, tuple[bytes, str]]:
    """Reader files whose content differs from the hash recorded at their last upload."""
    out = {}
    for aid, d in details.items():
        body = json.dumps(d, separators=(",", ":"), default=str).encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        if known.get(aid) != digest:
            out[aid] = (body, digest)
    return out


def with_titles(ex: dict, titles: dict, dates: dict) -> dict:
    """An explanation's links, each with the linked item's title and date for the reader."""
    def link(x):
        d = dates.get(x["id"])
        return {**x, "title": titles.get(x["id"]), "date": d.isoformat() if d else None}
    return {**ex, "similar": [link(x) for x in ex["similar"]], "authorities": [link(x) for x in ex["authorities"]]}


def write_details(conn, r2: R2, catalog: list[dict] | None = None) -> int:
    """Reader files live at stable keys. One index of their hashes means only changed
    files are uploaded, without a request per unchanged file."""
    details = build_details(conn, catalog)
    known = r2.get_json(DETAIL_HASHES) or {}
    todo = list(changed_details(details, known).items())
    print(f"Reader files: {len(details)}, {len(todo)} changed", flush=True)
    batch = 2000
    with ThreadPoolExecutor(UPLOAD_WORKERS) as pool:
        for start in range(0, len(todo), batch):
            chunk = todo[start:start + batch]
            list(pool.map(lambda item: r2.put_bytes(detail_key(item[0]), item[1][0],
                                                    "application/json", item[1][1]), chunk))
            known.update({aid: digest for aid, (_, digest) in chunk})
            r2.put_json(DETAIL_HASHES, known, cache_control="no-store")
            print(f"  uploaded {start + len(chunk)} of {len(todo)}", flush=True)
    stale = set(known) - set(details)
    if stale:
        for aid in stale:
            known.pop(aid)
        r2.put_json(DETAIL_HASHES, known, cache_control="no-store")
    return len(details)


def run(conn, r2: R2 | None = None) -> str:
    r2 = r2 or R2()
    version = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H%M%SZ")
    prefix = f"v/{version}"
    catalog = build_catalog(conn)
    write_details(conn, r2, catalog)
    r2.put_json(f"{prefix}/catalog.json", catalog)
    r2.put_json(
        "manifest.json",
        {"version": version, "prefix": prefix, "artifacts": len(catalog)},
        cache_control="public, max-age=60",
    )
    return version
