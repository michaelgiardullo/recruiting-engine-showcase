"""Measure public search evidence. All dates and roles are as indexed."""
import html
import re
import unicodedata

from recruiting.public_evidence import canonical_profile_url


_YEAR = r"(?:19|20)[0-9]{2}"
_DATE = rf"(?:[a-zÀ-ÿ]{{3,12}}\.?\s+(?:\d{{1,2}}\s+)?)?{_YEAR}(?:年(?:\d{{1,2}}月)?|[-/]\d{{1,2}})?"
_OPEN = r"(?:present\b|current\b|現在|aujourd[’']hui\b)"
_RANGE = re.compile(rf"(?<!\d){_DATE}\s*[-–—~〜～]\s*(?P<open>{_OPEN})|"
                    rf"(?<!\d){_DATE}\s*[-–—~〜～]\s*{_DATE}(?!\d)", re.I)
_JOB = re.compile(r"^[ \t]*(?:[*-] )?### ([^\n]+)\n+#### ([^\n]+)\n+(?=([^\n]+))", re.M)
_SECTIONS = {"about", "概要", "à propos", "experience", "職務経験", "expérience"}
_FLAGS = ("role_title", "role_text", "location_match", "date_range", "dated_job",
          "job_role", "current_role", "about")


def _clean(value):
    text = html.unescape(re.sub(r"<[^>]+>", "", value or ""))
    return re.sub(r"^.*?\bsource query:[^;\n]*;?[ \t]*", "", text, flags=re.I | re.M).strip()


def _norm(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _matcher(terms):
    patterns = []
    for term in ([terms] if isinstance(terms, str) else terms):
        term = _norm(term)
        if term:
            left = r"(?<![a-z0-9])" if term[0].isascii() and term[0].isalnum() else ""
            right = r"(?![a-z0-9])" if term[-1].isascii() and term[-1].isalnum() else ""
            patterns.append(re.compile(left + re.escape(term) + right))
    def matches(text):
        text = _norm(text)
        return any(p.search(text) for p in patterns)
    return matches


def _header(title, text):
    title = re.sub(r"\s*[-|–—·]\s*LinkedIn\s*$", "", title, flags=re.I)
    parts = re.split(r"\s+[-|–—·]\s+", title, maxsplit=1)
    name, headline = parts if len(parts) == 2 else ("", "")
    location = ""
    heading = re.search(r"^# ([^\n]+)", text, re.M)
    if heading:
        name = heading[1].strip()
        lines = [v.strip() for v in text[heading.end():].splitlines() if v.strip()]
        if lines and lines[0].startswith("## ") and lines[0][3:].casefold() not in _SECTIONS:
            headline = lines.pop(0)[3:].strip()
        if lines and lines[0] == "###":
            lines.pop(0)
        if lines and not lines[0].startswith("#") and not re.search(
                r"followers|connections|フォロワー|つながり|abonnés", lines[0], re.I):
            location = lines[0]
    labeled = re.search(r"^(?:Location|所在地|Lieu)[:：][ \t]*([^\n]+)", text, re.I | re.M)
    if not location and labeled:
        location = labeled[1].strip()
    return name, headline, location


def _details(text, matches):
    about = False
    best, chosen = 0, ("", "", "")
    sections = re.split(r"^## ([^\n]+)$", text, flags=re.M)
    for label, body in zip(sections[1::2], sections[2::2]):
        label = label.strip().casefold()
        if label in {"about", "概要", "à propos"}:
            about |= bool(body.strip())
        if label not in {"experience", "職務経験", "expérience"}:
            continue
        for title, employer, dates in _JOB.findall(body):
            date = _RANGE.match(dates.strip())
            if date and title.strip() and employer.strip():
                priority = 1 + 2 * matches(title) + bool(date["open"])
                if priority > best:
                    best = priority
                    chosen = title.strip(), employer.strip(), date[0]
    return about, best, chosen


def analyze(rows, roles, locations):
    """Merge language variants by slug, preserving ranks and first observed URL."""
    role, place = _matcher(roles), _matcher(locations)
    profiles = {}
    priorities = {}
    for rank, row in enumerate(rows, 1):
        url = (row.get("url") or "").strip()
        key = canonical_profile_url(url)
        if not key:
            continue
        text = _clean(row.get("snippet"))
        name, headline, location = _header(_clean(row.get("title")), text)
        # A source can provide a dedicated location field. Never use query text.
        location = location or _clean(row.get("location"))
        if role(name) and not role(headline) and not re.search(r"^# ", text, re.M):
            # Inverted titles like "Designer - Example Name" need confirmation.
            # A reversed name is only accepted when the role is independently cited.
            if role(text) and headline and not re.search(r"[|…]|\.\.\.", headline):
                name, headline = headline, name
            else:
                name, headline = "", name
        about, priority, chosen = _details(text, role)
        item = profiles.setdefault(key, dict(url=url, ranks=[], name="", headline="", location=""))
        item["ranks"].append(rank)
        if not item["name"]:
            item["name"] = name
        if not item["headline"] or (role(headline) and not role(item["headline"])):
            item["headline"] = headline
        if not item["location"] or (place(location) and not place(item["location"])):
            item["location"] = location
        if priority > priorities.get(key, -1):
            priorities[key] = priority
            item["job_title"], item["employer"], item["dates"] = chosen
        flags = (role(headline), role(headline) or role(text), place(location),
                 bool(_RANGE.search(text)), priority > 0, priority >= 3, priority == 4, about)
        for label, value in zip(_FLAGS, flags):
            item[label] = item.get(label, False) or value
    return list(profiles.values())
