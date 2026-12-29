import datetime as dt

from itn.analyze import data, llm, overview as ov, prompts
from itn.analyze.rubric import load_rubric


def _item(summary=None, typ="scotus_case"):
    return data.Item("scotus/505-us-833", typ, "opinion", "Planned Parenthood v. Casey",
                     dt.date(1992, 6, 29), summary, {})


def test_syllabus_that_starts_the_text_is_sent_once():
    syl = "Syllabus. The Court reaffirmed the essential holding of an earlier case. " * 5
    text = syl + " Opinion of the Court. " + "x" * 30_000
    m = ov.material(_item(syl), text)
    assert m.count("reaffirmed the essential holding") == 5
    assert "Official summary" not in m
    assert len(m) <= ov.ITEM_CHARS + 50


def test_official_summary_comes_first_and_text_fills_the_rest():
    m = ov.material(_item("CRS summary: creates a grant program.", "public_law"), "Be it enacted " + "y" * 30_000)
    assert m.startswith("Official summary:\nCRS summary")
    assert "Text (start):\nBe it enacted" in m
    assert len(m) <= ov.ITEM_CHARS + 60
    assert ov.material(_item(), "") == "(no summary or text available)"


def test_prompt_and_schema():
    u = ov.user_prompt(_item(), "text")
    assert "Planned Parenthood v. Casey" in u and "Supreme Court ruling, opinion" in u and "1992-06-29" in u
    assert ov.schema()["required"] == ["summary"]
    assert prompts.system_prompt(load_rubric(), "overview") == ov.SYSTEM
    assert "later" in ov.SYSTEM and "Neutral" in ov.SYSTEM


def test_clean():
    assert ov.clean({"summary": "  The Court   held\nthat X. "}) == "The Court held that X."
    assert ov.clean({"summary": ""}) is None
    assert ov.clean(None) is None


def test_stage_is_configured():
    r = load_rubric()
    assert r["stages"]["overview"] == "haiku" and r["economy"]["stages"]["overview"] == "haiku"
    assert "overview" in llm.MAX_TOKENS and "overview" in llm.EXPECTED_OUT


def test_estimate_is_cents_per_thousand():
    e = ov.estimate([("scotus_case", ov.ITEM_CHARS)] * 1000 + [("public_law", 2_000)] * 10)
    assert e["items"] == 1010 and set(e["by_type"]) == {"scotus_case", "public_law"}
    assert 0.05 < e["usd"] < 1.0


def test_every_stage_is_an_allowed_analysis_kind():
    import re
    from itn.config import migrations_dir
    last = None
    for f in sorted(migrations_dir().glob("*.sql")):
        for m in re.finditer(r"analysis_kind_check CHECK \(kind IN \(([^)]*)\)", f.read_text()):
            last = set(re.findall(r"'(\w+)'", m.group(1)))
    if last is None:
        sql = (migrations_dir() / "001_init.sql").read_text()
        last = set(re.findall(r"'(\w+)'", sql.split("kind           text NOT NULL CHECK (kind IN (", 1)[1].split(")", 1)[0]))
    assert set(llm.MAX_TOKENS) <= last, set(llm.MAX_TOKENS) - last


def test_ruling_material_has_facts_holding_and_ending():
    syl = ("Syllabus. Petitioner challenged a federal ban on corporate spending. " * 60
           + "Held: The ban violates the First Amendment; Austin is overruled. " + "z" * 9_000)
    opinion = "Opinion of the Court. " + "w" * 50_000 + " The judgment is reversed. It is so ordered."
    item = _item(syl[:4000])
    m = ov.ruling_material(item, [syl, opinion])  # official summary cut before "Held:" -> from the text
    assert "Syllabus or summary (start):\nSyllabus. Petitioner" in m
    assert "Holding (from the syllabus):\nHeld: The ban violates" in m
    assert m.count("It is so ordered.") == 1 and "End of the Court's opinion" in m
    assert "Say what the Court decided" in m
    assert len(m) < 14_500
    u = ov.user_prompt(item, [syl, opinion])
    assert "Held: The ban violates" in u


def test_ruling_without_a_syllabus_reads_the_opinion_start_and_end():
    m = ov.ruling_material(_item(), ["Opinion text " * 10])
    assert m.startswith("Court's opinion (start):\nOpinion text") and "End of" not in m
    long = "Question presented. " + "q" * 30_000 + " We therefore hold the mandate is a valid tax."
    m = ov.ruling_material(_item(), [long])
    assert "End of the Court's opinion" in m and m.rstrip().endswith("not only the background.")
    assert "valid tax." in m and len(m) < 13_000
    assert ov.ruling_material(_item(), []).startswith("(no summary")


def test_short_syllabus_with_held_is_sent_whole():
    m = ov.ruling_material(_item("Facts. Held: Affirmed."), ["Opinion short."])
    assert m.startswith("Syllabus or summary:\nFacts. Held: Affirmed.")
    assert "End of the Court's opinion" not in m


def test_session_summaries_round_trip(tmp_path, monkeypatch):
    import contextlib
    import datetime as dt
    import json
    from types import SimpleNamespace as NS

    from itn.analyze import overview

    wrote = []

    class Conn:
        def cursor(self):
            return contextlib.nullcontext(NS(executemany=lambda sql, rows: wrote.extend(rows)))

        def commit(self):
            pass

    monkeypatch.setattr(overview.db, "connect", lambda: contextlib.nullcontext(Conn()))
    item = NS(id="pl/1-1", type="public_law", title="T", as_of=dt.date(2020, 1, 1), effective_date=dt.date(2020, 1, 2),
              summary="Official.", text_keys=["k"])
    monkeypatch.setattr(overview.data, "load_items", lambda c, ids: [item])
    monkeypatch.setattr(overview.data, "text_of", lambda r2, keys, n: "x" * 150_000)
    monkeypatch.setattr(overview, "current", lambda c, ids: {"pl/1-1": "Old."})
    packets, answers = tmp_path / "p.jsonl", tmp_path / "a.jsonl"
    assert overview.export_packets(None, ["pl/1-1"], packets) == 1
    pk = json.loads(packets.read_text())
    assert pk["current"] == "Old." and "50,000 characters left out" in pk["source"]
    good = {"id": "pl/1-1", "prompt_hash": pk["prompt_hash"], "summary": "New."}
    answers.write_text(json.dumps(good) + "\n" + json.dumps({**good, "prompt_hash": "x"}) + "\n")
    assert overview.import_answers("v1", [packets], [answers], "session") == 1
    assert wrote[0][-1].obj == {"summary": "New."}


def test_reviewer_source_keeps_the_whole_syllabus():
    from types import SimpleNamespace as NS

    from itn.analyze import overview
    s = overview.source(NS(summary="Facts. " * 3000 + "Held: yes."), ["a" * 50_000])
    assert "Held: yes." in s and "characters left out" in s and len(s) < 40_000
