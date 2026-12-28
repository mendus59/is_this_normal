import datetime as dt

from itn.analyze import data, explain as ex, llm, prompts
from itn.analyze.rubric import load_rubric


def _item(typ="executive_document", aid="fr/2020-05794", title="Declaring a National Emergency Concerning COVID-19"):
    return data.Item(aid, typ, "proclamation", title, dt.date(2020, 3, 13), None, {"president": "trump"})


DIMS = {"authority": {"final": 3, "rating": 3, "evidence": ["fr/2009-25612"], "reason": "The NEA supports it."},
        "analogs": {"final": 1, "rating": 1, "evidence": ["fr/2009-25612"], "reason": "Few pandemic emergencies."}}


class Cur:
    def __init__(self, rows):
        self.rows = rows

    def __iter__(self):
        return iter(self.rows)

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


def test_stage_is_configured():
    r = load_rubric()
    assert r["stages"]["explanation"] == "sonnet" and r["economy"]["stages"]["explanation"] == "haiku"
    assert "explanation" in llm.MAX_TOKENS and "explanation" in llm.EXPECTED_OUT
    assert prompts.system_prompt(r, "explanation") == ex.SYSTEM
    assert "Never mention later events" in ex.SYSTEM and "Never invent an id" in ex.SYSTEM
    assert 'Never mention "the material"' in ex.SYSTEM


def test_schema_requires_every_field():
    s = ex.schema()
    assert s["required"] == ["situation", "why", "precedent", "similar", "authorities", "comparable"]
    assert s["properties"]["situation"]["enum"] == ["precedented", "new_use", "new_situation"]


def test_prompt_carries_rating_reasons_and_material():
    related = [{"id": "fr/2009-25612", "title": "H1N1 national emergency", "date": "2009-10-28"}]
    history = [{"id": "usc/50/1621", "earlier_items_citing_it": 40}]
    u = ex.user_prompt(_item(), "Declares a national emergency over the outbreak.", "novel", DIMS, related, history)
    assert "Overall rating: novel" in u and "analogs: novel. Few pandemic emergencies." in u
    assert "H1N1 national emergency" in u and "usc/50/1621" in u
    assert "as of 2020-03-12" in u and "president/trump" in u


def test_clean_keeps_only_links_the_model_was_shown():
    out = {"situation": "new_situation", "why": "  A pandemic  emergency. ", "precedent": "",
           "similar": [{"id": "fr/2009-25612", "how": "Declared an emergency for H1N1."},
                       {"id": "fr/2099-1", "how": "invented"}, {"id": "fr/2009-25612", "how": "dup"},
                       {"id": "usc/50/1621", "how": "a Code section is not a precedent"}],
           "authorities": [{"id": "usc/50/1621", "usual_use": "Sanctions emergencies."}],
           "comparable": "Earlier outbreaks were handled by health declarations."}
    e = ex.clean(out, {"fr/2009-25612", "usc/50/1621"})
    assert e["why"] == "A pandemic emergency." and e["situation"] == "new_situation"
    assert e["similar"] == [{"id": "fr/2009-25612", "how": "Declared an emergency for H1N1."}]
    assert e["authorities"][0]["id"] == "usc/50/1621"
    assert ex.clean({"why": ""}, set()) is None
    assert ex.clean({"why": "x", "situation": "weird"}, set())["situation"] == "precedented"


def test_related_items_are_filtered_to_the_as_of_date_in_the_query():
    seen = {}

    class Conn:
        def execute(self, sql, params):
            seen["sql"], seen["params"] = sql, params
            return Cur([("fr/2009-25612", "executive_document", "H1N1 emergency", dt.date(2009, 10, 28), "s",
                         {"president": "obama"})])

        def commit(self):
            pass

    out = ex.related_items(Conn(), _item(), ["fr/2009-25612", "fr/2020-05794"],
                           [{"id": "fr/2014-1"}], {"fr/2009-25612": "Declared an emergency."})
    assert "effective_date <= %s" in seen["sql"] and seen["params"][2] == dt.date(2020, 3, 12)
    assert "fr/2020-05794" not in seen["params"][1]           # never the item itself
    assert out == [{"id": "fr/2009-25612", "title": "H1N1 emergency", "date": "2009-10-28",
                    "kind": "presidential document", "relied_on_by_rating": True, "same_actor": False,
                    "summary": "Declared an emergency."}]


def test_use_history_counts_earlier_citations_only():
    seen = {}

    class Conn:
        def execute(self, sql, params):
            seen["params"] = params
            return Cur([("fr/2001-1", "executive_document", "Earlier emergency", dt.date(2001, 9, 14)),
                        ("fr/2019-2", "executive_document", "Border emergency", dt.date(2019, 2, 15))])

        def commit(self):
            pass

    h = ex.use_history(Conn(), _item(), [{"to": "usc/50/1621", "title": "50 U.S.C. 1621", "context": "under the NEA"}])
    assert seen["params"][2] == dt.date(2020, 3, 12)
    assert h[0]["earlier_items_citing_it"] == 2 and h[0]["first_cited"] == "2001-09-14"
    assert h[0]["by_kind"] == {"presidential document": 2}
    assert [e["id"] for e in h[0]["latest_examples"]] == ["fr/2001-1", "fr/2019-2"]


def test_current_reads_explanations_of_the_current_score():
    class Conn:
        def execute(self, sql, params):
            assert "ex.created_at >= sa.created_at" in sql and "s.current" in sql
            return Cur([("fr/2020-05794", {"situation": "precedented", "why": "Follows the H1N1 order.",
                                           "similar": [{"id": "fr/2009-25612", "how": "Same kind."}],
                                           "authorities": [], "precedent": "", "comparable": ""}),
                        ("fr/2020-1", {"why": ""})])

        def commit(self):
            pass

    out = ex.current(Conn())
    assert list(out) == ["fr/2020-05794"] and out["fr/2020-05794"]["similar"][0]["id"] == "fr/2009-25612"


def test_estimate_is_a_few_dollars_on_haiku():
    e = ex.estimate(["executive_document"] * 10_000, "haiku")
    assert e["items"] == 10_000 and 1 < e["usd"] < 15
    assert ex.estimate(["executive_document"] * 10_000, "sonnet")["usd"] > 10 * e["usd"]


def test_reader_file_carries_rating_and_analysis():
    from itn.publish.export import build_details

    class Conn:
        def execute(self, sql, *_):
            if "kind = 'explanation'" in sql:
                return Cur([("fr/2020-05794", {"situation": "new_situation", "why": "A pandemic.",
                                               "similar": [{"id": "fr/2009-25612", "how": "H1N1."}],
                                               "authorities": [], "precedent": "", "comparable": "Outbreaks."})])
            if "DISTINCT ON (subject_id)" in sql:
                return Cur([])
            if "FROM artifact WHERE in_scope" in sql:
                return Cur([("fr/2020-05794", "executive_document", "proclamation", "COVID-19 emergency",
                             dt.date(2020, 3, 13), True, None, [], "text/x.txt")])
            if "FROM component" in sql:
                return Cur([])
            if "SELECT id, title FROM artifact" in sql:
                return Cur([("fr/2020-05794", "COVID-19 emergency"), ("fr/2009-25612", "H1N1 emergency")])
            if "SELECT id, effective_date FROM artifact" in sql:
                return Cur([("fr/2009-25612", dt.date(2009, 10, 28))])
            if "FROM score WHERE current" in sql:
                return Cur([("fr/2020-05794", DIMS)])
            return Cur([])

        def commit(self):
            pass

    catalog = [{"id": "fr/2020-05794", "band": "novel", "percentile": 12.5}]
    r = build_details(Conn(), catalog)["fr/2020-05794"]["rating"]
    assert r["band"] == "novel" and r["percentile"] == 12.5
    assert r["dimensions"][1] == {"name": "analogs", "rating": "novel", "reason": "Few pandemic emergencies."}
    assert r["analysis"]["similar"] == [{"id": "fr/2009-25612", "how": "H1N1.", "title": "H1N1 emergency",
                                         "date": "2009-10-28"}]
    assert "rating" not in build_details(Conn())["fr/2020-05794"]


def test_session_answers_round_trip(tmp_path, monkeypatch):
    import contextlib
    import json
    from types import SimpleNamespace as NS

    wrote = []

    class Conn:
        def cursor(self):
            return contextlib.nullcontext(NS(executemany=lambda sql, rows: wrote.extend(rows)))

        def commit(self):
            pass

    monkeypatch.setattr(ex.db, "connect", lambda: contextlib.nullcontext(Conn()))
    item = NS(id="fr/2020-1", type="executive_document", subtype=None, title="T", as_of=dt.date(2020, 1, 1),
              effective_date=dt.date(2020, 1, 2), actor="x", summary="s")
    got = {item.id: {"related": [], "history": [], "allowed": {"eo/1"}, "dims": DIMS}}
    monkeypatch.setattr(ex, "materials", lambda r2, ids, log: ([item], got, {item.id: "ordinary"}, {}))
    monkeypatch.setattr(ex, "bands", lambda c: {item.id: "ordinary"})
    packets, answers = tmp_path / "p.jsonl", tmp_path / "a.jsonl"
    assert ex.export_packets(None, [item.id], packets) == 1
    pk = json.loads(packets.read_text())
    assert "Overall rating: ordinary." in pk["prompt"]
    good = {"id": item.id, "prompt_hash": pk["prompt_hash"], "situation": "precedented", "why": "Usual.",
            "similar": [{"id": "eo/1", "how": "Same."}, {"id": "eo/2", "how": "Not shown."}]}
    answers.write_text(json.dumps(good) + "\n" + json.dumps({**good, "prompt_hash": "x"}) + "\n")
    assert ex.import_answers("v1", [packets], [answers], "session") == 1
    assert wrote[0][-1].obj["similar"] == [{"id": "eo/1", "how": "Same."}]
    assert not wrote[0][4].endswith("-compare")
    monkeypatch.setattr(ex, "bands", lambda c: {item.id: "novel"})
    assert ex.import_answers("v1", [packets], [answers], "session") == 0
