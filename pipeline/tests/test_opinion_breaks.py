from itn.ingest.opinion_breaks import break_at, rejoin
from itn.ingest.supremecourt_gov import split_opinions

HEAD = "The judgment of the Montana Supreme Court is reversed.\nIt is so ordered.\n"
OPEN = "Justice Thomas, with whom Justice Gorsuch joins,\nconcurring.\nThe Court correctly concludes."


def test_ending_moves_back_to_the_opinion_before():
    texts = rejoin([("majority", None, "We granted certiorari."), ("concurrence", "Thomas", HEAD + OPEN)])
    assert texts[0].endswith("It is so ordered.") and texts[1] == OPEN
    assert rejoin([("majority", None, texts[0]), ("concurrence", "Thomas", texts[1])]) == texts


def test_only_the_authors_own_opening_line_counts():
    assert break_at(HEAD + OPEN, "Alito") == 0
    assert break_at("The dissent errs. See post (\nJustice Thomas said so while dissenting", "Thomas") == 0
    assert break_at("x\n" * 3000 + OPEN, "Thomas") == 0
    assert break_at("is\nAffirmed.\nChief Justice Roberts, dissenting.\nI", "Roberts") == 13


def test_majority_text_is_never_cut():
    parts = [("majority", None, "One."), ("majority", None, HEAD + OPEN)]
    assert rejoin(parts) == ["One.", HEAD + OPEN]


def test_split_opinions_when_a_concurrence_starts_mid_page():
    pages = [
        "464 OCTOBER TERM, 2019\nOpinion of the Court\nThe Free Exercise Clause applies.",
        "490 ESPINOZA v. MONTANA\nThomas, J., concurring\n" + HEAD + OPEN,
    ]
    _, parts = split_opinions(pages)
    assert parts[0][1].endswith("It is so ordered.")
    assert parts[1][1].startswith("Justice Thomas, with whom")
