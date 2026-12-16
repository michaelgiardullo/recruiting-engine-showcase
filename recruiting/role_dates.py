"""Month-level context for human review. No effect on candidate scores."""
from datetime import datetime, timedelta, timezone
import re
import unicodedata

MONTHS = 'jan feb mar apr may jun jul aug sep oct nov dec'.split()
MONTH = r'(?:[a-z]{3,9}\.?\s+\d{4}|\d{4}\s*[-/.年]\s*\d{1,2}月?)'
RANGE = re.compile(rf'({MONTH})\s*(?:[-–—~〜]|to)\s*({MONTH}|present|current|now|現在|在職中)(?![\da-z])', re.I)


def _month(value):
    parts = re.findall(r'[a-z]+|\d+', value.lower())
    if len(parts) != 2:
        return None
    if parts[0].isdigit():
        year, month = map(int, parts)
    else:
        if parts[0][:3] not in MONTHS:
            return None
        year, month = int(parts[1]), MONTHS.index(parts[0][:3])+1
    if 1 <= month <= 12:
        return year*12+month


def _span(position, now):
    text = unicodedata.normalize('NFKC', position.get('dates') or '').strip()
    match = RANGE.match(text)
    if not match or RANGE.search(text,match.end()):
        return None
    start, end = match.groups()
    start = _month(start)
    end = _month(end) if re.search(r'\d',end) else now
    if start and end and start <= end <= now:
        return start, end


def role_dates(analysis):
    today = datetime.now(timezone(timedelta(hours=9)))
    now = today.year*12+today.month
    spans = {key:_span(analysis.get(key,{}),now) for key in ('current','previous')}
    result = {}
    for key, span in spans.items():
        if span:
            years, months = divmod(span[1]-span[0]+1, 12)
            result[key] = ' '.join(filter(None,[f'{years} yr' if years else '',f'{months} mo' if months else '']))
    current, previous = spans.values()
    if current and previous and current[0] > previous[1]+1:
        result['interval'] = f'{current[0]-previous[1]-1} mo between listed roles. Verify the timeline.'
    return result
