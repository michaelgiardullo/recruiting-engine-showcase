"""Local, transparent lexical indicators; never a candidate exclusion rule."""
import re
import unicodedata


def normalize(value):
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def contains_phrase(text, phrase):
    phrase = normalize(phrase)
    if not phrase:
        return False
    # Latin tokens need boundaries (Java != JavaScript, PM != PMO).
    # Japanese text does not usually separate words with whitespace.
    left = r'(?<![a-z0-9])' if re.match(r'[a-z0-9]', phrase) else ''
    right = r'(?![a-z0-9])' if re.search(r'[a-z0-9]$', phrase) else ''
    return re.search(left + re.escape(phrase) + right, text) is not None


def keyword_indicators(source, related_keywords):
    text = normalize(source)
    groups = []
    seen = set()
    for value in related_keywords:
        aliases = [x.strip().strip('"') for x in re.split(r'\s+OR\s+', value, flags=re.I) if x.strip().strip('"')]
        key = tuple(sorted(set(normalize(x) for x in aliases)))
        if not key or key in seen:
            continue
        seen.add(key)
        hits = [x for x in aliases if contains_phrase(text, x)]
        groups.append({'concept': aliases[0], 'aliases': aliases, 'matched': hits})
    matched = [g for g in groups if g['matched']]
    return {
        'score': round(100 * len(matched) / len(groups)) if groups else None,
        'matched_count': len(matched),
        'total_count': len(groups),
        'groups': groups,
    }


def original_text_language_flags(source):
    """Conservative hints about language of original text, never fluency."""
    flags = {}
    for line in source.splitlines():
        line = line.strip()
        if not line or line.startswith(('Listed location:', 'Current position:', 'Previous position:')):
            continue
        # Kana is more specific than Han characters shared with Chinese.
        kana = len(re.findall(r'[\u3040-\u30ff]', line))
        latin_words = re.findall(r'\b[A-Za-z]{2,}\b', line)
        english_cues = re.findall(r'\b(?:the|and|with|of|in|for|from|have|has|was|are|my|our|i|to|a|an)\b', line, re.I)
        if kana >= 5:
            flags.setdefault('japanese', line)
        if len(latin_words) >= 6 and len(english_cues) >= 2:
            flags.setdefault('english', line)
    return flags
