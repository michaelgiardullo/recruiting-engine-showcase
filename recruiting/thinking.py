"""Supported effort controls for a search using both structured output and web search."""
import re
from typing import Literal, get_args

Effort = Literal['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max']
ORDER = get_args(Effort)


def supported_efforts(model):
    """Prefer plan-provided capabilities. Older catalog entries may only have a slug."""
    slug = re.sub(r'-\d{4}-\d\d-\d\d$', '', model['slug'])
    advertised = model.get('supported_reasoning_levels')
    if advertised is None:
        advertised = model.get('supported_reasoning_efforts')
    # Responses model guides, for catalog rows without capabilities.
    standard = {'low', 'medium', 'high'}
    documented = None
    if slug in {'gpt-6.3-astra', 'gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6.1-sol', 'gpt-6-astra'}:
        documented = standard | {'xhigh', 'max'}
    elif slug in {'gpt-6.1-terra', 'gpt-6-luna'}:
        documented = standard | {'none', 'xhigh', 'max'}
    elif slug in {'gpt-5.2', 'gpt-5.4', 'gpt-5.5'}:
        documented = standard | {'none', 'xhigh'}
    elif slug == 'gpt-5.1':
        documented = standard | {'none'}
    elif slug in {'gpt-5', 'gpt-5-mini', 'gpt-5-nano'}:
        # GPT-5 web search requires more than minimal effort.
        documented = standard
    if isinstance(advertised, list):
        values = [x.get('effort') if isinstance(x, dict) else x for x in advertised]
        return [e for e in ORDER if e in values and (documented is None or e in documented)]
    return [e for e in ORDER if documented and e in documented]
