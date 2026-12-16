"""Local LinkedIn boundaries for the Writing Engine's SemanticChunker."""
import json
import re
from dataclasses import dataclass

from .embeddings import chunks
from .keyword_match import keyword_indicators, normalize
from .vendor.semantic import SemanticChunker


@dataclass(frozen=True)
class Passage:
    section: str
    text: str


# Only standalone headings and explicit labels start sections. "About our product"
# and "Experience delivering ..." are body text.
_LABELS = {
    'Headline': ('headline', 'profile headline', 'title', 'job title', 'ヘッドライン', '肩書き', '肩書', '見出し', '役職'),
    'About': ('about', 'about me', 'summary', 'professional summary', '自己紹介', '概要', 'サマリー'),
    'Experience': ('experience', 'work experience', 'professional experience', 'employment history', '職歴', '職務経歴', '経歴'),
    'Education': ('education', '学歴'),
    'Skills': ('skills', 'top skills', 'skills & endorsements', 'スキル', 'トップスキル'),
    'Certifications': ('certifications', 'licenses & certifications', '資格', '免許・資格'),
    'Languages': ('languages', '言語'),
    'Other': ('contact', 'contact info', 'location', 'activity', 'featured', 'recommendations', 'following', 'フォロー中',
              'interests', 'projects', 'publications', 'honors & awards', 'volunteering', 'volunteer experience',
              '連絡先', '所在地', 'アクティビティ', '注目コンテンツ', 'おすすめ', '興味・関心', 'プロジェクト',
              '出版物', '受賞歴', 'ボランティア経験'),
}
_HEADINGS = {word: section for section, words in _LABELS.items() for word in words}
_BADGE = re.compile(r'^(?:[•·・]?\s*(?:1st|2nd|3rd\+?|[123]次)(?: degree connection)?|verified|premium|he/him|she/her|they/them)$')


def _labels(lines, name):
    """Map zero-based line numbers to the section beginning on that line."""
    boundaries = {0: 'Profile'}
    name_key = normalize(name)
    awaiting_headline = False
    history = False
    for i, line in enumerate(lines):
        key = normalize(line)
        if not key:
            continue
        heading = _HEADINGS.get(key.partition(':')[0].strip())
        # A "Title:" field within employment history belongs to that job.
        if heading and not (history and heading in ('Headline', 'About')):
            boundaries[i] = heading
            history |= heading in ('Experience', 'Education')
            awaiting_headline = False
            continue
        if not history and (key in ('[candidate]', name_key) or
                            re.fullmatch(r'\[candidate\]\s*[•·・]\s*(?:1st|2nd|3rd\+?|[123]次)',key)):
            boundaries[i] = 'Profile'
            awaiting_headline = True
            continue
        if awaiting_headline:
            if _BADGE.fullmatch(key):
                continue
            awaiting_headline = False
            if len(key) <= 240 and not key.startswith(('[link removed]', '[email removed]')):
                boundaries[i] = 'Headline'
                boundaries[i+1] = 'Profile'
    # An unlabeled single title directly above About is common in pasted text.
    if 'Headline' not in boundaries.values():
        about = next((i for i,label in boundaries.items() if label == 'About'), None)
        if about is not None:
            prefix = [i for i in range(about) if lines[i].strip()]
            if len(prefix) == 1:
                i = prefix[0]
                key = normalize(lines[i])
                if (key not in ('[candidate]',name_key) and not key.startswith('[')
                        and len(key) <= 240 and boundaries.get(i,'Profile') == 'Profile'):
                    boundaries[i] = 'Headline'
    return {i: label for i,label in boundaries.items() if i < len(lines)}


def has_work_history(text):
    """Conservative import checklist, independent of JD scores and embedding."""
    in_history = False
    for line in text.splitlines():
        key = normalize(line)
        if not key:
            continue
        label, _, rest = key.partition(':')
        heading = _HEADINGS.get(re.sub(r'\s*\([0-9,]+\)$', '', label.strip()))
        if heading:
            in_history = heading == 'Experience'
            key = rest.strip()
        if in_history and any(c.isalpha() for c in key) and key not in {
            'none', 'n/a', 'show all', 'see more', 'すべて表示', '未設定'
        } and 'linkedin.com/' not in key:
            return True
    return False


def sections(text, name):
    """Feed exact ranges to SemanticChunker, which verifies contiguous coverage and copies source lines."""
    lines = text.split('\n')
    labels = _labels(lines, name)
    starts = sorted(labels)
    units = [{'start': start+1, 'end_exclusive': stop+1, 'kind': 'passage'}
             for start,stop in zip(starts, starts[1:]+[len(lines)])]
    # The rules see one whole profile. The model hook takes the deterministic
    # ranges instead of asking a chat model to re-identify explicit headings.
    size = len(text)+1
    chunker = SemanticChunker(lambda _: json.dumps({'units':units}),
                              'Split LinkedIn sections by their source headings.',
                              window_chars=size, max_window_chars=size)
    for block in chunker.chunk_pages([{'page_number':1, 'text':text}]):
        yield Passage(labels[block['start']-1], block['text'])


def profile_passages(text, name):
    for section in sections(text, name):
        body = section.text.strip()
        # Avoid indexing a name placeholder or an empty heading as evidence.
        if not body or normalize(body) in ('[candidate]', '[link removed]', '[email removed]'):
            continue
        if normalize(body).rstrip(':').strip() in _HEADINGS:
            continue
        for part in chunks(body):
            yield Passage(section.section, part)


def role_mentions(passages, role):
    """Literal role aliases for the reviewer. No gate or inference about intent."""
    groups = [role['title'], *role.get('search_terms', [])[:1]]
    matches = {}
    for p in passages:
        indicators = keyword_indicators(p.text, groups)
        hits = [word for group in indicators['groups'] for word in group['matched']]
        if hits:
            matches[p.section] = list(dict.fromkeys(matches.get(p.section, []) + hits))
    return [{'section':section, 'terms':terms} for section,terms in matches.items()]
