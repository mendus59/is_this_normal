from itn.ingest import opinion_split as os_

MAJ = "Justice Kennedy delivered the opinion of the Court.\n" + "The Court holds this. " * 40 + "\nIt is so ordered.\n"
SOU = "Justice Souter, with whom Justice Stevens, Justice Ginsburg, and Justice Breyer join,\ndissenting.\n" + "I dissent. " * 40
BRE = "Justice Breyer, dissenting.\n" + "I also dissent. " * 30


def test_a_dissent_left_inside_the_courts_opinion_is_cut_out():
    new = os_.resplit([("majority", "Kennedy", MAJ + SOU), ("dissent", "Breyer", BRE)])
    assert [(k, a) for k, a, _ in new] == [("majority", "Kennedy"), ("dissent", "Souter"), ("dissent", "Breyer")]
    assert new[0][2].endswith("It is so ordered.") and new[1][2].startswith("Justice Souter")


def test_a_byline_broken_over_two_parts_is_joined_and_named():
    a, b = "Justice Breyer, with whom Justice Stevens, Justice", "Souter, and Justice Ginsburg join, dissenting.\n" + "X. " * 50
    new = os_.resplit([("majority", "Scalia", "Justice Scalia delivered the opinion of the Court.\nY."),
                       ("dissent", "Breyer", a), ("dissent", "Souter", b)])
    assert [(k, a_) for k, a_, _ in new] == [("majority", "Scalia"), ("dissent", "Breyer")]
    assert new[1][2].startswith("Justice Breyer, with whom") and "Souter, and Justice Ginsburg" in new[1][2]


def test_a_preliminary_print_is_split_into_its_opinions():
    cover = "Page Proof Pending Publication\nPRELIMINARY PRINT\nVolume 597 U. S. Part 2\nOFFICIAL REPORTS"
    counsel = "Page Proof Pending Publication\n" + "Jane Doe argued the cause for petitioner. " * 8 + "\n"
    body = counsel + MAJ.replace("Kennedy", "Kavanaugh") + "Justice Gorsuch, dissenting.\n" + "No. " * 40
    new = os_.resplit([("majority", None, cover), ("majority", None, body)])
    assert [(k, a) for k, a, _ in new] == [("syllabus", None), ("majority", "Kavanaugh"), ("dissent", "Gorsuch")]


def test_an_opinion_stored_page_by_page_is_one_opinion():
    pages = [("majority", "Per Curiam", "Per Curiam.\n" + "A. " * 100), ("majority", "Per Curiam", "B. " * 100),
             ("concurrence", "Ginsburg", "Justice Ginsburg, concurring.\n" + "C. " * 30)]
    new = os_.resplit(pages)
    assert [(k, a) for k, a, _ in new] == [("majority", "Per Curiam"), ("concurrence", "Ginsburg")]


def test_the_end_of_an_opinion_filed_under_the_next_goes_back():
    new = os_.resplit([("majority", "Kennedy", MAJ[:-20]), ("dissent", "Breyer", "It is so ordered.\n" + BRE)])
    assert new[0][2].endswith("It is so ordered.") and new[1][2].startswith("Justice Breyer")


def test_a_well_split_ruling_is_left_alone_and_loaders_keep_rows():
    parts = [("majority", "Kennedy", MAJ), ("dissent", "Souter", SOU), ("dissent", "Breyer", BRE)]
    assert not os_.changed(parts, os_.resplit(parts))
    # Stored author scraps are not a reason to rewrite.
    assert not os_.changed([("majority", "Kennedy V", MAJ)], os_.resplit([("majority", "Kennedy V", MAJ)]))
    comps = [({"id": f"scotus/1-us-1#{i}-{k}", "kind": k, "author": a, "joined_by": ["X"]}, t)
             for i, (k, a, t) in enumerate(parts)]
    assert os_.components("scotus/1-us-1", comps) is comps
    merged = [comps[0][0], comps[2][0]]
    out = os_.components("scotus/1-us-1", [(merged[0], MAJ + SOU), (merged[1], BRE)])
    assert [c["id"] for c, _ in out] == ["scotus/1-us-1#0-majority", "scotus/1-us-1#1-dissent", "scotus/1-us-1#2-dissent"]
    assert out[2][0]["joined_by"] == ["X"] and out[1][0]["joined_by"] == []


def test_carry_keeps_checks_and_notes_for_unchanged_citations():
    from types import SimpleNamespace as NS
    calls = []

    class Cur:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def executemany(self, sql, rows): calls.append(("many", rows))

    class Conn:
        def cursor(self): return Cur()
        def execute(self, sql, params=()):
            calls.append((sql, params))
            if sql.startswith("SELECT c.id"):
                return NS(fetchall=lambda: [(101, "scotus/1", "5", "1 U. S. 1", "ctx"), (102, "scotus/2", None, "2 U. S. 2", "new")])
            if sql.startswith("SELECT id, output"):
                return NS(fetchall=lambda: [(9, {"summary": "s", "notes": {"7": "why", "8": "gone"}, "cites": [7, 8]})])
            return NS(fetchall=lambda: [])

    kept = {("scotus/1", "5", "1 U. S. 1", "ctx"): [("scotus/1", "5", "1 U. S. 1", "ctx", 55, "stretch", None, None,
                                                    "stretch", "r", True, 7)]}
    os_.carry(Conn(), "scotus/x", kept)
    assert ("many", [(101, 55, "stretch", None, None, "stretch", "r", True)]) in calls
    upd = [p for s, p in calls if isinstance(s, str) and s.startswith("UPDATE analysis")][0]
    assert upd[0].obj == {"summary": "s", "notes": {"101": "why"}, "cites": [101]} and upd[1] == 9


def test_old_style_bylines_and_short_statements_stay_apart():
    white = "Mr. Justice White, with whom concurred Mr. Justice\nHarlan, dissenting.\n" + "W. " * 80
    short = "Mr. Justice Black concurs in the result."
    parts = [("majority", "Fuller", "Mr. Chief Justice Fuller delivered the opinion of the Court.\n" + "F. " * 80),
             ("dissent", "White", white), ("concurrence", "Black", short),
             ("dissent", "Me. Justice Stewart", "Me. Justice Stewart, dissenting.\n" + "S. " * 40),
             ("concurrence", "Me. Justice White", "Me. Justice White, concurring.\n" + "X. " * 40)]
    new = os_.resplit(parts)
    assert [a for _, a, _ in new] == ["Fuller", "White", "Black", "Me. Justice Stewart", "Me. Justice White"]
    assert not os_.changed(parts, new)
