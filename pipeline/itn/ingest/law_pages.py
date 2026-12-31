"""Fill pages that GovInfo's plain-text copy of a law leaves out.

The plain text of Public Law 117-103 prints the page markers of 136 Stat. 753-789 with
nothing between them, so the Ukraine and COVID-19 supplementals were missing. GovInfo's
structured copy (USLM XML) has those pages. They are written here in the layout of the
plain text, which the reader and the citation extractor expect.
"""

import re
import textwrap
import xml.etree.ElementTree as ET

GOVINFO_XML = "https://www.govinfo.gov/content/pkg/PLAW-{c}publ{n}/uslm/PLAW-{c}publ{n}.xml"
WIDTH = 72

# "[[Page 136 STAT. 753]]"; the plain text sometimes drops the space ("136STAT. 754").
_MARKER = re.compile(r"^\[\[Page (\d+) ?STAT\. ?(\d+)\]\]$", re.M)
# First-line and following indents of each level in the plain text.
_INDENT = {"section": (4, 0), "subsection": (4, 0), "paragraph": (12, 8), "subparagraph": (20, 16),
           "clause": (28, 24), "subclause": (36, 32), "item": (44, 40), "subitem": (52, 48)}
_LEVEL_OF_NUM = [(re.compile(r"\W*\([a-z]\)"), "subsection"), (re.compile(r"\W*\(\d+\)"), "paragraph"),
                 (re.compile(r"\W*\([A-Z]\)"), "subparagraph")]
_CENTERED = {"division", "title", "subtitle", "part", "subpart", "chapter", "appropriations", "level"}
_CHARS = str.maketrans({"—": "--", "–": "-", "“": "``", "”": "''", "‘": "`", "’": "'",
                        "\u00a0": " ", "\u2002": " ", "\u2003": " ", "\u2009": " "})


def gaps(text: str) -> list[tuple[int, int, int, int]]:
    """Runs of pages with no text: (start, end, first page, page after the last), where
    text[start:end] runs from the first empty page's marker to the next page with text."""
    marks = list(_MARKER.finditer(text))
    out = []
    for a, b in zip(marks, marks[1:]):
        if text[a.end():b.start()].strip():
            continue
        if out and out[-1][1] == a.start():
            out[-1] = (out[-1][0], b.start(), out[-1][2], int(b.group(2)))
        else:
            out.append((a.start(), b.start(), int(a.group(2)), int(b.group(2))))
    return out


def _tag(el) -> str:
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


class _Writer:
    def __init__(self):
        self.out, self.buf = [], []
        self.first = self.rest = 0
        self.center = False

    def flush(self):
        text = re.sub(r"\s+", " ", "".join(self.buf)).strip()
        self.buf = []
        if not text:
            return
        if self.center:
            self.out += [line.center(WIDTH).rstrip() for line in textwrap.wrap(text, WIDTH - 20)]
        else:
            self.out += textwrap.wrap(text, WIDTH, initial_indent=" " * self.first,
                                      subsequent_indent=" " * self.rest,
                                      break_long_words=False, break_on_hyphens=False)

    def block(self, first=0, rest=0, center=False, blank=False):
        self.flush()
        self.first, self.rest, self.center = first, rest, center
        if blank and self.out and self.out[-1]:
            self.out.append("")

    def page(self, label):
        self.flush()
        self.out += ["", f"[[Page {label}]]", ""]
        self.first = self.rest


def _plain(el) -> str:
    return "".join(el.itertext())


def _indent(el, inherited: tuple[int, int]) -> tuple[int, int]:
    tag = _tag(el)
    if tag != "level":
        return _INDENT[tag]
    num = next((_plain(k) for k in el if _tag(k) == "num"), "")
    return next((_INDENT[level] for rx, level in _LEVEL_OF_NUM if rx.match(num)), inherited)


def _walk(el, w: _Writer, indent=(4, 0), parent=""):
    tag = _tag(el)
    if tag == "page":
        w.page(re.sub(r"\s+", " ", _plain(el)).strip())
        return
    if tag == "sidenote":
        notes = " ".join(_plain(k).strip() for k in el) or _plain(el)
        if notes.strip():
            w.buf.append(f" <<NOTE: {notes.strip()}>> ".translate(_CHARS))
        return
    if tag in _INDENT or tag == "level":
        indent = _indent(el, indent)
        headed = tag == "section" and any(_tag(k) == "heading" for k in el)
        w.block(*((0, 24) if headed else indent), blank=headed or tag in ("section", "subsection"))
    elif tag in _CENTERED:
        w.block(center=True, blank=True)
    elif tag == "subheading" or (tag == "heading" and (parent == "appropriations" or (
            parent == "level" and not w.buf))):
        w.block(center=True, blank=True)
    elif tag == "continuation":
        w.block(indent[1], indent[1])
    elif tag == "p" and parent != "content":
        w.block(4, 0)
    elif parent in ("title", "division", "appropriations") and tag == "content":
        w.block(4, 0, blank=True)
    upper = tag == "heading" and parent in ("section", "title", "division", "subtitle")
    if el.text:
        w.buf.append((el.text.upper() if upper else el.text).translate(_CHARS))
    for kid in el:
        _walk(kid, w, indent, tag)
        if kid.tail:
            w.buf.append((kid.tail.upper() if upper else kid.tail).translate(_CHARS))
    if tag == "heading" and parent == "section":
        w.block(4, 0, blank=True)
    elif tag == "heading" and parent in _CENTERED:
        w.block(4, 0, blank=True)
    elif tag == "num" and parent in _CENTERED and not "".join(w.buf).endswith("--"):
        if parent in ("title", "division", "subtitle"):  # "TITLE I" over its heading
            w.block(center=True, blank=True)


def render(xml: str) -> str:
    """The body of a USLM law in the plain text's layout, page markers included."""
    root = ET.fromstring(xml)
    main = next((el for el in root.iter() if _tag(el) == "main"), root)
    w = _Writer()
    _walk(main, w)
    w.flush()
    return re.sub(r"\n{3,}", "\n\n", "\n".join(w.out)).strip("\n") + "\n"


def fill(text: str, xml: str) -> str:
    """text with its empty pages taken from the structured copy. A run of pages the
    structured copy lacks too is left as it was."""
    found = gaps(text)
    if not found:
        return text
    full = render(xml)
    at = {int(m.group(2)): m.start() for m in _MARKER.finditer(full)}
    for start, end, first, after in reversed(found):
        if first not in at or after not in at:
            continue
        pages = full[at[first]:at[after]].strip("\n")
        if not gaps(pages + "\n\n" + text[end:end + 40].split("\n")[0]):
            text = text[:start] + pages + "\n\n" + text[end:]
    return text
