import httpx

from itn import pagecheck
from itn.ingest import congress_laws, federal_register

FR_BOT_CHECK = """<!DOCTYPE html>
<html>
  <head>
    <meta http-equiv="content-type" content="text/html; charset=UTF-8" />
    <title>Federal Register :: Request Access</title>
    <script type="importmap" nonce="x">{"imports": {"application": "/assets/application.js"}}</script>
  </head>
  <body><div class="captcha">Please complete the request access form.</div></body>
</html>"""

GOVINFO_NOT_FOUND = """<!DOCTYPE html>
<html lang="en" dir="ltr"><head><title>Page Not Found | GovInfo</title>
<script type="application/json" data-drupal-selector="drupal-settings-json">
{"path":{"baseUrl":"\\/","pathPrefix":"","currentPath":"node\\/139"}}</script>
</head><body>Skip to main content</body></html>"""

# What the old ingest stored from that page once its tags were stripped.
STORED_NOT_FOUND = """    Page Not Found | GovInfo



\t{"path":{"baseUrl":"\\/","pathPrefix":"","currentPath":"node\\/139","currentPathIsAdmin":false}}

      Skip to main content
"""

GPO_FR = """<html>
<head>
<title>Federal Register, Volume 91 Issue 234 (Tuesday, December 8, 2026)</title>
</head>
<body><pre>
[Federal Register Volume 91, Number 234 (Tuesday, December 8, 2026)]
[Presidential Documents]
From the Federal Register Online via the Government Publishing Office [<a href="http://www.gpo.gov">www.gpo.gov</a>]
[FR Doc No: 2026-24997]

Granting Pardon to Joe Louis

By the President of the United States of America
A Proclamation
</pre></body>
</html>"""

GPO_LAW = """<html><body><pre>
[119th Congress Public Law 156]
[From the U.S. Government Publishing Office]

An Act
To require the Consumer Product Safety Commission to promulgate a consumer product
safety standard for certain lithium-ion batteries.
</pre></body></html>"""

OPINION = """Justice Thomas delivered the opinion of the Court.
The window. through which a petitioner may file closed long ago, and the document.
was never filed. The function (if any) of the rule is to bar such claims. Not found
in the statute is any exception; the Court has found no error in that reading."""


def test_bot_check_and_error_pages_are_caught():
    assert "Request Access" in pagecheck.problem(FR_BOT_CHECK)
    assert "Page Not Found" in pagecheck.problem(GOVINFO_NOT_FOUND)
    assert pagecheck.problem(STORED_NOT_FOUND)
    assert pagecheck.problem("") == "empty"
    assert pagecheck.problem("<html><script>window.location = '/x';</script></html>")


def test_redirect_to_a_bot_check_or_error_url_is_caught():
    assert pagecheck.problem(GPO_FR, "https://unblock.federalregister.gov/")
    assert pagecheck.problem(GPO_LAW, "https://www.govinfo.gov/error")


def test_documents_pass():
    assert pagecheck.problem(GPO_FR) is None
    assert pagecheck.gpo_problem(GPO_LAW, "https://www.govinfo.gov/content/pkg/PLAW-119publ156/html/x.htm") is None
    assert pagecheck.problem(OPINION) is None
    assert pagecheck.problem(congress_laws.law_text(GPO_LAW)) is None


def test_gpo_page_must_hold_text_block():
    assert pagecheck.gpo_problem("<html><body>Maintenance tonight.</body></html>") == "no <pre> text block"


META = {"fr_document_number": "2026-24997",
        "raw_text_url": "https://www.federalregister.gov/documents/full_text/text/2026/12/08/2026-24997.txt"}


def test_govinfo_url_from_raw_text_url():
    assert federal_register.govinfo_url(META) == \
        "https://www.govinfo.gov/content/pkg/FR-2026-12-08/html/2026-24997.htm"
    assert federal_register.govinfo_url({"fr_document_number": "x"}) is None


def _client(routes):
    def handler(request):
        status, text, location = routes[str(request.url)]
        headers = {"Location": location} if location else {}
        return httpx.Response(status, text=text, headers=headers)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_fr_bot_check_falls_back_to_govinfo():
    routes = {
        META["raw_text_url"]: (302, "", "https://unblock.federalregister.gov/"),
        "https://unblock.federalregister.gov/": (200, FR_BOT_CHECK, None),
        federal_register.govinfo_url(META): (200, GPO_FR, None),
    }
    with _client(routes) as client:
        assert federal_register.download_text(client, META) == ("ok", GPO_FR)


def test_fr_text_deferred_when_every_source_is_a_bot_check():
    routes = {
        META["raw_text_url"]: (200, FR_BOT_CHECK, None),
        federal_register.govinfo_url(META): (302, "", "https://www.govinfo.gov/error"),
        "https://www.govinfo.gov/error": (200, GOVINFO_NOT_FOUND, None),
    }
    with _client(routes) as client:
        assert federal_register.download_text(client, META) == ("pending", None)


def test_fr_text_missing_only_on_404():
    routes = {META["raw_text_url"]: (404, "", None), federal_register.govinfo_url(META): (404, "", None)}
    with _client(routes) as client:
        assert federal_register.download_text(client, META) == ("missing", None)


def test_new_law_text_is_retried_not_marked_missing():
    import datetime as dt
    today = dt.date(2026, 12, 16)
    assert not congress_laws.text_overdue("2026-12-09", today)
    assert congress_laws.text_overdue("2025-01-03", today)
    assert congress_laws.text_overdue(None, today)


class _Conn:
    def __init__(self, arts=(), comps=()):
        self.arts, self.comps, self.sql = list(arts), list(comps), []

    def execute(self, q, params=None):
        self.sql.append((q, params))
        rows = self.arts if "FROM artifact WHERE text_key" in q else self.comps if "FROM component" in q else []
        return type("R", (), {"fetchall": lambda _s: rows})()

    def commit(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


class _R2:
    def __init__(self, texts):
        self.texts, self.put = texts, {}

    def get_text(self, key):
        return self.texts.get(key)

    def put_text(self, key, text):
        self.put[key] = text


def test_fix_pages_refetches_and_unlinks(monkeypatch):
    from itn.ingest import fix_pages

    arts = [("fr/2026-24997", "executive_document", "text/fr/2026-24997.txt", META),
            ("pl/119-156", "public_law", "text/pl/119-156.txt", {}),
            ("eo/1", "executive_document", "text/eo/1.txt", {})]
    r2 = _R2({"text/fr/2026-24997.txt": FR_BOT_CHECK, "text/pl/119-156.txt": STORED_NOT_FOUND,
              "text/eo/1.txt": GPO_FR})
    writes = _Conn()
    monkeypatch.setattr(fix_pages.db, "connect", lambda: writes)
    routes = {
        META["raw_text_url"]: (200, FR_BOT_CHECK, None),
        federal_register.govinfo_url(META): (200, GPO_FR, None),
        congress_laws.GOVINFO_TEXT.format(c="119", n="156"): (302, "", "https://www.govinfo.gov/error"),
        "https://www.govinfo.gov/error": (200, GOVINFO_NOT_FOUND, None),
    }
    monkeypatch.setattr(fix_pages.http, "client", lambda: _client(routes))
    assert fix_pages.run(_Conn(arts), r2, log=lambda m: None, ids=["eo/2"]) == 2
    assert r2.put == {"text/fr/2026-24997.txt": GPO_FR}
    retired = [p[0] for q, p in writes.sql if q.startswith("UPDATE score")]
    assert retired == ["eo/2", "fr/2026-24997", "pl/119-156"]
    assert any("text_key = NULL" in q and p[-1] == "pl/119-156" for q, p in writes.sql)
