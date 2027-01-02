import datetime as dt

from itn import standing as st


def test_parse_notes_both_sides():
    notes = ("Revokes: EO 13522, December 9, 2009; EO 13708, September 30, 2015 / "
             "Revoked by: EO 14119, March 6, 2024 / See: EO 13771 / Revoked in part by: EO 14001")
    got = st.parse_notes(notes)
    assert ("revoked", False, "source", 13522) in got
    assert ("revoked", False, "source", 13708) in got
    assert ("revoked", False, "target", 14119) in got
    assert ("revoked", True, "target", 14001) in got
    assert not any(n == 13771 for *_, n in got)   # "See:" is not a revocation


def test_exec_text_list_and_sentences():
    text = ("Sec. 2. Revocations. The following executive actions are hereby revoked: "
            "(a) Executive Order 13985 of January 20, 2021 (Advancing Racial Equity); "
            "(b) The Presidential Memorandum of March 13, 2023 (Withdrawal of Certain Areas); "
            "(c) Sections 3 and 4 of Executive Order 14091 of February 16, 2023. "
            "Sec. 3. Other. Executive Order 13834 of May 17, 2018 (Efficient Federal Operations), is hereby "
            "revoked except for sections 6, 7, and 11. Subsequently, the order was revoked in Executive Order 13795. "
            "Executive Order 12975, as amended by Executive Orders 13018 and 13046, is revoked. "
            "No visa issued before this order shall be revoked pursuant to Executive Order 13769.")
    got = {e.target: e for e in st.exec_text_events(text)}
    assert not got[("eo", 13985)].partial
    assert got[("memo", "2023-03-13", "Withdrawal of Certain Areas")].action == "revoked"
    assert got[("eo", 14091)].partial
    assert got[("eo", 13834)].partial
    assert ("eo", 13795) not in got     # past tense: history, not a revocation
    assert ("eo", 13018) not in got     # an amender of the revoked order
    assert ("eo", 12975) in got
    assert ("eo", 13769) not in got     # a visa is revoked, not the order


def test_exec_text_locator_and_numbered_clauses():
    text = ("(12) In order to modify duty treatment: (a) the tariff treatment set forth in Proclamation 8783 with "
            "respect to subheadings 8704.21.00 is terminated. (13) Proclamation 9388 of January 11, 2016, is hereby revoked.")
    got = {e.target for e in st.exec_text_events(text)}
    assert ("proc", 8783) not in got
    assert ("proc", 9388) in got


CITED = {"scotus/536-us-545": "Harris v. United States", "scotus/530-us-466": "Apprendi v. New Jersey",
         "scotus/410-us-113": "Roe v. Wade", "scotus/505-us-833": "Planned Parenthood v. Casey",
         "scotus/432-us-464": "Maher v. Roe", "scotus/518-us-604": "Colorado Republican Federal Campaign Committee v. FEC",
         "scotus/533-us-431": "Federal Election Commission v. Colorado Republican Federal Campaign Committee"}


def test_overruling_names_the_case():
    text = ("Because there is no basis to distinguish them, Harris was inconsistent with Apprendi. "
            "It is, accordingly, overruled. We hold that Roe and Casey must be overruled.")
    got = {e.target[1]: e for e in st.ruling_overrulings(text, CITED)}
    assert set(got) == {"scotus/536-us-545", "scotus/410-us-113", "scotus/505-us-833"}


def test_overruling_numbered_case_and_partial():
    text = "To the extent that Colo-\nrado II has retained any vitality, it is now overruled."
    got = st.ruling_overrulings(text, CITED)
    assert [e.target[1] for e in got] == ["scotus/533-us-431"]
    assert got[0].partial


def test_overruling_ignores_separate_writing_and_quotes():
    text = ("The Court's opinion does not even state what it decides today: that Harris is overruled. "
            "As we said, the cases \u201care overruled,\u201d Harris, at 5.")
    assert st.ruling_overrulings(text, CITED) == []


def test_invalidation_by_defined_name_and_subject_law():
    laws = {"pl/107-155": "Bipartisan Campaign Reform Act of 2002"}
    text = ("This case concerns the Bipartisan Campaign Reform Act of 2002 (BCRA). BCRA was enacted in 2002. "
            "BCRA has many parts. Petitioners argue that BCRA \u00a7 203 is unconstitutional. "
            "In sum, we hold that \u00a7\u00a7 319(a) and (b) violate the First Amendment.")
    got = st.ruling_invalidations(text, laws)
    assert [e.target for e in got] == [("id", "pl/107-155")]
    assert got[0].partial
    assert "319" in got[0].quote


def test_invalidation_president_lacks_authority_targets_recent_orders():
    text = ("The President imposed tariffs in Executive Order 14257 and Executive Order 12947. "
            "Fulfilling that role, we hold that IEEPA does not authorize the President to impose tariffs.")
    got = {e.target for e in st.ruling_invalidations(text, {})}
    assert ("recent", "eo", 14257) in got
    rows = [("eo/14257", "executive_document", "executive_order", "Tariffs", dt.date(2025, 4, 2), {}),
            ("eo/12947", "executive_document", "executive_order", "Old", dt.date(1995, 1, 23), {})]
    index = st.Index(rows)
    assert index.resolve(("recent", "eo", 14257), dt.date(2026, 2, 20)) == "eo/14257"
    assert index.resolve(("recent", "eo", 12947), dt.date(2026, 2, 20)) is None


def test_affirmed_block():
    text = ("On January 20, 2025, the President issued Executive Order No. 14160. The Order provides X. "
            "Plaintiffs sued, arguing that the Executive Order violates the Constitution. The District Court "
            "agreed and preliminarily enjoined the Order\u2019s enforcement. Executive Order No. 14160 cannot stand. "
            "Executive Order No. 14160 is contrary to text. The judgment of the District Court for the District "
            "of New Hampshire is affirmed.")
    got = st.ruling_affirms_block(text)
    assert [e.target for e in got] == [("eo", 14160)]


def test_law_repeals_only_whole_laws():
    text = ("SEC. 3. REPEAL. The Example Act of 2004 (Public Law 108-12; 118 Stat. 4) is repealed. "
            "Section 5 of Public Law 109-3 is repealed. "
            "--Sections 1672 and 1673 of the National Defense Authorization Act for Fiscal Year 2016 (Public Law "
            "114-92; 129 Stat. 1130) are repealed. >> (Public Law 112-141; 126 Stat. 920) is repealed.")
    got = [e.target for e in st.law_repeals(text)]
    assert got == [("pl", 108, 12)]


def test_subject_orders_with_defined_names():
    text = ("Executive Order 14160 (\u201cEO1\u201d) was struck down. The President then issued Executive Order "
            "14418 (\u201cEO2\u201d). EO2 applies to X. EO2 applies to Y. EO2 also does Z. EO1 is gone.")
    assert st.subject_orders(text)[0] == ("eo", 14418)


def test_court_outcome():
    blocked = ("III. Conclusion\nFor the foregoing reasons, the plaintiffs\u2019 motion for a preliminary injunction "
               "is granted. A separate Order follows.")
    assert st.court_outcome(blocked)[0] == "blocked"
    stayed = "CONCLUSION\nThe Government\u2019s motion for a stay pending appeal is GRANTED."
    assert st.court_outcome(stayed)[0] == "unblocked"
    denied = "Conclusion\nThe motion for a temporary restraining order is DENIED."
    assert st.court_outcome(denied)[0] == "denied"
    assert st.court_outcome("Pete appeals. The judgment is AFFIRMED.")[0] is None


def _ev(action, date, partial=False, by="x"):
    return {"action": action, "partial": partial, "by_id": by, "by_title": by, "by_date": dt.date.fromisoformat(date),
            "by_url": None, "quote": "", "rule": "text"}


def test_summarize_precedence():
    assert st.summarize([_ev("revoked", "2021-01-20")])["label"] == "Revoked"
    assert st.summarize([_ev("revoked", "2021-01-20", partial=True)])["status"] == "partly_ended"
    # Reinstated after the revocation: in effect again.
    assert st.summarize([_ev("revoked", "2017-03-28"), _ev("reinstated", "2021-01-20")]) is None
    paused = [_ev("blocked", "2026-03-01")]
    assert st.summarize(paused, paused_live=False) is None
    assert st.summarize(paused, paused_live=True)["status"] == "paused"
    assert st.summarize(paused + [_ev("unblocked", "2026-04-01")], paused_live=True) is None
    assert st.summarize(paused + [_ev("struck_down", "2026-06-30")], paused_live=True)["status"] == "ended"


def test_resolve_events_orders_and_prefers_text():
    rows = [("eo/13492", "executive_document", "executive_order", "Guantanamo", dt.date(2009, 1, 22), {}),
            ("eo/13823", "executive_document", "executive_order", "Protecting America", dt.date(2018, 1, 30), {})]
    index = st.Index(rows)
    scans = {"eo/13823": ("eo/13823", [{"action": "revoked", "target": ["eo", 13492], "partial": True,
                                         "quote": "Section 3 of Executive Order 13492 ... is revoked", "rule": "text"}])}
    notes = {"eo/13492": "Revoked by: EO 13823, January 30, 2018"}
    got = st.resolve_events(index, scans, notes)
    assert len(got) == 1 and got[0]["partial"] and got[0]["rule"] == "text"
    # An "earlier" item dated after its revoker is ignored.
    got = st.resolve_events(index, {}, {"eo/13823": "Revoked by: EO 13492"})
    assert got == []


def test_docket_outcome():
    assert st.docket_outcome("ORDER granting 12 Motion for Preliminary Injunction. Signed by Judge X on 3/28/2025.") == "blocked"
    assert st.docket_outcome("MEMORANDUM OPINION AND ORDER granting in part 5 Motion for Temporary Restraining Order") == "blocked"
    assert st.docket_outcome("PRELIMINARY INJUNCTION. Signed by Judge Y.") == "blocked"
    assert st.docket_outcome("ORDER of USCA as to 40 Notice of Appeal: motion for stay pending appeal is GRANTED") == "unblocked"
    assert st.docket_outcome("ORDER of USCA granting in part stay pending appeal") is None
    assert st.docket_outcome("ORDER denying 30 Motion for Stay Pending Appeal") == "blocked"
    assert st.docket_outcome("ORDER denying 12 Motion for Preliminary Injunction") is None
    assert st.docket_outcome("NOTICE OF APPEAL by Donald J. Trump") is None
    assert st.docket_outcome("Proposed Order PRELIMINARY INJUNCTION RE 81 ORDER GRANTING IN PART 47 MOTION") is None
    assert st.docket_outcome("PRELIMINARY INJUNCTION ORDER. Signed by Judge Jon S. Tigar on 06/13/2025.") == "blocked"
    assert st.docket_outcome("Order Granting Joint Motion To Extend Briefing Schedule Regarding Motion For "
                             "Temporary Restraining Order. Responses due by 12/10/2025") is None
    assert st.docket_outcome("ORDER granting 20 Motion for Leave to File Excess Pages re Motion for Preliminary Injunction") is None
    assert st.docket_outcome("ORDER granting Plaintiffs' motion for a preliminary injunction or, in the alternative, "
                             "for a stay under 5 U.S.C. § 705") == "blocked"


def test_docket_events_use_the_case_subject():
    rows = [("USCOURTS-dcd-1_25-cv-01775", "dcd", "https://www.courtlistener.com/docket/1/x/", dt.date(2026, 7, 1),
             "ORDER of USCA granting stay pending appeal", "unblocked", ["eo/14151"])]
    got = st.docket_events(rows)
    assert st.docket_events([rows[0] + ("Smith v. Trump (United States District Court District of Columbia)",)])[0]["by_title"] \
        == "Smith v. Trump (United States District Court District of Columbia), docket entry"
    assert got[0]["artifact_id"] == "eo/14151" and got[0]["action"] == "unblocked" and got[0]["rule"] == "docket"
    # The later stay clears an earlier pause.
    paused = [_ev("blocked", "2026-06-30")]
    assert st.summarize(paused + [{**got[0]}], paused_live=True) is None
