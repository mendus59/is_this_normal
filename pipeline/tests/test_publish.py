from itn import ids
from itn.publish.export import band, label_score, percentiles


def test_percentiles_span_0_to_100():
    p = percentiles({"a": 0.1, "b": 0.5, "c": 0.9})
    assert p == {"a": 0.0, "b": 50.0, "c": 100.0}


def test_single_score_is_midpoint():
    assert percentiles({"a": 0.3}) == {"a": 50.0}


def test_bands():
    assert band(95) == "routine"
    assert band(60) == "ordinary"
    assert band(45) == "unusual"
    assert band(20) == "novel"
    assert band(3) == "unprecedented"


def _label(*finals):
    return band(label_score({str(i): f for i, f in enumerate(finals)}, 0.5))


def test_label_leans_on_the_two_least_normal_dimensions():
    assert _label(2, 0, 2, 0, 3) == "unprecedented"      # Dobbs
    assert _label(1, 1, 2, 2) == "novel"                 # the first travel ban
    assert _label(3, 1, 3, 3, 4) == "unusual"            # one clear departure
    assert _label(3, 3, 3, 3, 4) == "ordinary"           # never worse than its worst dimension
    assert _label(4, 4, 4) == _label(4) == "routine"


def test_label_score_skips_unrated_dimensions():
    assert label_score({"a": 4, "b": -1, "c": None}, 0.5) == 100
    assert label_score({"a": -1}, 0.7) == label_score(None, 0.7) == 70


def test_ids():
    assert ids.public_law(117, 169) == "pl/117-169"
    assert ids.scotus_case(597, 215) == "scotus/597-us-215"
    assert ids.usc_section(42, "1983", 2003) == "usc/42/1983@2003"


def test_r2_settings_lists_every_missing_name(monkeypatch):
    import pytest
    from itn.config import MissingSetting, R2Settings

    monkeypatch.setenv("R2_BUCKET", "b")
    for n in ["R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"]:
        monkeypatch.delenv(n, raising=False)
    with pytest.raises(MissingSetting, match="R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY"):
        R2Settings.from_env()


def test_build_details_links_opinions_and_citations():
    from datetime import date

    from itn.publish.export import build_details

    class Cur:
        def __init__(self, rows):
            self.rows = rows

        def __iter__(self):
            return iter(self.rows)

        def fetchall(self):
            return self.rows

    class Conn:
        def execute(self, sql, *params):
            if "kind = %s" in sql and "DISTINCT ON (subject_id)" in sql and params[0][0] == "citation_note":
                return Cur([("scotus/576-us-644", {"summary": "One stretch, in the Court's opinion.",
                                                   "notes": {"7": "Griswold was about marital privacy."},
                                                   "cites": [7]})])
            if "kind = %s" in sql and "DISTINCT ON (subject_id)" in sql:
                return Cur([("scotus/576-us-644", {"summary": "The Court held that states must license same-sex marriages."})])
            if "FROM artifact WHERE in_scope" in sql:
                return Cur([("scotus/576-us-644", "scotus_case", "opinion", "Obergefell v. Hodges",
                             date(2015, 6, 26), True, None, [], None),
                            ("scotus/381-us-479", "scotus_case", "opinion", "Griswold v. Connecticut",
                             date(1965, 6, 7), False, None, [], None)])
            if "FROM component" in sql:
                return Cur([("scotus/576-us-644#0-majority", "scotus/576-us-644", "majority", "Kennedy",
                             [], "text/scotus/576-us-644/0-majority.txt")])
            if "FROM standing_event" in sql:
                return Cur([("scotus/381-us-479", "overruled", True, "scotus/576-us-644", "Obergefell v. Hodges",
                             date(2015, 6, 26), None, "Griswold is overruled in part.", "overruling")])
            if "SELECT id, title FROM artifact" in sql:
                return Cur([("scotus/576-us-644", "Obergefell v. Hodges"),
                            ("scotus/381-us-479", "Griswold v. Connecticut")])
            return Cur([(7, "scotus/576-us-644#0-majority", "scotus/576-us-644", "scotus/381-us-479",
                         "485", "381 U.S. 479", "stretch", "Griswold protected marital privacy only."),
                        (8, "scotus/576-us-644#0-majority", "scotus/576-us-644", "usc/42/1983", None,
                         "42 U.S.C. § 1983", None, None)])

        def commit(self):
            pass

    d = build_details(Conn())
    o = d["scotus/576-us-644"]
    assert o["opinions"][0]["text"] == "text/scotus/576-us-644/0-majority.txt"
    assert [c["title"] for c in o["cites"]] == ["Griswold v. Connecticut", None]
    assert o["cites"][0]["use"] == "stretch" and "use" not in o["cites"][1]
    assert o["cites"][0]["note"] == "Griswold was about marital privacy." and "_id" not in o["cites"][0]
    assert o["citation_notes"] == "One stretch, in the Court's opinion."
    assert o["citation_use"] == {"stretch": 1}
    assert o["brief"].startswith("The Court held") and "brief" not in d["scotus/381-us-479"]
    assert d["scotus/381-us-479"]["cited_by"] == [{"id": "scotus/576-us-644", "title": "Obergefell v. Hodges"}]
    # A made-up event, to check the reader file carries what later items did to an item.
    st = d["scotus/381-us-479"]["standing"]
    assert st["flag"]["label"] == "Partly overruled" and st["events"][0]["by"] == "scotus/576-us-644"
    assert "standing" not in o


def test_changed_details_skips_known_hashes():
    from itn.publish.export import changed_details
    details = {"a": {"id": "a"}, "b": {"id": "b"}}
    first = changed_details(details, {})
    assert set(first) == {"a", "b"}
    known = {aid: digest for aid, (_, digest) in first.items()}
    assert changed_details(details, known) == {}
    details["b"]["title"] = "new"
    assert set(changed_details(details, known)) == {"b"}


def test_catalog_marks_items_the_model_could_not_rate():
    import datetime as dt
    from types import SimpleNamespace as NS
    from itn.publish import export

    def row(aid, raw):
        return (aid, "executive_document", "memorandum", "T", dt.date(2009, 5, 20), True, False, "", [], raw, 0.5,
                None if raw is None else {"scope": 3, "authority": 3})

    class Conn:
        def execute(self, sql, params=()):
            if sql.lstrip().startswith("SELECT a.id"):
                return NS(fetchall=lambda: [row("fr/a", 0.7), row("fr/b", 0.3), row("fr/thin", None), row("fr/new", None)])
            if "FROM citation_use" in sql:
                return NS(fetchall=lambda: [("fr/a", "appropriate", 4), ("fr/a", "improper", 1)])
            if "FROM standing_event" in sql:
                return NS(fetchall=lambda: [("fr/b", "revoked", False, "fr/a", "T", dt.date(2010, 1, 1), None, "", "notes")])
            if "DISTINCT ON (subject_id)" in sql:
                return NS(fetchall=lambda: [("fr/a", {"summary": " Directs  agencies. "}), ("fr/b", {"summary": ""})])
            assert "FROM analysis" in sql and params[0] == ["fr/new", "fr/thin"]
            return NS(fetchall=lambda: [("fr/thin",)])

        def commit(self):
            pass

    cat = {e["id"]: e for e in export.build_catalog(Conn())}
    assert cat["fr/a"]["band"] == "ordinary" and "analysis" not in cat["fr/a"]
    assert cat["fr/thin"].get("analysis") == "insufficient" and "band" not in cat["fr/thin"]
    assert "analysis" not in cat["fr/new"]
    assert cat["fr/a"]["citation_use"] == {"appropriate": 4, "improper": 1} and "citation_use" not in cat["fr/b"]
    assert cat["fr/a"]["brief"] == "Directs agencies." and "brief" not in cat["fr/b"]
    assert cat["fr/b"]["standing"]["label"] == "Revoked" and cat["fr/b"]["standing"]["date"] == "2010-01-01"
    assert "standing" not in cat["fr/a"]
