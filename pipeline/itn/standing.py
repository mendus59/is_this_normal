"""Free: whether each item is still in effect, read from the items that came after it.

No model is involved. Every flag comes from a later item's own words or from official
metadata about it:

- Executive documents: the Federal Register's disposition notes ("Revoked by: EO 14009",
  "Supersedes: EO 13756") and later presidential documents that say an earlier one "is
  hereby revoked".
- Rulings: a later ruling's controlling opinion that expressly overrules it ("Harris is
  overruled"), using the same express-overruling rule the scoring stage uses.
- Laws: a later ruling whose controlling opinion holds a provision of the law
  unconstitutional or invalid, and a later law that repeals it outright.

These flags describe what happened after an item, so they are shown to readers and never
fed into an item's own analysis, which only sees material from before its as-of date.
"""

import datetime as dt
import re
from dataclasses import dataclass, field

# Bump to rescan every stored text with the current rules.
RULES_VERSION = "2"   # 2: section repeals of a law are no longer read as whole repeals

MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"


@dataclass
class Event:
    """One later item's act on an earlier one."""
    action: str                 # revoked, superseded, overruled, struck_down, repealed, reinstated
    target: tuple               # ("eo", 13769), ("proc", 9645), ("memo", "2020-02-19", "title"), ("id", "scotus/536-us-545")
    partial: bool = False
    quote: str = ""
    source: str = "text"        # text or notes

    def as_dict(self) -> dict:
        return {"action": self.action, "target": list(self.target), "partial": self.partial,
                "quote": self.quote, "source": self.source}


# --- Federal Register disposition notes -------------------------------------------------

# Labels as the Federal Register writes them, each with the action it records and whether it
# reads from the target's side ("Revoked by") or the source's side ("Revokes").
_NOTE_LABELS = {
    "revoked by": ("revoked", False, "target"), "revoked in part by": ("revoked", True, "target"),
    "partially revoked by": ("revoked", True, "target"),
    "superseded by": ("superseded", False, "target"), "superseded in part by": ("superseded", True, "target"),
    "partially superseded by": ("superseded", True, "target"),
    "rescinded by": ("revoked", False, "target"), "terminated by": ("revoked", False, "target"),
    "reinstated by": ("reinstated", False, "target"),
    "revokes": ("revoked", False, "source"), "revokes in part": ("revoked", True, "source"),
    "partially revokes": ("revoked", True, "source"),
    "supersedes": ("superseded", False, "source"), "supersedes in part": ("superseded", True, "source"),
    "partially supersedes": ("superseded", True, "source"),
    "rescinds": ("revoked", False, "source"), "terminates": ("revoked", False, "source"),
    "reinstates": ("reinstated", False, "source"),
}
_NOTE_LABEL = re.compile(r"([A-Z][A-Za-z ]{2,40}?)\s*:\s")
# "EO 13756", "E.O. 13756", "EP 14041" (a typo in one note), "Executive Order 13756".
_NOTE_EO = re.compile(r"\b(?:E\.?\s?O\.?|EP|Executive Order)\s*(?:No\.?\s*)?(\d{4,5})\b")


def parse_notes(notes: str | None) -> list[tuple[str, bool, str, int]]:
    """(action, partial, side, eo_number) for each executive order a note names under a
    label that records a revocation, supersession or reinstatement."""
    if not notes:
        return []
    out = []
    parts = list(_NOTE_LABEL.finditer(notes))
    for i, m in enumerate(parts):
        label = re.sub(r"\s+", " ", m.group(1)).strip().lower()
        meaning = _NOTE_LABELS.get(label)
        if not meaning:
            continue
        body = notes[m.end(): parts[i + 1].start() if i + 1 < len(parts) else len(notes)]
        for n in _NOTE_EO.findall(body):
            out.append((meaning[0], meaning[1], meaning[2], int(n)))
    return out


# --- Later presidential documents' text --------------------------------------------------

_WS = re.compile(r"\s+")
_PAGE = re.compile(r"\[\[Page \d+\]\]")
# Present-tense revoking words. "was revoked" recounts history and is left out.
_REVOKING = re.compile(
    r"\b(?:is|are)\s*,?\s*(?:hereby\s+|also\s+|further\s+)?(revoked|rescinded|superseded|terminated)\b"
    r"|\b(?:I\s+(?:hereby\s+)?|hereby\s+)(revoke|rescind|supersede|terminate)\b"
    r"|\bI\s+am\s+(?:hereby\s+)?(revoking|rescinding)\b"
    r"|\b(?:order|proclamation|memorandum)\s+(?:hereby\s+)?(supersedes|revokes|rescinds)\b"
    r"|\b(?:is|are)\s*,?\s*(?:hereby\s+)?(reinstated)\b|\bhereby\s+(reinstate)\b", re.IGNORECASE)
_ACTION = {"revoked": "revoked", "revoke": "revoked", "revoking": "revoked", "rescinded": "revoked",
           "rescind": "revoked", "rescinding": "revoked", "terminated": "revoked", "terminate": "revoked",
           "superseded": "superseded", "supersede": "superseded", "reinstated": "reinstated",
           "reinstate": "reinstated", "supersedes": "superseded", "revokes": "revoked",
           "rescinds": "revoked"}
_REF = re.compile(
    r"\b(?:Executive|Exec\.)\s+Orders?\s+(?:No\.?\s*|Nos\.?\s*)?(?P<eo>\d{5})\b"
    r"|\b(?:Proclamations?|Proc\.)\s+(?:No\.?\s*|Nos\.?\s*)?(?P<proc>\d{4,5})\b"
    rf"|\b(?:Presidential\s+|National\s+Security\s+Presidential\s+)?Memorandum\s+of\s+(?P<memo>(?:{MONTHS})\s+\d{{1,2}},\s+\d{{4}})"
    r"(?:\s*\((?P<memo_title>[^()]{5,200})\))?")
# Bare follow-on numbers in a list: "Executive Orders 13985, 14035, and 14091".
_MORE_NUMBERS = re.compile(r"^(?:\s*(?:of\s+(?:" + MONTHS + r")\s+\d{1,2},\s+\d{4})?\s*(?:\([^()]{0,200}\))?\s*(?:,|and|,\s*and)\s*(\d{4,5})\b)")
_PART = re.compile(r"\b(?:sections?|subsections?|secs?\.|paragraphs?|parts?\s+[IVX\d]|clauses?)\s*[\d(]"
                   r"|\bto\s+the\s+extent\b|\bexcept\b|\binsofar\b|\bas\s+it\s+(?:relates|applies)\b", re.IGNORECASE)
# Where a "the following are hereby revoked:" list ends: the next section heading.
_SECTION = re.compile(r"\bSec(?:tion)?\.\s+\d+\.")
_LIST_INTRO = re.compile(r"\bfollowing\b[^.:]{0,160}\b(?:is|are)\s*,?\s*(?:hereby\s+)?(revoked|rescinded|superseded)\s*:"
                         r"|\bhereby\s+(revoke|rescind)\b[^.:]{0,40}\bfollowing\b[^.:]{0,120}:", re.IGNORECASE)
# After the verb, only words that carve out part of the document make it partial ("is hereby
# revoked except for sections 6, 7, and 11"), not "as of the dates in section 7".
_PART_AFTER = re.compile(r"\b(?:except|to\s+the\s+extent|insofar|only\s+(?:as|with|in))\b", re.IGNORECASE)
# A document named as an amender of the one revoked ("Executive Order 12975, as amended by
# Executive Orders 13018 and 13046, is revoked") is not itself revoked.
_AMENDER = re.compile(r"\b(?:amended|modified|supplemented|extended|continued)\s+(?:by|in)\s*(?:Executive\s+Orders?|Proclamations?)?\s*(?:No\.?\s*)?[\d,\s]*(?:and\s+)?$",
                      re.IGNORECASE)
# A ref that only locates the thing revoked ("the tariff treatment set forth in Proclamation
# 8783 ... is terminated", "the emergency declared in Executive Order 13194") is not the
# document being revoked. The Federal Register's notes still record those that are.
_LOCATOR = re.compile(r"\b(?:set\s+forth|established|provided|described|declared|identified|specified|listed|imposed|"
                      r"granted|issued|taken|modified)\s+(?:in|by|under|pursuant\s+to)\s*$|\b(?:pursuant\s+to|under)\s*$",
                      re.IGNORECASE)
_SKIP = re.compile(r"\b(?:visas?|licen[cs]es?|permits?|clearances?|designations?|authorizations?)\b[^.]{0,40}$",
                   re.IGNORECASE)


def _clean(text: str) -> str:
    return _WS.sub(" ", _PAGE.sub(" ", text or ""))


def _sentences(text: str):
    """Sentences, with an inline list kept whole up to the next section heading."""
    start = 0
    for m in re.finditer(r"(?<!\b[A-Z])(?<!\bNo)(?<!\bU\.S)(?<!\bSec)(?<!\bsec)\.(?:''|\")?\s+(?=[A-Z(\[`])"
                         r"|\s(?=\(\d{1,3}\)\s)", text):
        yield start, text[start:m.end()]
        start = m.end()
    if start < len(text):
        yield start, text[start:]


def _refs(segment: str):
    """(target, start) for each document a revoking passage names."""
    for m in _REF.finditer(segment):
        if m.group("eo"):
            yield ("eo", int(m.group("eo"))), m.start()
            kind = "eo"
        elif m.group("proc"):
            yield ("proc", int(m.group("proc"))), m.start()
            kind = "proc"
        else:
            try:
                date = dt.datetime.strptime(m.group("memo"), "%B %d, %Y").date().isoformat()
            except ValueError:
                continue
            yield ("memo", date, (m.group("memo_title") or "").strip()), m.start()
            continue
        rest = segment[m.end():]
        while (more := _MORE_NUMBERS.match(rest)):
            yield (kind, int(more.group(1))), m.end()
            rest = rest[more.end():]


def exec_text_events(text: str) -> list[Event]:
    """What a presidential document's text revokes, supersedes or reinstates."""
    text = _clean(text)
    events: list[Event] = []
    seen = set()

    def add(action, target, partial, quote):
        key = (action, target)
        if key in seen:
            return
        seen.add(key)
        events.append(Event(action, target, partial, quote[:400]))

    # Lists: "The following executive actions are hereby revoked: (a) Executive Order 13985 ...".
    for m in _LIST_INTRO.finditer(text):
        action = _ACTION[(m.group(1) or m.group(2)).lower()]
        end = _SECTION.search(text, m.end())
        body = text[m.end(): end.start() if end else min(len(text), m.end() + 20000)]
        for item in re.split(r";\s*|\s\((?=[a-z]{1,3}\)\s)", body):
            for target, pos in _refs(item):
                if _AMENDER.search(item[max(0, pos - 80):pos]) or _LOCATOR.search(item[max(0, pos - 40):pos]):
                    continue
                add(action, target, bool(_PART.search(item[max(0, pos - 80):pos]))
                    or bool(_PART_AFTER.search(item)), item)
    for start, sent in _sentences(text):
        if not (m := _REVOKING.search(sent)):
            continue
        action = _ACTION[next(g for g in m.groups() if g).lower()]
        if _LIST_INTRO.search(sent):
            continue
        # The thing revoked must be a presidential document, not a visa, permit or license.
        before = sent[:m.start()]
        if _SKIP.search(before[-80:]) and not _REF.search(before[-200:]):
            continue
        # "X is hereby revoked" names X before the verb; "I hereby revoke X" and "this order
        # supersedes X" name it after. What follows "is revoked, as it is inconsistent with
        # Section 3 of Executive Order 14148" is a reason, not another document revoked.
        passive = bool(m.group(1) or m.group(len(m.groups()) - 1))
        for target, pos in _refs(sent):
            if (pos > m.start()) if passive else (pos < m.start()):
                continue
            near = sent[max(0, pos - 80): pos]
            if _AMENDER.search(near) or _LOCATOR.search(near[-40:]):
                continue
            partial = bool(_PART.search(near)) or bool(_PART_AFTER.search(sent[m.start(): m.start() + 200]))
            add(action, target, partial, sent.strip())
    return events


# --- Later rulings: express overrulings ---------------------------------------------------

# Party names that do not identify a case on their own.
_GENERIC = {"united", "states", "state", "america", "commissioner", "city", "county", "department",
            "secretary", "board", "people", "company", "inc", "corp", "co", "the", "of", "in", "re", "ex",
            "parte", "commonwealth", "federal", "national", "attorney", "general", "district", "court", "us",
            "planned", "parenthood", "estate", "town", "village", "school", "trustees", "director", "warden",
            "superintendent", "administrator", "office", "bureau", "agency", "comm'n", "commission",
            "election", "labor", "relations", "trade", "communications", "securities", "exchange"}
_HYPHEN_BREAK = re.compile(r"(?<=[a-z])-\s+(?=[a-z])")
_SEPARATE_WRITING = re.compile(r"\b(?:the\s+Court's\s+opinion|the\s+majority|the\s+Court\s+today|the\s+plurality)\b",
                               re.IGNORECASE)
_CLOSING_QUOTE = re.compile(r"overruled[,.]?\s*[”\"]")
_PARTIAL_OVERRULE = re.compile(r"\b(?:insofar|to\s+the\s+extent|in\s+(?:relevant\s+)?part|this\s+part|that\s+part|"
                               r"the\s+part\s+of|portions?\s+of)\b", re.IGNORECASE)
_VERB_AFTER = re.compile(r"\boverrule\b", re.IGNORECASE)
_VERB_BEFORE = re.compile(r"\boverruled\b", re.IGNORECASE)


def case_names(title: str) -> tuple[str | None, str | None]:
    """(first, second) distinctive party name of a case title: "Roe v. Wade" -> ("Roe",
    "Wade"); "Harris v. United States" -> ("Harris", None)."""
    names = []
    for part in re.split(r"\s+v\.?\s+", title or "", maxsplit=1)[:2]:
        words = [w for w in re.findall(r"[A-Z][A-Za-z'’\-]+", part) if w.lower().strip("'’") not in _GENERIC]
        names.append(re.sub(r"['’]s?$", "", words[0]) if words else None)
    first, second = (names + [None, None])[:2]
    # "Federal Election Comm'n v. Colorado Republican ..." is known by its second party.
    return (first, second) if first else (second, None)


def _named(region: str, cases: dict[str, str]) -> list[tuple[int, str]]:
    """(position, case id) for each cited case whose short name appears in region. A name
    that is some case's first party is not also matched as another case's second party
    ("Roe" is Roe v. Wade, not Whalen v. Roe)."""
    firsts = {cid: case_names(t)[0] for cid, t in cases.items()}
    first_words = {n for n in firsts.values() if n}
    found = []
    for cid, title in cases.items():
        first, second = case_names(title)
        for name, is_first in ((first, True), (second, False)):
            if not name or (not is_first and name in first_words):
                continue
            m = re.search(rf"\b{re.escape(name)}\b", region)
            if m:
                found.append((m.start(), cid))
                break
    return sorted(found)


def _volume(cid: str) -> int:
    m = re.match(r"scotus/(\d+)-us-", cid)
    return int(m.group(1)) if m else 0


def _pick_same_name(targets: list[str], cited: dict[str, str], sentence: str) -> list[str]:
    """When two cited cases share the name the sentence uses ("Colorado I" and "Colorado
    II"), keep the one the sentence numbers, or else the earliest."""
    by_name: dict[str, list[str]] = {}
    for cid in targets:
        by_name.setdefault(case_names(cited[cid])[0] or cid, []).append(cid)
    out = []
    for name, group in by_name.items():
        if len(group) == 1:
            out += group
            continue
        group.sort(key=_volume)
        m = re.search(rf"\b{re.escape(name)}\s+(I{{1,3}})\b", sentence)
        out.append(group[min(len(m.group(1)), len(group)) - 1] if m else group[0])
    return out


def ruling_overrulings(text: str, cited: dict[str, str]) -> list[Event]:
    """Earlier rulings that a controlling opinion expressly overrules. `cited` maps each
    case the opinion cites to its title; only those can be named as overruled."""
    from itn.analyze.data import express_overruling_spans

    text = _HYPHEN_BREAK.sub("", text or "")
    events, seen = [], set()
    for pos, sentence in express_overruling_spans(text):
        if _SEPARATE_WRITING.search(sentence) or _CLOSING_QUOTE.search(sentence):
            continue
        targets: list[str] = []
        after = _VERB_AFTER.search(sentence)
        before = _VERB_BEFORE.search(sentence)
        if after:   # "we overrule Walton in relevant part"
            targets = [cid for _, cid in _named(sentence[after.end(): after.end() + 120], cited)]
        if not targets and before:   # "Roe and Casey must be overruled"
            clause = re.split(r"[;:]|,\s+and\s+|,\s+but\s+", sentence[:before.start()])[-1]
            targets = [cid for _, cid in _named(clause, cited)] or [cid for _, cid in _named(sentence[:before.start()], cited)]
        if not targets:   # "It is, accordingly, overruled." names it in the sentence before
            prior = text[max(0, pos - 600): pos]
            prior = re.split(r"(?:(?<=[a-z]{4})|(?<=\)))\.\s+(?=[A-Z])", prior)[-1] if prior else ""
            named = [cid for _, cid in _named(prior, cited)]
            plural = re.search(r"\b(?:are|them|those|these|both)\b", sentence, re.IGNORECASE)
            targets = named if plural else named[:1]
        targets = _pick_same_name(targets, cited, sentence)
        for cid in targets:
            if cid in seen:
                continue
            seen.add(cid)
            events.append(Event("overruled", ("id", cid), bool(_PARTIAL_OVERRULE.search(sentence)), sentence[:400]))
    return events


# --- Later rulings: laws and presidential documents held invalid ----------------------------

# The Court's own holding that something is invalid, in the present or as its conclusion.
_INVALID = re.compile(
    r"\b(?:is|are|was|were)\s+(?:therefore\s+|thus\s+|facially\s+|accordingly\s+)?(?:unconstitutional|invalid|void|unlawful)\b"
    r"|\b(?:violates?|violated|contravenes?|exceeds?|exceeded)\s+(?:the\s+)?(?:First|Second|Fourth|Fifth|Sixth|Eighth|Tenth|"
    r"Eleventh|Fourteenth|Fifteenth)\s+Amendment\b"
    r"|\b(?:violates?|violated)\s+(?:the\s+)?(?:Constitution|separation\s+of\s+powers|Appointments\s+Clause|"
    r"Spending\s+Clause|Commerce\s+Clause|Suspension\s+Clause|Establishment\s+Clause|Free\s+Exercise\s+Clause)\b"
    r"|\b(?:does|do)\s+not\s+authorize\b|\bexceeds?\s+(?:the\s+)?(?:President's|Congress's|Congress’s|President’s|its)\s+"
    r"(?:statutory\s+)?(?:authority|power)\b|\bstruck\s+down\b|\bdeclare\b[^.]{0,80}\bunconstitutional\b",
    re.IGNORECASE)
_HOLDING = re.compile(r"\b(?:we\s+(?:therefore\s+|thus\s+|now\s+)?(?:hold|conclude|declare|agree|determine)|"
                      r"for\s+(?:these|the\s+foregoing)\s+reasons|accordingly|in\s+sum|we\s+affirm|it\s+follows)\b",
                      re.IGNORECASE)
# Not the Court's holding: someone else's view, a question, a hypothetical, or a negation.
_NOT_HOLDING = re.compile(
    r"\b(?:not|no|never|neither|nor|whether|if|unless|would|could|might|may|argu\w*|conten\w*|claim\w*|urg\w*|"
    r"assert\w*|suggest\w*|maintain\w*|alleg\w*|believ\w*|think\w*|insist\w*|view|they|he|she|petitioners?|respondents?|plaintiffs?|appellants?|appellees?|"
    r"government\s+(?:argues|contends)|dissent\w*|Court\s+of\s+Appeals|District\s+Court|lower\s+courts?|"
    r"Circuit|panel|below|need\s+not|do\s+not\s+decide|express\s+no\s+view)\b"
    # Lower case "court" is a lower court; the Supreme Court calls itself "the Court".
    r"|(?-i:\b(?:[Tt]he|[Tt]hat|[Tt]his)\s+court\b)", re.IGNORECASE)


def law_aliases(text: str, titles: dict[str, str]) -> dict[str, str]:
    """Names an opinion uses for each law it names by short title: the title itself and
    any abbreviation it defines ("Bipartisan Campaign Reform Act of 2002 (BCRA)")."""
    out = {}
    for lid, title in titles.items():
        if len(title) < 12 or title not in text:
            continue
        out[title] = lid
        for m in re.finditer(re.escape(title) + r"\s*(?:,\s*[^()]{0,60})?\((?:the\s+)?[“\"]?([A-Z][A-Za-z\-]{1,12})[”\"]?\)", text):
            if m.group(1) not in ("Act", "Supp", "Stat"):
                out[m.group(1)] = lid
    return out


_ABOUT_LAW = re.compile(r"§|\bsections?\s+\d|\bthe\s+(?:Act|statute|provision|law)\b|\bprovisions?\b", re.IGNORECASE)
_PRESIDENT_LACKS = re.compile(r"\b(?:does|do)\s+not\s+authorize\s+the\s+President\b|\bPresident(?:'s|’s)?\b[^.]{0,60}"
                              r"\b(?:exceed\w*|lack\w*)\b[^.]{0,30}\b(?:authority|power)\b", re.IGNORECASE)
MIN_SUBJECT_MENTIONS = 3
# A holding that a statute "does not authorize the President" reaches the executive orders the
# opinion names that were signed within this many days before the ruling, not the history it
# recounts.
RECENT_ORDER_DAYS = 730


def ruling_invalidations(text: str, law_titles: dict[str, str]) -> list[Event]:
    """Laws and presidential documents a controlling opinion holds invalid, in whole or in
    part. `law_titles` maps the in-scope laws enacted before the ruling to their short titles.

    A holding that names a law (or the abbreviation the opinion defines for it) counts for
    that law. A holding about "§ 319(b)" or "the Act" counts for the opinion's subject law:
    the in-scope law it names most, at least three times. A holding that a statute "does not
    authorize the President" to do something counts for the presidential documents the
    opinion names by number."""
    text = _clean(_HYPHEN_BREAK.sub("", text or ""))
    aliases = law_aliases(text, law_titles)
    mentions: dict[str, int] = {}
    for name, lid in aliases.items():
        mentions[lid] = mentions.get(lid, 0) + len(re.findall(rf"(?<![A-Za-z]){re.escape(name)}(?![A-Za-z])", text))
    subject = max(mentions, key=mentions.get) if mentions else None
    if subject and mentions[subject] < MIN_SUBJECT_MENTIONS:
        subject = None
    named_orders = list(dict.fromkeys(t for t, _ in _refs(text) if t[0] == "eo"))
    events, seen = [], set()
    for _, sent in _sentences(text):
        m = _INVALID.search(sent)
        if not m or len(sent) > 700 or "?" in sent:
            continue
        # The clause holding it invalid must be the Court's own, not a party's or a lower court's.
        clause = re.split(r"[;:]|,\s+(?:but|and)\s+", sent[:m.start()])[-1]
        if _NOT_HOLDING.search(clause) or re.match(r"[^.]{0,80}\b(?:would|could|might)\b", sent[m.end():]):
            continue
        if not _HOLDING.search(sent):
            continue
        targets = [("id", lid) for name, lid in aliases.items()
                   if re.search(rf"(?<![A-Za-z]){re.escape(name)}(?![A-Za-z])", sent)]
        if not targets and subject and _ABOUT_LAW.search(sent):
            targets = [("id", subject)]
        targets += [t for t, _ in _refs(sent) if t[0] in ("eo", "proc")]
        if _PRESIDENT_LACKS.search(sent):
            # Kept to recent orders when resolved (see RECENT_ORDER_DAYS).
            targets += [("recent",) + t for t in named_orders]
        for t in targets:
            if t in seen:
                continue
            seen.add(t)
            whole = bool(re.search(r"\b(?:the\s+Act|the\s+order|the\s+proclamation)\s+(?:is|are)\s+(?:therefore\s+)?"
                                   r"(?:unconstitutional|invalid)\b|\bin\s+its\s+entirety\b", sent, re.IGNORECASE))
            events.append(Event("struck_down", t, not whole, sent.strip()[:400]))
    return events


# --- Later laws: outright repeals ---------------------------------------------------------

_REPEAL = re.compile(
    r"(?P<lead>[^.;]{0,160}?)\b(?:Public\s+Law|Pub\.\s*L\.)\s*(?P<congress>\d{2,3})\s*[–-]\s*(?P<number>\d{1,3})\b"
    r"(?P<mid>(?:[;,][^()]{0,80}\))?[^.;()]{0,80}?)\b(?:is|are)\s+(?:hereby\s+)?repealed\b", re.IGNORECASE)
_LAW_PART = re.compile(r"\b(?:sections?|secs?\.|subsections?|titles?|subtitles?|paragraphs?|divisions?|parts?|"
                       r"amendments?\s+made\s+by|as\s+added\s+by|added\s+by|amended\s+by)\b", re.IGNORECASE)


def law_repeals(text: str) -> list[Event]:
    """Earlier laws a law repeals outright ("The Example Act of 2004 (Public Law 108-1) is
    repealed"). Repeals of a section or title of a law are routine amendments, not flagged."""
    events, seen = [], set()
    text = _clean(text)
    for m in _REPEAL.finditer(text):
        # What comes before "Public Law" in the same clause names what is repealed: "Sections
        # 1672 and 1673 of the ... Act (Public Law 114-92) are repealed" is a section repeal.
        # A clause that starts mid-citation ("(Public Law 112-141) is repealed" after a section
        # reference cut off by a line break) is not read as a whole-law repeal either.
        before = re.split(r"[.;]\s", text[max(0, m.start("congress") - 300): m.start("congress")])[-1]
        if _LAW_PART.search(before) or _LAW_PART.search(m.group("mid")) or not re.search(r"\b(?:Act|Resolution)\b", before):
            continue
        target = ("pl", int(m.group("congress")), int(m.group("number")))
        if target not in seen:
            seen.add(target)
            events.append(Event("repealed", target, False, m.group(0).strip()[:400]))
    return events


# --- Which presidential order an opinion is about -------------------------------------------

_ORDER_ALIAS = re.compile(
    r"\b(?:Executive|Exec\.)\s+Order\s+(?:No\.?\s*)?(?P<eo>\d{5})\b|\b(?:Proclamation|Proc\.)\s+(?:No\.?\s*)?(?P<proc>\d{4,5})\b")
_DEFINED = re.compile(r"\s*(?:,\s*)?(?:[^()]{0,250}?)\((?:the\s+|hereinafter\s+)?[“\"]([A-Z][A-Za-z0-9 .\-]{1,24})[”\"]\)")
MIN_ORDER_MENTIONS = 3


def subject_orders(text: str, min_mentions: int = MIN_ORDER_MENTIONS) -> list[tuple]:
    """The presidential orders an opinion is about: those it names (by number or by a short
    name it defines, such as "EO2" or "the Order") at least `min_mentions` times, most first."""
    text = _clean(text)
    counts: dict[tuple, int] = {}
    aliases: dict[str, tuple] = {}
    for m in _ORDER_ALIAS.finditer(text):
        t = ("eo", int(m.group("eo"))) if m.group("eo") else ("proc", int(m.group("proc")))
        counts[t] = counts.get(t, 0) + 1
        d = _DEFINED.match(text, m.end())
        if d and d.group(1).lower() not in ("act", "order", "the order", "executive order", "proclamation"):
            aliases[d.group(1)] = t
        elif d:
            aliases.setdefault(d.group(1), t)
    # A defined short name names one order; "the Order" counts only when one order is defined as it.
    for name, t in aliases.items():
        n = len(re.findall(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", text))
        counts[t] = counts.get(t, 0) + max(0, n - 1)
    return [t for t, n in sorted(counts.items(), key=lambda kv: -kv[1]) if n >= min_mentions]


# A later Supreme Court ruling that affirms a judgment blocking the order it is about.
_LOWER_BLOCKED = re.compile(r"\b(?:preliminarily\s+enjoined|permanently\s+enjoined|enjoined|vacated|set\s+aside|"
                            r"declared\s+(?:it\s+)?unlawful)\b[^.]{0,60}\b(?:Order|Proclamation|enforcement|it)\b",
                            re.IGNORECASE)
_AFFIRMED = re.compile(r"\bjudgments?\s+of\s+the\s+[^.]{0,120}?\b(?:is|are)\s+affirmed\b|\bwe\s+affirm\b", re.IGNORECASE)
_REVERSED = re.compile(r"\bjudgments?\s+of\s+the\s+[^.]{0,120}?\b(?:is|are)\s+(?:reversed|vacated)\b|\bwe\s+(?:reverse|vacate)\b",
                       re.IGNORECASE)


def ruling_affirms_block(text: str) -> list[Event]:
    """Presidential orders a ruling leaves blocked on the merits: the opinion is about the
    order, says the lower court enjoined or vacated it, and affirms that judgment."""
    text = _clean(_HYPHEN_BREAK.sub("", text or ""))
    head = text[:20000]
    if not _LOWER_BLOCKED.search(head) or not _AFFIRMED.search(text) or _REVERSED.search(text):
        return []
    orders = subject_orders(text)
    if not orders:
        return []
    quote = _AFFIRMED.search(text)
    return [Event("struck_down", orders[0], False, text[max(0, quote.start() - 200): quote.end()].strip()[:400])]


# --- Lower-court opinions: is the order blocked? ---------------------------------------------

COURT_RULES_VERSION = "2"   # 2: section repeals of a law are no longer read as whole repeals
_RELIEF = (r"(?:classwide\s+|class-wide\s+|nationwide\s+|universal\s+|renewed\s+|emergency\s+|second\s+|additional\s+)*"
           r"(?:temporary\s+restraining\s+orders?|TROs?|preliminary\s+injunct\w*|permanent\s+injunct\w*|injunctive\s+relief|"
           r"(?:a\s+)?stay\s+(?:under|pursuant\s+to)\s+[^.]{0,30}705|postponement|(?:§\s*)?705\s+(?:stay|relief)|"
           r"summary\s+judgment)")
_BLOCKED = re.compile(
    rf"\b(?:motions?|applications?|requests?)\s+for\s+(?:a\s+|an\s+)?{_RELIEF}[^.]{{0,200}}?\b(?:is|are|will\s+be|shall\s+be|be)\s+"
    r"(?:hereby\s+)?(?:GRANTED|granted)\b(?!\s+in\s+part)"
    rf"|\b(?:will|shall|hereby|therefore)\s+(?:GRANT|grant)s?\b[^.]{{0,160}}?\b(?:motions?|applications?)\s+for\s+(?:a\s+|an\s+)?{_RELIEF}"
    r"|\b(?:are|is)\s+(?:hereby\s+)?(?:PRELIMINARILY\s+|preliminarily\s+|PERMANENTLY\s+|permanently\s+)?(?:ENJOINED|enjoined)\s+from\b"
    r"|\b(?:This\s+Court|the\s+Court)\s+(?:does\s+so\s+again\s+today\s+by\s+)?enjoin(?:s|ing)\b"
    r"|\b(?:VACATES?|vacates?|SETS?\s+ASIDE|sets?\s+aside|vacated|set\s+aside)\b[^.]{0,60}\b(?:Executive\s+Order|the\s+Order|Proclamation|EO\s*\d?)\b"
    r"|\b(?:preliminary\s+)?injunction\b[^.]{0,120}\b(?:is|are)\s+(?:hereby\s+)?AFFIRMED\b"
    r"|\b(?:motion|application)\s+for\s+(?:a\s+)?stay\s+pending\s+appeal\s+is\s+(?:DENIED|denied)\b")
_UNBLOCKED = re.compile(
    r"\b(?:motions?|applications?)\s+for\s+(?:a\s+|an\s+)?(?:administrative\s+)?stay\s+(?:pending\s+appeal|of\s+the\s+[^.]{0,40}injunction|"
    r"pending\s+(?:review|certiorari))[^.]{0,120}?\b(?:is|are)\s+(?:hereby\s+)?(?:GRANTED|granted)\b(?!\s+in\s+part)"
    r"|\binjunction\b[^.]{0,120}\b(?:is|are)\s+(?:hereby\s+)?(?:VACATED|vacated|REVERSED|reversed|DISSOLVED|dissolved|STAYED|stayed)\b"
    r"|\b(?:REVERSED|VACATED)\b(?:\s+AND\s+REMANDED)?\s*\.?\s*$|\bwe\s+(?:reverse|vacate)\b[^.]{0,80}\binjunction\b")
_DENIED = re.compile(
    rf"\b(?:motions?|applications?|requests?)\s+for\s+(?:a\s+|an\s+)?{_RELIEF}[^.]{{0,200}}?\b(?:is|are|will\s+be|shall\s+be|be)\s+"
    r"(?:hereby\s+)?(?:DENIED|denied)\b"
    rf"|\b(?:will|shall|hereby|therefore)\s+(?:DENY|deny)\b[^.]{{0,160}}?\b(?:motions?|applications?)\s+for\s+(?:a\s+|an\s+)?{_RELIEF}")
CONCLUSION_CHARS = 4000
_CONCLUSION = re.compile(r"\n\s*(?:[IVX]+\.\s*|\d+\.\s*)?(?:CONCLUSION|Conclusion)\s*\n")


def court_outcome(text: str) -> tuple[str | None, str]:
    """What an opinion's conclusion decided: ("blocked", quote) when it enjoins, vacates or
    keeps in place an injunction against what it is about, ("unblocked", quote) when it stays
    or undoes one, ("denied", quote) when it refuses one, or (None, "") when the conclusion
    says none of these, or both."""
    text = text or ""
    heads = list(_CONCLUSION.finditer(text))
    start = heads[-1].start() if heads and len(text) - heads[-1].start() < 20000 else max(0, len(text) - CONCLUSION_CHARS)
    tail = _HYPHEN_BREAK.sub("", _WS.sub(" ", text[start:]))
    found = {name: m for name, rx in (("blocked", _BLOCKED), ("unblocked", _UNBLOCKED), ("denied", _DENIED))
             if (m := rx.search(tail))}
    if "blocked" in found and "unblocked" in found:
        return None, ""
    for name in ("unblocked", "blocked", "denied"):
        if name in found:
            m = found[name]
            return name, tail[max(0, m.start() - 150): m.end() + 100].strip()[:400]
    return None, ""


# Docket entry text, as clerks write it: "ORDER granting 12 Motion for Preliminary Injunction",
# "ORDER of USCA as to 45 Notice of Appeal: the motion for stay pending appeal is GRANTED".
DOCKET_RULES_VERSION = "3"
_ENTRY_RELIEF = (r"(?:preliminary\s+injunction|temporary\s+restraining\s+order|\bTRO\b|injunctive\s+relief|"
                 r"permanent\s+injunction|stay\s+(?:under|pursuant\s+to)[^.;]{0,30}705|705\s+stay|vacatur|summary\s+judgment)")
_ENTRY_UNBLOCKED = re.compile(
    r"\b(?:granting|grants|GRANTED|granted)\b[^.;]{0,120}\b(?:stay\s+pending\s+(?:appeal|review|certiorari)|"
    r"administrative\s+stay|stay\s+of\s+(?:the\s+)?(?:preliminary\s+)?injunction)"
    r"|\bstay\s+pending\s+(?:appeal|review)\b[^.;]{0,60}\b(?:is\s+)?GRANTED\b"
    r"|\binjunction\b[^.;]{0,80}\b(?:is\s+)?(?:VACATED|vacated|REVERSED|reversed|DISSOLVED|dissolved|STAYED|stayed)\b"
    r"|\bMANDATE\b[^.;]{0,120}\b(?:REVERSED|VACATED|reversed|vacated)\b", re.IGNORECASE)
_ENTRY_BLOCKED = re.compile(
    rf"\b(?:ORDER|MEMORANDUM\s+(?:OPINION\s+)?AND\s+ORDER|OPINION\s+AND\s+ORDER)\b[^.;]{{0,60}}\bgranting\b[^.;]{{0,120}}{_ENTRY_RELIEF}"
    r"|^\s*(?:PRELIMINARY\s+INJUNCTION|TEMPORARY\s+RESTRAINING\s+ORDER|PERMANENT\s+INJUNCTION)\b"
    r"|\bdenying\b[^.;]{0,80}\bstay\s+pending\s+appeal\b", re.IGNORECASE)
_ENTRY_PARTIAL = re.compile(r"\bin\s+part\b", re.IGNORECASE)
# Orders on housekeeping motions that merely mention the relief ("granting motion to extend the
# briefing schedule on the motion for a TRO").
_ENTRY_PROCEDURAL = re.compile(
    r"\b(?:extend|extension|schedul|briefing|leave\s+to|expedite|page\s+limit|excess\s+pages|hearing|pro\s+hac|seal|amend|"
    r"deadline|consolidat|interven|amicus|enlarge|time\s+to|continu|withdraw|substitut|status\s+report|"
    r"supplement|reply|respon[sd]|proposed)", re.IGNORECASE)
_ENTRY_RELIEF_RE = re.compile(_ENTRY_RELIEF + r"|stay\s+pending|administrative\s+stay|injunction", re.IGNORECASE)


def docket_outcome(description: str) -> str | None:
    """"blocked", "unblocked" or None for one docket entry's text. An order granting relief
    only "in part" is read as blocking; staying or undoing an injunction, even in part, is not
    read as unblocking, since what remains blocked is unknown."""
    d = description or ""
    # Look only at the words before the relief is named, where a housekeeping motion shows.
    relief = _ENTRY_RELIEF_RE.search(d)
    if relief and _ENTRY_PROCEDURAL.search(d[:relief.start()]):
        return None
    if _ENTRY_UNBLOCKED.search(d):
        return None if _ENTRY_PARTIAL.search(d) else "unblocked"
    if _ENTRY_BLOCKED.search(d):
        return "blocked"
    return None


def docket_events(rows) -> list[dict]:
    """Stored rows for docket entries that blocked or unblocked the order their case is about.
    rows: (case_key, court, url, date_filed, description, outcome, subjects[, case title])."""
    out = []
    for row in rows:
        case_key, court, url, date, description, outcome, subjects = row[:7]
        case = row[7] if len(row) > 7 else None
        if outcome not in ("blocked", "unblocked") or not subjects:
            continue
        out.append({"artifact_id": subjects[0], "action": outcome, "partial": False, "by_id": None,
                    "by_title": f"{case}, docket entry" if case else f"Docket entry, {case_key.removeprefix('USCOURTS-')} ({court})",
                    "by_date": date,
                    "by_url": url, "quote": (description or "")[:400], "rule": "docket"})
    return out


# --- Resolving events to items and storing them ------------------------------------------

# Whether the paused-by-a-court flag is published (Patrick reviewed the first list, 2027-01-02).
PAUSED_LIVE = True
CONTROLLING = ("majority", "plurality", "unanimous", "opinion", "per_curiam", "lead")
ENDING = ("revoked", "superseded", "overruled", "struck_down", "repealed")
LABELS = {"revoked": "Revoked", "superseded": "Superseded", "overruled": "Overruled",
          "struck_down": "Struck down", "repealed": "Repealed", "blocked": "Paused by a court"}
PARTIAL_LABELS = {"revoked": "Partly revoked", "superseded": "Partly superseded", "overruled": "Partly overruled",
                  "struck_down": "Partly struck down", "repealed": "Partly repealed"}


def _norm(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


class Index:
    """Looks up the items that events name."""

    def __init__(self, rows):
        # rows: (id, type, subtype, title, effective_date, metadata)
        self.items = {r[0]: r for r in rows}
        self.proc = {}
        self.memos: dict[str, list[str]] = {}
        for aid, typ, subtype, title, date, meta in rows:
            meta = meta or {}
            if meta.get("proclamation_number"):
                self.proc[int(meta["proclamation_number"])] = aid
            if typ == "executive_document" and subtype == "memorandum" and date:
                self.memos.setdefault(date.isoformat(), []).append(aid)

    def date(self, aid):
        row = self.items.get(aid)
        return row[4] if row else None

    def title(self, aid):
        row = self.items.get(aid)
        return row[3] if row else None

    def resolve(self, target, source_date=None) -> str | None:
        kind = target[0]
        if kind == "recent":
            aid = self.resolve(target[1:])
            d = self.date(aid)
            ok = aid and d and source_date and 0 <= (source_date - d).days <= RECENT_ORDER_DAYS
            return aid if ok else None
        if kind == "eo":
            aid = f"eo/{int(target[1])}"
        elif kind == "proc":
            aid = self.proc.get(int(target[1]))
        elif kind == "pl":
            aid = f"pl/{int(target[1])}-{int(target[2])}"
        elif kind == "memo":
            cands = self.memos.get(target[1], [])
            if len(cands) > 1 and target[2]:
                want = _norm(target[2])
                cands = [c for c in cands if want and (want in _norm(self.title(c)) or _norm(self.title(c)) in want)]
            aid = cands[0] if len(cands) == 1 else None
        else:
            aid = target[1]
        return aid if aid in self.items else None


def note_events(aid: str, notes: str | None) -> list[tuple[str, str, bool]]:
    """(earlier item, later item, partial, action) pairs that a document's disposition notes state."""
    out = []
    for action, partial, side, n in parse_notes(notes):
        other = f"eo/{n}"
        out.append((aid, other, action, partial) if side == "target" else (other, aid, action, partial))
    return out


def resolve_events(index: Index, scans: dict[str, tuple[str, list[dict]]], notes: dict[str, str]) -> list[dict]:
    """Stored rows for every event whose earlier and later items are both known and in order.
    `scans` maps a source id (artifact or component) to (artifact id, events); `notes` maps
    executive documents to their disposition notes."""
    found: dict[tuple, dict] = {}

    def add(target, source, action, partial, quote, rule):
        if not target or not source or target == source:
            return
        td, sd = index.date(target), index.date(source)
        if td and sd and td > sd:
            return
        key = (target, source, "reinstated" if action == "reinstated" else "ends")
        row = {"artifact_id": target, "action": action, "partial": partial, "by_id": source,
               "by_title": index.title(source), "by_date": sd, "by_url": None, "quote": quote or "", "rule": rule}
        have = found.get(key)
        # A text that names the part revoked is more precise than a note that says "Revoked by".
        if have is None or (rule != "notes" and have["rule"] == "notes"):
            found[key] = row

    for source_id, (aid, events) in scans.items():
        sd = index.date(aid)
        for e in events:
            target = index.resolve(tuple(e["target"]), sd)
            add(target, aid, e["action"], e["partial"], e["quote"], e.get("rule", "text"))
    for aid, n in notes.items():
        for target, source, action, partial in note_events(aid, n):
            if target in index.items and source in index.items:
                add(target, source, action, partial, "", "notes")
    return list(found.values())


def court_events(rows) -> list[dict]:
    """Stored rows for court opinions that blocked or unblocked the order they are about.
    rows: (granule_id, court, title, date_issued, url, subjects, outcome, quote)."""
    out = []
    for granule, court, title, date, url, subjects, outcome, quote in rows:
        if outcome not in ("blocked", "unblocked") or not subjects:
            continue
        out.append({"artifact_id": subjects[0], "action": outcome, "partial": False, "by_id": None,
                    "by_title": f"{title} ({court})" if court else title, "by_date": date, "by_url": url,
                    "quote": quote or "", "rule": "court"})
    return out


def summarize(events: list[dict], paused_live: bool | None = None) -> dict | None:
    """The one flag a list shows for an item, from its events: no longer in effect, partly
    so, or paused by a court. None when the item is in effect as far as later items show."""
    paused_live = PAUSED_LIVE if paused_live is None else paused_live
    key = lambda e: (str(e.get("by_date") or ""), e["action"] == "reinstated")
    evs = sorted(events, key=key)
    last_reinstated = max((str(e.get("by_date") or "") for e in evs if e["action"] == "reinstated"), default="")
    # A reinstatement undoes the revocations dated before it.
    live = [e for e in evs if e["action"] in ENDING and str(e.get("by_date") or "") >= last_reinstated]

    def flag(e, status, label):
        return {"status": status, "label": label, "action": e["action"], "by": e.get("by_id"),
                "by_title": e.get("by_title"), "date": str(e["by_date"]) if e.get("by_date") else None,
                "url": e.get("by_url")}

    whole = [e for e in live if not e["partial"]]
    if whole:
        e = whole[0]   # the first later item that ended it
        return flag(e, "ended", LABELS[e["action"]])
    if paused_live:
        blocked = [e for e in evs if e["action"] == "blocked"]
        if blocked:
            last = blocked[-1]
            undone = [e for e in evs if e["action"] == "unblocked" and str(e["by_date"] or "") >= str(last["by_date"] or "")]
            if not undone:
                return flag(last, "paused", LABELS["blocked"])
    if live:
        e = live[0]
        return flag(e, "partly_ended", PARTIAL_LABELS[e["action"]])
    return None


def public_events(events: list[dict], paused_live: bool | None = None) -> list[dict]:
    """What an item's page lists: each later item's act on it, oldest first."""
    paused_live = PAUSED_LIVE if paused_live is None else paused_live
    out = []
    for e in sorted(events, key=lambda e: str(e.get("by_date") or "")):
        if e["action"] in ("blocked", "unblocked") and not paused_live:
            continue
        out.append({"action": e["action"], "partial": e["partial"], "by": e.get("by_id"),
                    "by_title": e.get("by_title"), "date": str(e["by_date"]) if e.get("by_date") else None,
                    "url": e.get("by_url"), "quote": (e.get("quote") or "")[:400], "rule": e["rule"]})
    return out


def scan_text(kind: str, text: str, cited: dict[str, str] | None = None,
              law_titles: dict[str, str] | None = None) -> list[dict]:
    """Every event one text states, by the kind of item it belongs to."""
    if kind == "executive_document":
        events = exec_text_events(text)
    elif kind == "public_law":
        events = law_repeals(text)
    else:
        events = ([dataclass_with(e, "overruling") for e in ruling_overrulings(text, cited or {})]
                  + [dataclass_with(e, "holding") for e in ruling_invalidations(text, law_titles or {})]
                  + [dataclass_with(e, "affirmed") for e in ruling_affirms_block(text)])
        return events
    return [dataclass_with(e, "repeal" if kind == "public_law" else "text") for e in events]


def dataclass_with(e: Event, rule: str) -> dict:
    return {**e.as_dict(), "rule": rule}


def _version(*parts) -> str:
    import hashlib
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:32]


SCAN_WORKERS = 16


def run(conn, r2, max_minutes: float = 40, **_) -> int:
    """Rescan new or changed later texts, then rebuild every item's standing events."""
    import time
    from concurrent.futures import ThreadPoolExecutor
    from psycopg.types.json import Jsonb

    deadline = time.monotonic() + max_minutes * 60
    rows = conn.execute("SELECT id, type, subtype, title, effective_date, metadata FROM artifact").fetchall()
    index = Index(rows)
    laws = {aid: title for aid, typ, _, title, _, _ in rows if typ == "public_law"}
    sources = []   # (source id, artifact id, kind, text key, version)
    for aid, typ, key, sha in conn.execute(
            "SELECT id, type, text_key, text_sha256 FROM artifact WHERE in_scope AND text_key IS NOT NULL"
            " AND type IN ('executive_document', 'public_law')").fetchall():
        sources.append((aid, aid, typ, key, _version(RULES_VERSION, sha or key)))
    cited: dict[str, dict[str, str]] = {}
    for comp, to, title in conn.execute(
            "SELECT c.from_component, c.to_artifact, a.title FROM citation c JOIN component f ON f.id = c.from_component"
            " JOIN artifact a ON a.id = c.to_artifact WHERE f.kind = ANY(%s) AND c.to_artifact LIKE 'scotus/%%'",
            (list(CONTROLLING),)).fetchall():
        cited.setdefault(comp, {})[to] = title
    for comp, aid, key, updated in conn.execute(
            "SELECT c.id, c.artifact_id, c.text_key, a.updated_at FROM component c JOIN artifact a ON a.id = c.artifact_id"
            " WHERE a.type = 'scotus_case' AND a.in_scope AND c.kind = ANY(%s) AND c.text_key IS NOT NULL",
            (list(CONTROLLING),)).fetchall():
        sources.append((comp, aid, "scotus_case", key, _version(RULES_VERSION, key, updated, sorted(cited.get(comp, {})))))
    stored = {sid: (ver, ev) for sid, ver, ev in conn.execute(
        "SELECT source_id, text_sha256, events FROM standing_scan WHERE rules_version = %s", (RULES_VERSION,)).fetchall()}
    conn.commit()
    todo = [s for s in sources if stored.get(s[0], (None,))[0] != s[4]]
    print(f"Later texts to read: {len(todo)} of {len(sources)}", flush=True)

    def scan(src):
        sid, aid, kind, key, ver = src
        text = (r2.get_text(key) or "").replace("\x00", "")
        date = index.date(aid)
        before = {lid: t for lid, t in laws.items() if date and index.date(lid) and index.date(lid) < date}
        return sid, ver, scan_text(kind, text, cited.get(sid), before)

    done = 0
    with ThreadPoolExecutor(SCAN_WORKERS) as pool:
        for start in range(0, len(todo), 200):
            if time.monotonic() > deadline:
                print(f"Time budget reached; {len(todo) - done} texts left for the next run", flush=True)
                break
            for sid, ver, events in pool.map(scan, todo[start:start + 200]):
                conn.execute(
                    "INSERT INTO standing_scan (source_id, text_sha256, rules_version, events) VALUES (%s, %s, %s, %s)"
                    " ON CONFLICT (source_id) DO UPDATE SET text_sha256 = EXCLUDED.text_sha256,"
                    " rules_version = EXCLUDED.rules_version, events = EXCLUDED.events, scanned_at = now()",
                    (sid, ver, RULES_VERSION, Jsonb(events)))
                stored[sid] = (ver, events)
                done += 1
            conn.commit()
    owner = {s[0]: s[1] for s in sources}
    scans = {sid: (owner[sid], ev) for sid, (_, ev) in stored.items() if sid in owner}
    notes = {aid: (meta or {}).get("disposition_notes") for aid, typ, _, _, _, meta in rows
             if typ == "executive_document" and (meta or {}).get("disposition_notes")}
    events = resolve_events(index, scans, notes)
    events += court_events(conn.execute(
        "SELECT granule_id, court, title, date_issued, url, subjects, outcome, quote FROM court_opinion"
        " WHERE outcome IS NOT NULL").fetchall())
    # A case's subject is the order its opinions are about.
    events += docket_events(conn.execute(
        "SELECT o.case_key, d.court, d.url, o.date_filed, o.description, o.outcome,"
        " (SELECT p.subjects FROM court_opinion p WHERE p.package_id = o.case_key AND jsonb_array_length(p.subjects) > 0"
        "  ORDER BY p.date_issued DESC LIMIT 1)"
        ", (SELECT p.title FROM court_opinion p WHERE p.package_id = o.case_key AND p.title IS NOT NULL"
        "  ORDER BY p.date_issued DESC LIMIT 1)"
        " FROM court_order o JOIN court_docket d ON d.case_key = o.case_key WHERE o.outcome IS NOT NULL").fetchall())
    with conn.transaction():
        conn.execute("DELETE FROM standing_event")
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO standing_event (artifact_id, action, partial, by_id, by_title, by_date, by_url, quote, rule)"
                " VALUES (%(artifact_id)s, %(action)s, %(partial)s, %(by_id)s, %(by_title)s, %(by_date)s, %(by_url)s,"
                " %(quote)s, %(rule)s)", events)
    conn.commit()
    report(conn)
    return len(events)


def report(conn) -> None:
    """Counts by flag and the items flagged, for the run log."""
    by_item: dict[str, list[dict]] = {}
    cols = ["artifact_id", "action", "partial", "by_id", "by_title", "by_date", "by_url", "quote", "rule"]
    for row in conn.execute(f"SELECT {', '.join(cols)} FROM standing_event").fetchall():
        e = dict(zip(cols, row))
        by_item.setdefault(e["artifact_id"], []).append(e)
    in_scope = {aid for (aid,) in conn.execute("SELECT id FROM artifact WHERE in_scope").fetchall()}
    conn.commit()
    counts: dict[str, int] = {}
    lines = []
    for aid, evs in sorted(by_item.items()):
        for live in (False, True):
            f = summarize(evs, paused_live=live)
            if live and f and f["status"] == "paused":
                lines.append(f"  PAUSED {aid} by {f['by_title']} {f['date']} {f['url']}")
        f = summarize(evs, paused_live=True)
        if f:
            k = f"{f['label']}{'' if aid in in_scope else ' (cited items)'}"
            counts[k] = counts.get(k, 0) + 1
    print("Standing flags (paused counted even while off):", flush=True)
    for k, n in sorted(counts.items()):
        print(f"  {k}: {n}", flush=True)
    print(f"Paused by a court ({'live' if PAUSED_LIVE else 'not published yet'}):", flush=True)
    for line in lines:
        print(line, flush=True)
