"""Collect completed web-search output and streaming evidence, not credentials or reasoning."""
from .public_evidence import canonical_profile_url, collect_citations, attach_public_evidence, is_candidate

class SearchCapture:
    def __init__(self, query, search_query):
        self.query = query
        self.search_query = search_query
        self.items = {}
        self.parts = {}
        self.response = {}

    def observe(self, event):
        kind = event.get('type', '')
        index = event.get('output_index', 0)
        if kind == 'response.output_item.done':
            item = event.get('item', {})
            if isinstance(item, dict):
                self.items[index] = item
        elif kind in ('response.output_text.delta', 'response.output_text.done',
                      'response.output_text.annotation.added'):
            key = (index, event.get('content_index', 0))
            part = self.parts.setdefault(key, {'text': '', 'annotations': {}})
            if kind == 'response.output_text.delta':
                part['text'] += event.get('delta', '')
            elif kind == 'response.output_text.done':
                part['text'] = event.get('text', part['text'])
            else:
                annotation = event.get('annotation', {})
                if isinstance(annotation, dict):
                    part['annotations'][event.get('annotation_index', len(part['annotations']))] = annotation
        elif kind == 'response.completed':
            self.response = event.get('response', {})

    def finish(self, exclude_urls=()):
        # Some streams have sparse final output. Retain completed items and
        # attach annotations to the exact message/content index they came from.
        items = dict(self.items)
        for i, item in enumerate(self.response.get('output') or []):
            if not isinstance(item, dict):
                continue
            previous = items.get(i, {})
            combined = {**previous, **item}
            if not item.get('content') and previous.get('content'):
                combined['content'] = previous['content']
            if item.get('type') == 'web_search_call':
                old_action = previous.get('action') or {}
                action = item.get('action') or {}
                combined['action'] = {**old_action, **action}
                if not action.get('sources') and old_action.get('sources'):
                    combined['action']['sources'] = old_action['sources']
            items[i] = combined
        for (i, j), part in sorted(self.parts.items()):
            item = items.setdefault(i, {'type':'message', 'content':[]})
            content = item.setdefault('content', [])
            if not isinstance(content, list):
                continue
            while len(content) <= j:
                content.append({})
            entry = content[j]
            if not isinstance(entry, dict):
                continue
            entry['text'] = entry.get('text') or part['text']
            annotations = list(entry.get('annotations') or [])
            for annotation in part['annotations'].values():
                if annotation not in annotations:
                    annotations.append(annotation)
            entry['annotations'] = annotations
        output = list(items.values())
        found = {}
        calls, texts, sources, profile_sources, citations = [], [], set(), set(), set()
        for item in output:
            if item.get('type') == 'web_search_call':
                action = item.get('action') or {}
                queries = action.get('queries') or ([action['query']] if action.get('query') else [])
                calls.append({'status':item.get('status'), 'action':action.get('type'),
                              'queries':queries, 'url':action.get('url')})
                for source in action.get('sources') or []:
                    url = source.get('url', '') if isinstance(source, dict) else ''
                    if isinstance(url, str) and url.startswith(('https://','http://')):
                        sources.add(url)
                        if key := canonical_profile_url(url):
                            profile_sources.add(key)
            # No reasoning, request headers, tokens or full response metadata.
            for entry in item.get('content') or []:
                if not isinstance(entry, dict) or not isinstance(entry.get('text'), str):
                    continue
                annotations = entry.get('annotations') or []
                collect_citations(annotations, found)
                for annotation in annotations:
                    if isinstance(annotation, dict) and annotation.get('type') == 'url_citation':
                        url = annotation.get('url', '')
                        if isinstance(url, str):
                            citations.add(url)
                texts.append(entry['text'])
        rejected = {}
        attach_public_evidence(output, found, rejected)
        excluded = {canonical_profile_url(url) for url in exclude_urls}
        accepted = [item for url, item in found.items() if url not in excluded]
        trace = {
            'input_query': self.query,
            'requested_search_query': self.search_query,
            'web_access': 'cache_only',
            'search_calls': calls[:40],
            'search_call_count': len(calls),
            'source_count': len(sources),
            'individual_profile_source_count': len(profile_sources),
            'source_urls': sorted(sources)[:200],
            'citation_count': len(citations),
            'individual_profile_citations': len(found),
            'profile_citation_urls': sorted(found)[:200],
            'excluded_existing_profiles': len(found)-len(accepted),
            'usable_summaries': sum(bool(x.get('name') and x.get('evidence')) for x in accepted),
            'role_matches_before_local_alias_check': sum(is_candidate(x) for x in accepted),
            'parser_rejections': rejected,
            'model_output': '\n\n'.join(texts)[:24000],
            'model_output_truncated': sum(map(len, texts)) + max(0, len(texts)-1)*2 > 24000,
        }
        return accepted, trace
