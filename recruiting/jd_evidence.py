"""Resolve model citations to contiguous, untouched slices of the supplied JD."""
import re
import unicodedata
from functools import cached_property


# Number the text once. Split long pasted paragraphs as well as PDF lines.
_BREAK = re.compile(r'[\r\n]+|(?<=[。！？])|(?<=[.!?])[ \t]+')
_REFERENCE = re.compile(r'L([1-9][0-9]*)(?:\s*[-–]\s*L?([1-9][0-9]*))?', re.I)
_CJK = re.compile(r'[\u3000-\u30ff\u3400-\u9fff\uf900-\ufaff]')


def _layout_key(text):
    """Map normalized characters back to offsets, including Japanese PDF wraps."""
    chars, offsets = [], []
    space = None
    for i, raw in enumerate(text):
        if raw in '\u00ad\u200b\ufeff':
            continue
        if raw.isspace():
            if chars:
                space = i
            continue
        value = unicodedata.normalize('NFKC', raw).casefold()
        if space is not None:
            if not (_CJK.match(chars[-1]) or _CJK.match(value)):
                chars.append(' ')
                offsets.append(space)
            space = None
        chars.extend(value)
        offsets.extend([i] * len(value))
    return ''.join(chars), offsets


class JDSource:
    def __init__(self, text):
        self.text = text
        self.spans = {}
        start = 0
        for boundary in _BREAK.finditer(text):
            self._add(start, boundary.start())
            start = boundary.end()
        self._add(start, len(text))

    def _add(self, start, end):
        if self.text[start:end].strip():
            self.spans[f'L{len(self.spans)+1}'] = (start, end)

    def numbered(self):
        return '\n'.join(f'{key}: {self.text[a:b].strip()}' for key, (a,b) in self.spans.items())

    @cached_property
    def _index(self):
        return _layout_key(self.text)

    def resolve(self, citation):
        """Return only a real source span. Never approximate, translate or guess."""
        citation = citation.strip()
        ref = _REFERENCE.fullmatch(citation)
        if ref:
            first = self.spans.get('L' + ref[1])
            last = self.spans.get('L' + (ref[2] or ref[1]))
            if not first or not last or last[0] < first[0]:
                return ''
            return self.text[first[0]:last[1]].strip()

        # Some responses still supply a literal quote. Tolerate layout differences
        # but preserve word boundaries, amounts, punctuation and negation.
        needle, _ = _layout_key(citation)
        if not any(ch.isalnum() for ch in needle):
            return ''
        haystack, offsets = self._index
        left = r'(?<![a-z0-9])' if needle[0].isascii() and needle[0].isalnum() else ''
        right = r'(?![a-z0-9])' if needle[-1].isascii() and needle[-1].isalnum() else ''
        hit = re.search(left + re.escape(needle) + right, haystack)
        if not hit:
            return ''
        return self.text[offsets[hit.start()]:offsets[hit.end()-1]+1]
