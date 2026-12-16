"""Arrange visible profile sections in the reading order of LinkedIn PDF text."""
import re

from .pdf_profiles import identity_key

# Keep the main column together. PDF text extraction reads the sidebar first.
# Skills without a "top" designation stay labelled Skills.
_SIDEBAR = ('Contact', 'Top Skills', 'Skills', 'Languages', 'Certifications',
            'Honors-Awards', 'Publications', 'Patents')
_MAIN = ('', 'Summary', 'Experience', 'Education')
_ALIASES = {
    'Contact': ('連絡先',),
    'Top Skills': ('トップスキル',),
    'Skills': ('スキル', 'Skills & endorsements'),
    'Languages': ('言語',),
    'Certifications': ('Licenses & certifications', '資格', '免許・資格'),
    'Honors-Awards': ('Honors & awards', '受賞歴'),
    'Publications': ('出版物',),
    'Patents': ('特許',),
    'Summary': ('About', '自己紹介', '概要', 'サマリー'),
    'Experience': ('職歴', '職務経歴'),
    'Education': ('学歴',),
}
_HEADINGS = {identity_key(word): title for title, aliases in _ALIASES.items()
             for word in (title, *aliases)}
# Preserve extra page-only sections, including their original labels.
_OTHER = {identity_key(s) for s in ('Activity', 'Featured', 'Interests', 'Recommendations', 'Following', 'フォロー中',
          'Projects', 'Volunteering', 'Volunteer experience', 'Courses', 'Organizations',
          'アクティビティ', '注目コンテンツ', 'おすすめ', '興味・関心', 'プロジェクト', 'ボランティア経験')}
_EMPLOYMENT = re.compile(
    r'\s[·・]\s*(?:full.time|part.time|contract|freelance|internship|temporary|self.employed|'
    r'正社員|契約社員|派遣社員|パート|インターンシップ|フリーランス)$', re.I)
_DATES = re.compile(r'(?:19|20)\d\d.*(?:[-–—~〜～]|present|現在)', re.I)


def has_profile_evidence(lines, name, headline='', location=''):
    """Inspect the original order before moving sidebar and employment sections."""
    def usable(value):
        return (any(c.isalpha() for c in value) and
                value not in ('show all', 'see more', 'すべて表示', 'n/a', 'none', '未設定'))
    if usable(identity_key(headline)):
        return True
    in_intro = False
    section = ''
    for line in lines:
        key = identity_key(line)
        if key == identity_key(name):
            in_intro = True
            section = ''
            continue
        label = _HEADINGS.get(re.sub(r'\s*[（(][0-9,]+[）)]$', '', key))
        if label or key in _OTHER or key in ('highlights','ハイライト','location','所在地'):
            section = label
            in_intro = False
            continue
        if key in ('headline','title','job title','肩書き','ヘッドライン'):
            section = 'Headline'
            continue
        if re.match(r'^(?:headline|title|job title|about|summary|experience|概要|職歴|肩書き)[:：]\s*\w', key):
            return True
        if not usable(key):
            continue
        if section in ('Summary','Experience','Headline'):
            return True
        if not in_intro or key == identity_key(location):
            continue
        if re.fullmatch(r'(?:he/him|she/her|they/them|verified|premium|1st|2nd|3rd\+?|connect|message|follow|contact info|more|連絡先|メッセージ|つながりを申請)',key):
            continue
        if re.search(r'connections?$|followers?$|人のつながり|人のフォロワー|linkedin\.com|contact info',key):
            continue
        # An unlabelled line under the verified name may be the professional headline.
        return True
    return False


def pdf_order(lines, url, name):
    """Change section order and known labels only. Never invent inaccessible fields."""
    blocks = []
    label, body = '', []
    for line in lines:
        key = identity_key(line)
        # Section titles can include a localized count, for example Skills (25).
        title = _HEADINGS.get(re.sub(r'\s*\([0-9,]+\)$', '', key))
        if key in _OTHER:
            title = line
        if title is not None and key != identity_key(name):
            blocks.append((label, body))
            label, body = title, []
        else:
            body.append(line)
    blocks.append((label, body))

    order = _SIDEBAR + _MAIN
    result = []
    if not any(label == 'Contact' for label, _ in blocks):
        result.extend(['Contact', url.removeprefix('https://').rstrip('/') + ' (LinkedIn)'])
    for label, body in sorted(blocks, key=lambda b: order.index(b[0]) if b[0] in order else len(order)):
        if label:
            result.append(label)
        if label == 'Experience':
            # A single-role web entry often shows title, employer · type, dates.
            # Keep grouped promotions and ambiguous entries in original order.
            for i in range(1, len(body)-1):
                if (_EMPLOYMENT.search(body[i]) and _DATES.search(body[i+1])
                        and not _DATES.search(body[i-1]) and not _EMPLOYMENT.search(body[i-1])):
                    body[i-1], body[i] = body[i], body[i-1]
        result.extend(body)
    return '\n'.join(result)
