"""Read a manually saved page as inert text. No browser, scripts or resource loads."""
from html.parser import HTMLParser
import re

from .public_evidence import canonical_profile_url


class ProfileText(HTMLParser):
    skip = {'script','style','template','noscript','svg','iframe','canvas','object',
            'nav','aside','footer','form','textarea','button','select','dialog','title'}
    void = {'br','img','link','meta','input','hr','source','wbr','area','base','col',
            'embed','param','track'}
    blocks = {'div','p','section','article','h1','h2','h3','h4','h5','li','tr','br','hr','pre'}

    def __init__(self):
        super().__init__()
        self.stack = []
        self.parts = []
        self.main = []
        self.urls = set()
        self.previous_span = False

    def add_url(self, raw):
        url = canonical_profile_url(raw or '')
        if url:
            self.urls.add(url)

    def handle_comment(self, data):
        link = re.match(r'\s*saved from url=\(\d+\)(https://\S+)',data,re.I)
        if link:
            self.add_url(link[1])

    def handle_starttag(self, tag, attrs):
        attr = {key:(value or '') for key,value in attrs}
        if tag == 'link' and 'canonical' in attr.get('rel','').lower().split():
            self.add_url(attr.get('href'))
        if tag == 'meta' and attr.get('property') == 'og:url':
            self.add_url(attr.get('content'))
        role = attr.get('role','')
        hidden = (tag in self.skip or 'hidden' in attr or 'inert' in attr
                  or role in {'navigation','dialog','complementary'}
                  or set(attr.get('class','').split()) & {'visually-hidden','sr-only'}
                  or re.search(r'(?:display\s*:\s*none|visibility\s*:\s*hidden)',attr.get('style',''),re.I))
        if tag == 'span' and self.previous_span and not hidden:
            self.handle_data(' ')
        self.previous_span = False
        if tag in self.blocks:
            self.handle_data('\n')
        if tag not in self.void:
            _, blocked, main = self.stack[-1] if self.stack else ('',False,False)
            self.stack.append((tag, bool(hidden or blocked), main or tag=='main' or role=='main'))

    def handle_endtag(self, tag):
        self.previous_span = tag == 'span'
        for i in range(len(self.stack)-1,-1,-1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break
        if tag in self.blocks:
            self.handle_data('\n')

    def handle_data(self, data):
        self.previous_span = False
        _, blocked, main = self.stack[-1] if self.stack else ('',False,False)
        if not blocked:
            self.parts.append(data)
            if main:
                self.main.append(data)


def preview_page_text(data):
    parser = ProfileText()
    parser.feed(data.decode('utf-8-sig'))
    parser.close()
    if len(parser.urls)>1:
        raise ValueError('This page identifies multiple profiles. Check the saved file.')
    lines = [' '.join(line.split()) for line in ''.join(parser.main or parser.parts).splitlines()]
    text = '\n'.join(line for line in lines if line)
    if not text:
        raise ValueError('No readable profile text. Save the expanded page as HTML in UTF-8.')
    return {'text':text,'profile_url':next(iter(parser.urls),'')}
