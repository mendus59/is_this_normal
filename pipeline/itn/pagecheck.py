"""Spot downloads that are not the document asked for.

Some sites answer a text request with status 200 but send a different page: GovInfo
redirects a law it has not published yet to a "Page Not Found" page, and the Federal
Register sends automated clients to a "Request Access" bot check. Storing those put page
code and JavaScript where an item's text should be, and the scorer then read it as the
item. `problem` says why a download (or an already stored text) is such a page.
"""

import re
from urllib.parse import urlsplit

# Where those sites send a request they will not answer with the document.
_BAD_HOSTS = {"unblock.federalregister.gov"}
_BAD_PATH = re.compile(r"^/(?:error|errors?/\d+|404|not-?found|unblock|captcha)\b", re.I)

# The opening words of an error or bot-check page, as a <title> or, once tags are
# stripped, as the first words of the stored text.
_PAGE_TITLES = (r"page not found|not found|request access|access denied|just a moment|"
                r"attention required|are you a robot|security check|captcha|error \d{3}|"
                r"\d{3} error|service unavailable|too many requests")
_TITLE = re.compile(rf"<title[^>]*>\s*[^<]*?\b(?:{_PAGE_TITLES})\b", re.I)
_LEAD = re.compile(rf"\s*(?:{_PAGE_TITLES})\b", re.I)

# Page machinery that never appears in a ruling, law or Federal Register document.
_CODE = re.compile(
    r"<script\b|<noscript\b|<iframe\b|\bdrupalSettings\b|\"baseUrl\"\s*:|"
    r"\bfunction\s*\([\w\s,$]*\)\s*\{|\b(?:var|let|const)\s+[\w$]+\s*=\s*(?:function\b|[\[{])|"
    r"\bwindow\.[\w$]+\s*=|\bdocument\.(?:getElementById|querySelector\w*|cookie|createElement)\b|"
    r"\bcf-chl|challenge-platform|g-recaptcha|h-captcha|enable javascript|enable cookies",
    re.I,
)

# Enough of the start to hold any page's head and scripts, without scanning a whole ruling.
HEAD_CHARS = 20000


def problem(text: str | None, url: str | None = None) -> str | None:
    """Why text is an error, bot-check or script page rather than a document, or None."""
    if url:
        parts = urlsplit(url)
        if parts.hostname in _BAD_HOSTS or _BAD_PATH.match(parts.path or ""):
            return f"redirected to {parts.hostname}{parts.path}"
    if not text or not text.strip():
        return "empty"
    head = text[:HEAD_CHARS]
    if m := _TITLE.search(head):
        return f"page titled {m.group(0).split('>', 1)[-1].strip()[:60]!r}"
    if _LEAD.match(head):
        return f"page starting {head.strip()[:60]!r}"
    if m := _CODE.search(head):
        return f"page code {m.group(0)[:40]!r}"
    return None


def gpo_problem(text: str | None, url: str | None = None) -> str | None:
    """As `problem`, for GovInfo's fixed-width text pages, which always hold a <pre> block."""
    if reason := problem(text, url):
        return reason
    return None if "<pre" in text.lower() else "no <pre> text block"
