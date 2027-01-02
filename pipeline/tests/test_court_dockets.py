from itn.ingest.court_dockets import entry_text, parse_package


def test_parse_package():
    assert parse_package("USCOURTS-dcd-1_25-cv-01775") == ("dcd", "1:25-cv-01775")
    assert parse_package("USCOURTS-ca5-26-40024") == ("ca5", "26-40024")
    assert parse_package("USCOURTS-ca4-25-01527") == ("ca4", "25-1527")
    assert parse_package("USCOURTS-ca13-25-01813") == ("cafc", "25-1813")
    assert parse_package("nonsense") is None


def test_entry_text_falls_back_to_documents():
    assert entry_text({"description": " ORDER granting stay "}) == "ORDER granting stay"
    assert entry_text({"description": "", "recap_documents": [{"description": "Preliminary Injunction"}]}) == "Preliminary Injunction"
