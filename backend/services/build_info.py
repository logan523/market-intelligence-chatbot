from __future__ import annotations
import hashlib
import json
import os
import subprocess
from functools import lru_cache
from pathlib import Path
_BACKEND_DIR = Path(__file__).resolve().parent.parent
_STAMP_FILE = _BACKEND_DIR / 'BUILD_INFO.json'

def _git(*args: str) -> str | None:
    try:
        out = subprocess.run(['git', *args], cwd=str(Path(__file__).resolve().parent.parent), capture_output=True, text=True, timeout=5)
        if out.returncode != 0:
            return None
        val = (out.stdout or '').strip()
        return val or None
    except Exception:
        return None

@lru_cache(maxsize=1)
def source_fingerprint() -> str:
    try:
        h = hashlib.sha256()
        for path in sorted(_BACKEND_DIR.rglob('*.py')):
            parts = path.parts
            if 'tests' in parts or '__pycache__' in parts:
                continue
            h.update(str(path.relative_to(_BACKEND_DIR)).encode())
            h.update(path.read_bytes())
        return h.hexdigest()[:12]
    except Exception:
        return 'unknown'

def _stamp_file_info() -> dict | None:
    try:
        data = json.loads(_STAMP_FILE.read_text())
        commit = str(data.get('commit') or '').strip()
        if not commit:
            return None
        return {'commit': commit[:12], 'branch': str(data.get('branch') or '').strip() or 'unknown', 'built_at': str(data.get('built_at') or '').strip() or 'unknown', 'dirty': data.get('dirty'), 'source': 'stamp'}
    except Exception:
        return None

@lru_cache(maxsize=1)
def get_build_info() -> dict:
    env_sha = (os.environ.get('MC_BUILD_SHA') or '').strip()
    if env_sha:
        return {'commit': env_sha[:12], 'branch': (os.environ.get('MC_BUILD_BRANCH') or '').strip() or 'unknown', 'built_at': (os.environ.get('MC_BUILD_TIME') or '').strip() or 'unknown', 'dirty': None, 'source': 'env', 'source_fingerprint': source_fingerprint()}
    stamped = _stamp_file_info()
    if stamped:
        return {**stamped, 'source_fingerprint': source_fingerprint()}
    commit = _git('rev-parse', '--short=12', 'HEAD')
    if not commit:
        return {'commit': 'unknown', 'branch': 'unknown', 'built_at': 'unknown', 'dirty': None, 'source': 'unavailable', 'source_fingerprint': source_fingerprint()}
    status = _git('status', '--porcelain')
    return {'commit': commit, 'branch': _git('rev-parse', '--abbrev-ref', 'HEAD') or 'unknown', 'built_at': _git('log', '-1', '--format=%cI') or 'unknown', 'dirty': bool(status), 'source': 'git', 'source_fingerprint': source_fingerprint()}
