from __future__ import annotations
import os
DEFAULT_ANTHROPIC_BASE_URL = 'https://api.anthropic.com'
OVERRIDE_ENV_VAR = 'MC_ANTHROPIC_BASE_URL'

def anthropic_base_url() -> str:
    override = (os.environ.get(OVERRIDE_ENV_VAR) or '').strip()
    return override or DEFAULT_ANTHROPIC_BASE_URL

def describe_routing() -> str:
    url = anthropic_base_url()
    if url == DEFAULT_ANTHROPIC_BASE_URL:
        return f'Anthropic routing: {url}'
    return f'Anthropic routing: {url}  <-- NON-DEFAULT, set via {OVERRIDE_ENV_VAR}. Prompts and responses are going to this host, not to Anthropic.'
