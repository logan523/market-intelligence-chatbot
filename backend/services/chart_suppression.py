from __future__ import annotations
import re
PREF_KEY = 'charts_suppressed'
_SUPPRESS_RE = re.compile("\\b(stop\\s+(?:showing\\s+|the\\s+|those\\s+|these\\s+|all\\s+)*charts?|no\\s+(?:more\\s+)?charts?\\b|don'?t\\s+(?:show|include|want)\\s+(?:any\\s+|the\\s+)?charts?|hide\\s+(?:the\\s+|all\\s+)?charts?|without\\s+(?:any\\s+|the\\s+)?charts?|turn\\s+(?:off|the\\s+charts?\\s+off)\\s*(?:the\\s+)?charts?|disable\\s+charts?|stop\\s+(?:that|the)\\s+chart)\\b", re.IGNORECASE)
_UNSUPPRESS_RE = re.compile('\\b(show\\s+(?:me\\s+)?(?:the\\s+)?charts?\\s+(?:again|back)|(?:turn|switch)\\s+(?:on|the\\s+charts?\\s+back\\s+on)\\s*(?:the\\s+)?charts?|charts?\\s+back\\s+on|bring\\s+(?:back\\s+)?(?:the\\s+)?charts?\\s*(?:back)?|enable\\s+charts?|re-?enable\\s+charts?|start\\s+showing\\s+charts?\\s+again)\\b', re.IGNORECASE)
_CHART_REQUEST_RE = re.compile('\\b(chart|graph|plot|bar\\s+chart|visuali[sz]e|visuali[sz]ation)\\b', re.IGNORECASE)

def is_suppress_request(message: str) -> bool:
    return bool(message) and bool(_SUPPRESS_RE.search(message))

def is_unsuppress_request(message: str) -> bool:
    return bool(message) and bool(_UNSUPPRESS_RE.search(message))

def message_requests_chart(message: str) -> bool:
    return bool(message) and bool(_CHART_REQUEST_RE.search(message))

def classify_chart_command(message: str) -> str | None:
    if is_unsuppress_request(message):
        return 'unsuppress'
    if is_suppress_request(message):
        return 'suppress'
    return None
SUPPRESS_CONFIRMATION = 'Got it — I\'ll stop showing charts for now. Say "show charts again" whenever you want them back.'
UNSUPPRESS_CONFIRMATION = 'Done — charts are back on.'

async def handle_chart_command(history_service, user_id, message) -> str | None:
    cmd = classify_chart_command(message)
    if cmd is None:
        return None
    suppress = cmd == 'suppress'
    if user_id is not None:
        try:
            prefs = await history_service.get_preferences(user_id) or {}
            if bool(prefs.get(PREF_KEY)) != suppress:
                await history_service.save_preferences(user_id, {**prefs, PREF_KEY: suppress})
        except Exception:
            pass
    return SUPPRESS_CONFIRMATION if suppress else UNSUPPRESS_CONFIRMATION

async def charts_suppressed(history_service, user_id, message) -> bool:
    if user_id is None:
        return False
    if message_requests_chart(message):
        return False
    try:
        prefs = await history_service.get_preferences(user_id) or {}
        return bool(prefs.get(PREF_KEY))
    except Exception:
        return False
