from __future__ import annotations
import re
CONTRASTIVE_CONNECTIVE_RE = re.compile('^(however|but|that said|although|still|on the other hand|yet|nevertheless|nonetheless)\\b[,:]?\\s*', re.IGNORECASE)
ANAPHORA_RE = re.compile('^\\s*(it|this|these|that|its|they|those)\\b', re.IGNORECASE)

def strip_leading_connective(sent: str) -> str:
    if not sent:
        return sent
    lead_len = len(sent) - len(sent.lstrip())
    lead_ws, body = (sent[:lead_len], sent[lead_len:])
    m = CONTRASTIVE_CONNECTIVE_RE.match(body)
    if not m:
        return sent
    rest = body[m.end():]
    if not rest or not re.search('[a-zA-Z]', rest):
        return sent
    return lead_ws + rest[0].upper() + rest[1:]

def is_orphaned_opener(sent: str) -> bool:
    if not sent:
        return False
    stripped = strip_leading_connective(sent)
    return bool(ANAPHORA_RE.match(stripped.lstrip()))
