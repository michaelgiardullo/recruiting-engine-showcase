"""Associate cached search summaries with individually cited profile URLs.

Search summaries are unverified secondary evidence, never original profile text.
"""
import re
import unicodedata
from urllib.parse import urlsplit


def canonical_profile_url(value):
    try:
        p = urlsplit(value)
        host = p.hostname or ''
        parts = p.path.strip('/').split('/')
        # Localized public profiles share one slug. Never treat a subpage
        # (e.g. /details/ or /posts/) as an individual profile.
        if (len(parts) == 3 and
                re.fullmatch(r'[a-z]{2}(?:-[a-z]{2})?', parts[2], flags=re.I | re.ASCII)):
            parts.pop()
        if (p.scheme == 'https' and not p.username and not p.password
                and (host == 'linkedin.com' or host.endswith('.linkedin.com'))
                and len(parts) == 2 and parts[0] == 'in' and parts[1]
                and parts[1] not in {'.', '..'}):
            return 'https://www.linkedin.com/in/' + parts[1] + '/'
    except (ValueError, TypeError):
        pass
    return ''


def collect_citations(value, found):
    if isinstance(value, list):
        for item in value:
            collect_citations(item, found)
    elif isinstance(value, dict):
        if value.get('type') == 'url_citation':
            url = canonical_profile_url(value.get('url', ''))
            if url:
                entry = found.setdefault(url, {'url': url, 'title': url})
                title = value.get('title')
                if isinstance(title, str) and title.strip() and entry['title'] == url:
                    entry['title'] = title.strip()
        for item in value.values():
            if isinstance(item, (dict, list)):
                collect_citations(item, found)


def attach_public_evidence(output, found, rejected=None):
    """Parse a cited profile block; tolerate Markdown and whitespace, not invented URLs."""
    rejected = rejected if rejected is not None else {}

    def reject(reason):
        rejected[reason] = rejected.get(reason, 0) + 1

    # Keep original offsets for citation checks; clean markers only after slicing.
    marker = r'^[ \t]*(?:[-*] |\d+[.)] )?(?:\*\*|__)?'
    headers = re.compile(marker + r'PROFILE(?:\*\*|__)?:[ \t]*(?:\*\*|__)?[ \t]*(.*)$', re.I | re.M)
    endings = re.compile(marker + r'END PROFILE(?:\*\*|__)?[ \t]*$', re.I | re.M)

    def field(text, label):
        return re.search(marker + re.escape(label) + r'(?:\*\*|__)?:[ \t]*(?:\*\*|__)?[ \t]*([^\r\n]+)', text, re.I | re.M)

    def clean(value):
        return value.strip().strip('*_').strip()

    for message in output:
        if not isinstance(message, dict):
            continue
        for item in message.get('content') or []:
            if not isinstance(item, dict) or not isinstance(item.get('text'), str):
                continue
            annotations = item.get('annotations') or []
            citations = {}
            collect_citations(annotations, citations)
            text = item['text']
            starts = list(headers.finditer(text))
            if citations and not starts:
                reject('cited_message_without_profile_blocks')
            for i, header in enumerate(starts):
                limit = starts[i+1].start() if i+1 < len(starts) else len(text)
                closing = endings.search(text, header.end(), limit)
                end = closing.end() if closing else limit
                body = text[header.end():closing.start() if closing else limit]
                url_match = re.search(r'https://[^\s<>\]\)"\x27*]+', header.group(1))
                url = canonical_profile_url(url_match.group(0)) if url_match else ''
                if not url or url not in citations or url not in found:
                    reject('missing_matching_profile_citation')
                    continue
                indexed = [x for x in annotations
                           if isinstance(x, dict) and x.get('type') == 'url_citation'
                           and canonical_profile_url(x.get('url', '')) == url
                           and isinstance(x.get('start_index'), int)]
                if indexed and not any(header.start() <= x['start_index'] <= end for x in indexed):
                    reject('citation_outside_profile_block')
                    continue
                name = field(body, 'NAME')
                evidence = re.search(marker + r'EVIDENCE(?:\*\*|__)?:[ \t]*(?:\*\*|__)?[ \t]*(.*)', body, re.I | re.M | re.S)
                if not name or not evidence:
                    reject('missing_name_or_evidence')
                    continue
                name_text = clean(name.group(1))
                evidence_text = evidence.group(1).strip()
                role_match = field(evidence_text, 'ROLE EVIDENCE')
                domain_match = field(evidence_text, 'DOMAIN EVIDENCE')
                evidence_text = re.sub(marker + r'(?:ROLE EVIDENCE|DOMAIN EVIDENCE)(?:\*\*|__)?:[^\n]*(?:\n|$)', '', evidence_text, flags=re.M | re.I).strip()
                if not name_text or not evidence_text or evidence_text.upper() == 'UNKNOWN':
                    reject('empty_name_or_evidence')
                    continue
                found[url].update(name=name_text, evidence=evidence_text, source_kind='cached_search_summary')
                headline = field(evidence_text, 'HEADLINE')
                if headline and clean(headline.group(1)).upper() not in ('UNKNOWN', 'NOT STATED'):
                    found[url]['headline'] = clean(headline.group(1))

                def supported_quote(match):
                    if not match:
                        return ''
                    quote = clean(match.group(1)).strip('"“”「」')
                    if quote.upper() in ('UNKNOWN', 'NOT STATED', 'NONE'):
                        return ''
                    return quote if normalize_evidence(quote) in normalize_evidence(evidence_text) else ''

                role_quote = supported_quote(role_match)
                domain_quote = supported_quote(domain_match)
                if role_quote:
                    found[url]['role_evidence'] = role_quote
                else:
                    reject('missing_or_unmatched_role_excerpt')
                if domain_quote:
                    found[url]['domain_evidence'] = domain_quote


def normalize_evidence(text):
    return ' '.join(unicodedata.normalize('NFKC', text).casefold().split())


def is_candidate(lead):
    """A cited occupational lead; industry and specialist skills belong to JD assessment."""
    source = normalize_evidence(lead.get('evidence') or '')
    role = normalize_evidence(lead.get('role_evidence') or '')
    return bool(lead.get('name') and source and role and role in source)


def merge_search_batch(previous, found, target=100):
    """Deduplicate leads, retain nonmatches, and cap evidence-bearing candidates."""
    merged = {item['url']: item for item in previous}
    count = sum(is_candidate(item) for item in merged.values())
    for item in found:
        url = item['url']
        old = merged.get(url)
        if old and is_candidate(old):
            continue
        if is_candidate(item):
            if count >= target:
                continue
            merged[url] = item
            count += 1
        elif not old or (not old.get('evidence') and item.get('evidence')):
            merged[url] = item
        elif item.get('reviewed_for_relevance'):
            old['reviewed_for_relevance'] = True
    return list(merged.values())
