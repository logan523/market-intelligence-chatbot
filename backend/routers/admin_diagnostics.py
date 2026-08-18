from __future__ import annotations
import hashlib
import logging
import os
from fastapi import APIRouter, Header
from models.chat import ChatRequest
from models.session import WPUser
from routers.admin import _verify_admin
from services.pipeline import pipeline_service
logger = logging.getLogger(__name__)
router = APIRouter(prefix='/admin', tags=['admin-diagnostics'])

@router.post('/chat-debug-snapshot')
async def chat_debug_snapshot(request: ChatRequest, x_admin_key: str=Header(...)):
    _verify_admin(x_admin_key)
    admin_user = WPUser(id=0, name='admin-diagnostic')
    logger.info('phase21B.1A.2: admin-diagnostic snapshot requested for session=%s message_len=%d', request.session_id, len(request.message))
    result = await pipeline_service.process_message_debug(message=request.message, session_id=request.session_id, client_ip=None, user=admin_user, include_raw_es=True)
    return result

@router.get('/fips-lookup-state')
async def fips_lookup_state(x_admin_key: str=Header(...)):
    _verify_admin(x_admin_key)
    from services.fips_lookup import _BY_FIPS, _csv_path
    sample_keys = list(_BY_FIPS.keys())[:5]
    sample_key_types = [type(k).__name__ for k in sample_keys]
    ga_count = sum((1 for k in _BY_FIPS if str(k).startswith('13')))
    known_lookups = {'13001 (Appling GA)': _BY_FIPS.get('13001'), '13123 (Gilmer GA)': _BY_FIPS.get('13123'), '05045 (Faulkner AR)': _BY_FIPS.get('05045'), '47001 (Anderson TN)': _BY_FIPS.get('47001')}
    csv_path = _csv_path() if callable(_csv_path) else None
    csv_info: dict = {'path': str(csv_path) if csv_path else None}
    try:
        if csv_path and os.path.exists(csv_path):
            csv_info['exists'] = True
            csv_info['size_bytes'] = os.path.getsize(csv_path)
            with open(csv_path, 'rb') as fh:
                content = fh.read()
            csv_info['sha256'] = hashlib.sha256(content).hexdigest()
            csv_info['first_30_bytes_repr'] = repr(content[:30])
            csv_info['newline_count'] = content.count(b'\n')
        else:
            csv_info['exists'] = False
    except Exception as e:
        csv_info['error'] = f'{type(e).__name__}: {e}'
    import sys
    try:
        import elasticsearch
        es_version = getattr(elasticsearch, '__version__', 'unknown')
    except Exception as e:
        es_version = f'<import failed: {type(e).__name__}>'
    return {'dict_size': len(_BY_FIPS), 'ga_count': ga_count, 'known_lookups': {k: list(v) if v else None for k, v in known_lookups.items()}, 'sample_keys': sample_keys, 'sample_key_types': sample_key_types, 'csv_file': csv_info, 'environment': {'python_version': sys.version.split()[0], 'elasticsearch_lib_version': str(es_version)}}
