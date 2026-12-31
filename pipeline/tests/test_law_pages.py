import httpx

from itn.ingest import congress_laws, fix_pages, law_pages

# Shaped like GovInfo's two copies of Public Law 117-103.
GPO = """<html><body><pre>
[117th Congress Public Law 103]

[[Page 136 STAT. 752]]

            (1) results; and

[[Page 136 STAT. 753]]


[[Page 136STAT. 754]]


[[Page 136 STAT. 755]]

number of positions.
</pre></body></html>"""

XML = """<?xml version="1.0"?><pLaw xmlns="http://schemas.gpo.gov/xml/uslm"><main>
<section><num>Sec. 1. </num><content>Before.<page>136 STAT. 753</page></content></section>
<division><num>DIVISION N—</num><heading>UKRAINE SUPPLEMENTAL</heading>
<title><num>TITLE I</num><heading>DEPARTMENT OF AGRICULTURE</heading>
<appropriations><heading>Food for Peace</heading><content>For an additional amount for “Food for Peace”,
$100,000,000:<proviso><i> Provided</i>,<sidenote><p>Plan.</p></sidenote> That it is spent by the
<page>136 STAT. 754</page>
Secretary’s staff.</proviso></content></appropriations></title></division>
<section><num>SEC. 2. </num><heading>Limits.</heading><paragraph><num>(1) </num><content>may not increase the
<page>136 STAT. 755</page> number of positions.</content></paragraph></section></main></pLaw>"""


def _client(routes):
    def handle(request):
        status, body = routes.get(str(request.url), (404, ""))
        return httpx.Response(status, text=body)
    return httpx.Client(transport=httpx.MockTransport(handle), follow_redirects=True)


ROUTES = {congress_laws.GOVINFO_TEXT.format(c="117", n="103"): (200, GPO),
          law_pages.GOVINFO_XML.format(c="117", n="103"): (200, XML)}


def test_gaps_only_where_pages_are_empty():
    text = congress_laws.law_text(GPO)
    (start, end, first, after), = law_pages.gaps(text)
    assert (first, after) == (753, 755)
    assert text[start:].startswith("[[Page 136 STAT. 753]]") and text[end:].startswith("[[Page 136 STAT. 755]]")
    assert law_pages.gaps("[[Page 136 STAT. 1]]\n\ntext\n\n[[Page 136 STAT. 2]]\n") == []


def test_missing_pages_are_filled_in_the_plain_text_layout():
    text = law_pages.fill(congress_laws.law_text(GPO), XML)
    assert law_pages.gaps(text) == []
    assert "DIVISION N--UKRAINE SUPPLEMENTAL\n" in text
    assert "    For an additional amount for ``Food for Peace'', " in text
    assert "<<NOTE: Plan.>> That it is spent by the\n\n[[Page 136 STAT. 754]]\n\nSecretary's staff." in text
    assert "SEC. 2. LIMITS." in text and "            (1) may not increase the\n" in text
    # What the plain text already had is unchanged, and nothing is repeated.
    assert text.count("Before.") == 0 and text.count("number of positions.") == 1
    assert text.startswith(congress_laws.law_text(GPO).split("[[Page 136 STAT. 753]]")[0])


def test_fetch_text_leaves_the_gap_when_there_is_no_structured_copy():
    with _client({k: v for k, v in ROUTES.items() if k.endswith(".htm")}) as client:
        assert congress_laws.fetch_text(client, "117", "103") == (congress_laws.law_text(GPO), None)
    with _client({}) as client:
        assert congress_laws.fetch_text(client, "117", "103") == (None, "status 404")


class _Conn:
    def __init__(self, arts=()):
        self.arts, self.sql = list(arts), []

    def execute(self, q, params=None):
        self.sql.append((q, params))
        rows = self.arts if "FROM artifact WHERE text_key" in q else []
        return type("R", (), {"fetchall": lambda _s: rows})()

    def commit(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def _fix(monkeypatch, stored, routes):
    key, put, writes = "text/pl/117-103.txt", {}, _Conn()
    r2 = type("R2", (), {"get_text": lambda _s, k: stored, "put_text": lambda _s, k, t: put.update({k: t})})()
    monkeypatch.setattr(fix_pages.db, "connect", lambda: writes)
    monkeypatch.setattr(fix_pages.http, "client", lambda: _client(routes))
    n = fix_pages.run(_Conn([("pl/117-103", "public_law", key, {})]), r2, log=lambda m: None)
    return n, put.get(key), [q for q, _ in writes.sql if q.startswith("UPDATE score")]


def test_fix_pages_fills_a_law_and_rescores_only_if_the_gap_was_in_the_scored_part(monkeypatch):
    stored = congress_laws.law_text(GPO)
    n, text, retired = _fix(monkeypatch, stored, ROUTES)
    assert n == 1 and "UKRAINE" in text and len(retired) == 1
    monkeypatch.setattr(fix_pages, "SCORED_CHARS", 10)
    assert _fix(monkeypatch, stored, ROUTES)[2] == []
    # Nothing better to be had: the stored text stays.
    assert _fix(monkeypatch, stored, {k: v for k, v in ROUTES.items() if k.endswith(".htm")}) == (0, None, [])
