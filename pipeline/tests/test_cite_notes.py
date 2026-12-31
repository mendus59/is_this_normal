import datetime as dt
import json
from types import SimpleNamespace as NS

from itn.analyze import cite_notes as cn
from itn.analyze import citation_use as cu
from itn.analyze import data, prompts
from itn.analyze.rubric import load_rubric


def _item():
    return data.Item("scotus/505-us-833", "scotus_case", "opinion", "Planned Parenthood v. Casey",
                     dt.date(1992, 6, 29), None, {})


def _cite(cid, to="scotus/410-us-113"):
    return cu.Cite(cid, to, "410 U. S. 113", "152", "Roe v. Wade", "scotus_case", "1973-01-22",
                   "Roe held ...", "As we said ⟦410 U. S. 113⟧.", "a right of personal privacy", True)


def test_clean_maps_numbers_to_citation_ids():
    out = {"summary": " Two  stretches. ", "notes": [{"n": 2, "note": "second"}, {"n": 1, "note": " first "},
                                                    {"n": 9, "note": "unknown"}, {"n": 1, "note": "dup"}]}
    assert cn.clean(out, [41, 17]) == {"summary": "Two stretches.", "notes": {"17": "second", "41": "first"},
                                       "cites": [17, 41]}
    assert cn.clean({"summary": "", "notes": []}, [1]) is None
    stored = cn.clean(out, [41, 17])
    assert cn.clean(stored, [17, 41]) == stored and cn.clean(stored, [17]) is None


def test_scope_missing_compares_the_flagged_set(monkeypatch):
    monkeypatch.setattr(cn, "flagged", lambda c, ids=None: {"a": {1: ("stretch", "")}, "b": {2: ("improper", ""), 3: ("stretch", "")},
                                                          "c": {4: ("stretch", "")}})
    monkeypatch.setattr(cn, "current", lambda c, ids=None: {"a": {"cites": [1]}, "b": {"cites": [2]}})
    assert cn.scope_ids(None) == ["a", "b", "c"]
    assert cn.scope_ids(None, missing=True) == ["b", "c"]


def test_prompt_carries_verdict_reason_and_text():
    p = cn.user_prompt(_item(), [("opinion of the Court by O'Connor", _cite(5), "stretch", "dicta treated as holding")])
    assert "#1 in the opinion of the Court by O'Connor: cites [scotus/410-us-113] Roe v. Wade" in p
    assert "Verdict: stretch. Check's reason: dicta treated as holding" in p
    assert "⟦410 U. S. 113⟧" in p and "a right of personal privacy" in p
    assert prompts.system_prompt(load_rubric(), cn.STAGE) == cn.SYSTEM
    assert load_rubric()["stages"][cn.STAGE] == "haiku"


def test_import_needs_a_note_for_every_citation(tmp_path, monkeypatch):
    pk = {"id": "x/1", "as_of": "2020-01-01", "cites": [5, 9], "prompt_hash": "h"}
    (tmp_path / "p.jsonl").write_text(json.dumps(pk) + "\n")
    good = {"id": "x/1", "prompt_hash": "h", "summary": "s", "notes": [{"n": 1, "note": "a"}, {"n": 2, "note": "b"}]}
    short = {**good, "notes": [{"n": 1, "note": "a"}]}
    (tmp_path / "a.jsonl").write_text(json.dumps(good) + "\n" + json.dumps({**short, "id": "x/1", "prompt_hash": "bad"}) + "\n")
    rows = []

    class Cur:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def executemany(self, sql, r): rows.extend(r)

    class Conn:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def cursor(self): return Cur()
        def commit(self): pass

    monkeypatch.setattr(cn.db, "connect", lambda: Conn())
    assert cn.import_answers("v1", [tmp_path / "p.jsonl"], [tmp_path / "a.jsonl"], "claude-opus-5-5 (session)",
                             log=lambda m: None) == 1
    assert rows[0][1] == "x/1" and rows[0][6].obj["notes"] == {"5": "a", "9": "b"}


def test_run_stores_the_cleaned_notes(monkeypatch):
    monkeypatch.setattr(cn, "_prepare", lambda r2, ids, log: [(_item(), [("opinion", _cite(5), "stretch", "r")])])
    stored = {}
    monkeypatch.setattr(cn, "_store_clean", lambda aid, note: stored.update({aid: note}))
    p = NS(r2=None, log=lambda m: None, compare=False,
           call=lambda stage, jobs: {j[0]: ({"summary": "s", "notes": [{"n": 1, "note": "why"}]}, 77) for j in jobs})
    out = cn.run(p, ["scotus/505-us-833"])
    assert out["scotus/505-us-833"]["notes"] == {"5": "why"} and stored[77]["cites"] == [5]
    assert cn.estimate([1, 3])["usd"] > 0
