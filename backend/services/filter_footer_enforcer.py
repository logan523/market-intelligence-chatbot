from __future__ import annotations
import re
from typing import Any
from services.dsl_summary import summarize_dsl_filters
_FOOTER_REGEX = re.compile('(?im)^\\s*(?:\\*{1,2}|_{1,2})?Filters\\s+applied(?:\\*{1,2}|_{1,2})?\\s*[:\\-—]\\s*\\S')

def ensure_filters_footer(response: str, dsl: dict | None) -> str:
    if not response:
        return response
    if dsl is None:
        return response
    filters_text = summarize_dsl_filters(dsl)
    if not filters_text:
        return response
    if _FOOTER_REGEX.search(response):
        return response
    return f'{response.rstrip()}\n\nFilters applied: {filters_text}'

def is_footer_present(response: str) -> bool:
    if not response:
        return False
    return bool(_FOOTER_REGEX.search(response))
