from __future__ import annotations
from typing import Any
ZIP_TERMS_FIELDS = {'zip', 'zip.keyword'}

def dsl_is_zip_level(dsl: dict | None) -> bool:
    if not isinstance(dsl, dict):
        return False
    aggs = dsl.get('aggs') or dsl.get('aggregations')
    if not isinstance(aggs, dict):
        return False
    for node in aggs.values():
        if isinstance(node, dict):
            terms = node.get('terms')
            if isinstance(terms, dict) and terms.get('field') in ZIP_TERMS_FIELDS:
                return True
    return False

def is_zip_render(dsl: dict | None, results: Any=None) -> bool:
    if dsl_is_zip_level(dsl):
        return True
    return isinstance(results, dict) and bool(results.get('_zip_fallback'))

def detect_table_kind(result: Any, dsl: dict | None=None) -> str:
    if not isinstance(result, dict):
        return 'none'
    if result.get('_cross_index'):
        return 'cross_index'
    hits_block = result.get('hits')
    if isinstance(hits_block, dict) and bool(hits_block.get('hits')):
        return 'property'
    if isinstance(result.get('aggregations'), dict):
        return 'zip_aggregate' if is_zip_render(dsl, result) else 'aggregate'
    return 'none'
