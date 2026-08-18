from __future__ import annotations
from typing import Iterable
DENIAL_PHRASES_FORBIDDEN: tuple[str, ...] = ("i don't see a chart", "i don't see any chart", 'no chart in', 'no chart was rendered', "don't have a chart", 'first message in our chat', 'first message in this conversation', 'no previous', 'no prior', 'previous breakdown', "haven't sent", "haven't shared", "haven't shown", 'no conversation history', 'this is the start of our')

def render_forbidden_phrases_for_prompt() -> str:
    return '\n'.join((f'    - "{p}"' for p in DENIAL_PHRASES_FORBIDDEN))

def response_contains_forbidden_phrase(text: str) -> str | None:
    if not isinstance(text, str) or not text:
        return None
    lower = text.lower()
    for phrase in DENIAL_PHRASES_FORBIDDEN:
        if phrase in lower:
            return phrase
    return None
NO_DATA_DENIAL_PHRASES: tuple[str, ...] = ("i don't have data on", "i don't have any data on", "i don't have information on", "i don't have any information on", 'no data on', 'no information on', 'no data available', 'data is not available', "data isn't available", "couldn't find data", "couldn't find any data", "couldn't find information", "wasn't resolvable", "isn't resolvable", 'not resolvable', 'unable to locate', "couldn't locate", 'no counties matched', 'no counties match', 'no counties in', "didn't match", 'did not match', 'no matches', "didn't find any counties", 'did not find any counties', 'zero counties pass', '0 counties pass', "don't have complete data", "don't pass the full filter", 'missing one or more required', "don't have all three", 'lack complete data', 'lacking complete data', 'no county data', 'no county information')

def find_no_data_denial(prose: str) -> str | None:
    if not isinstance(prose, str) or not prose:
        return None
    lower = prose.lower()
    for phrase in NO_DATA_DENIAL_PHRASES:
        if phrase in lower:
            return phrase
    return None

def prior_turns_context(conversation_history: Iterable | None) -> str:
    if not conversation_history:
        return ''
    turns = list(conversation_history)
    if len(turns) < 2:
        return ''
    return f"PRIOR-TURN AWARENESS (Phase 13.5.2 — non-negotiable):\nThis conversation has {len(turns)} prior turn(s) above. The user's\ncurrent question may reference something from those turns.\n\nYou MUST NOT claim:\n  - 'this is the start of our chat'\n  - 'this is the first message in our conversation'\n  - 'no previous response from me'\n  - 'no prior conversation history'\n  - any other denial that the prior turns existed\n\nIf you cannot identify what the user is referring to in the\nprior turns, ASK them — never deny the prior turns existed.\nAcceptable: 'Could you clarify which response you mean?'\nNot acceptable: 'I don't see any prior response.'\n"
