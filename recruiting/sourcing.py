"""Per-job source quotas. A canonical LinkedIn URL owns at most one slot."""
from .public_evidence import canonical_profile_url, is_candidate

SOURCES = ('public', 'internal')
DEFAULT_LIMITS = {'public': 50, 'internal': 50}


def source_state(job, records=()):
    """Restore source provenance from existing jobs without deleting old records."""
    stored = job.get('sourcing') or {}
    limits = dict(DEFAULT_LIMITS)
    limits.update(stored.get('limits', {}))
    registry = {}
    for url, entry in stored.get('registry', {}).items():
        key = canonical_profile_url(url)
        owner = entry.get('owner')
        if key and owner in SOURCES:
            members = [s for s in SOURCES if s == owner or s in entry.get('sources', [])]
            if key in registry:
                registry[key]['sources'] = [s for s in SOURCES if s in registry[key]['sources'] or s in members]
            else:
                registry[key] = {'owner': owner, 'sources': members}

    def restore(url, source):
        key = canonical_profile_url(url)
        if not key or source not in SOURCES:
            return
        entry = registry.setdefault(key, {'owner': source, 'sources': [source]})
        entry['sources'] = [s for s in SOURCES if s == source or s in entry['sources']]

    # Existing public discoveries and analyses may predate the source registry.
    for lead in job.get('discovery', []):
        if is_candidate(lead):
            restore(lead.get('url', ''), 'public')
    for record in records:
        url = record.get('candidate', {}).get('profile_url', '')
        kind = record.get('source_kind')
        initial = record.get('initial_source')
        if kind == 'cached_search_summary' or initial == 'cached_search_summary' or record.get('public_score') is not None:
            restore(url, 'public')
        if kind == 'internal_search' or initial == 'internal_search':
            restore(url, 'internal')
        for source in record.get('source_memberships', []):
            restore(url, source)
    # Do not silently discard an older search with more than the new defaults.
    if not stored.get('limits'):
        for source in SOURCES:
            limits[source] = max(limits[source], sum(e['owner'] == source for e in registry.values()))
    return {'limits': limits, 'registry': registry}


def counts(state):
    entries = list(state['registry'].values())
    return {
        'limits': dict(state['limits']),
        'public_count': sum(e['owner'] == 'public' for e in entries),
        'internal_count': sum(e['owner'] == 'internal' for e in entries),
        'unique_count': len(entries),
        'both_count': sum(len(e['sources']) > 1 for e in entries),
    }


def add_source(state, url, source):
    """New unique records consume a slot; overlap only adds provenance."""
    if source not in SOURCES:
        raise ValueError('Unknown source')
    key = canonical_profile_url(url)
    if not key:
        raise ValueError('An individual LinkedIn profile URL is required')
    if key in state['registry']:
        entry = state['registry'][key]
        entry['sources'] = [s for s in SOURCES if s == source or s in entry['sources']]
        return 'duplicate'
    if counts(state)[source + '_count'] >= state['limits'][source]:
        return 'limit'
    state['registry'][key] = {'owner': source, 'sources': [source]}
    return 'new'


def merge_public(previous, found, state):
    """Accumulate public evidence across queries without consuming duplicate slots."""
    merged = {}
    for item in previous:
        key = canonical_profile_url(item.get('url', ''))
        if key:
            old = merged.get(key)
            if old is None or (is_candidate(item) and not is_candidate(old)):
                merged[key] = dict(item, url=key)
    for item in found:
        key = canonical_profile_url(item.get('url', ''))
        if not key:
            continue
        item = dict(item, url=key, reviewed_for_relevance=True, reviewed_for_role=True)
        old = merged.get(key)
        if is_candidate(item):
            if add_source(state, key, 'public') == 'limit':
                continue
            if old is None or not is_candidate(old):
                merged[key] = item
        elif old is None or (not old.get('evidence') and item.get('evidence')):
            merged[key] = item
        elif old:
            if not old.get('title') or old.get('title') == key:
                old['title'] = item.get('title') or key
            old['reviewed_for_relevance'] = True
            old['reviewed_for_role'] = True
    return list(merged.values())


def decorate_record(record, state):
    url = canonical_profile_url(record.get('candidate', {}).get('profile_url', ''))
    entry = state['registry'].get(url, {})
    return dict(record, source_owner=entry.get('owner'),
                source_memberships=entry.get('sources', []))


def preserve_initial(result, existing):
    """Keep initial evidence scores when a richer source replaces the record."""
    if not existing:
        return result
    for key in ('initial_score', 'initial_coverage', 'initial_source', 'public_score', 'public_coverage'):
        if existing.get(key) is not None:
            result[key] = existing[key]
    kind = existing.get('source_kind')
    if kind in ('cached_search_summary', 'internal_search'):
        result.setdefault('initial_source', kind)
        if existing.get('score') is None:
            return result
        result.setdefault('initial_score', existing['score'])
        result.setdefault('initial_coverage', existing.get('coverage'))
        if kind == 'cached_search_summary':
            result.setdefault('public_score', existing['score'])
            result.setdefault('public_coverage', existing.get('coverage'))
    return result
