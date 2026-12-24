"""Only task definitions and inspection assets are administered by the site owner."""
import hashlib
import json
import re
from pathlib import Path
import secrets

import httpx

from env_utils import env_first

PREFIX = '/api/admin/field-inspection/'
KEY_PATH = Path(__file__).parent / 'data' / 'field-admin.key'
FIELDS = {
    'tasks': {'task_name', 'purpose', 'content', 'department', 'manager', 'custom_fields'},
    'assets': {'name', 'category', 'address', 'address_detail', 'sido'},
}


async def write(table, raw):
    if table not in FIELDS or len(raw) > 131072:
        return 400
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        return 400
    if not isinstance(payload, dict):
        return 400
    action, key, values = (payload.get(k) for k in ('action', 'id', 'values'))
    if action not in ('insert','update','delete') or not re.fullmatch('[a-zA-Z0-9_-]{1,100}', str(key or '')):
        return 400
    if action != 'delete' and (not isinstance(values, dict) or set(values) != FIELDS[table]):
        return 400
    column = 'task_id' if table == 'tasks' else 'asset_id'
    origin = env_first('VITE_FIELD_INSPECTION_SUPABASE_URL', default='').rstrip('/')
    api_key = env_first('VITE_FIELD_INSPECTION_SUPABASE_PUBLISHABLE_KEY')
    if not api_key or not re.fullmatch(r'https://[a-z0-9-]+\.supabase\.co', origin):
        return 503
    method = {'insert':'POST','update':'PATCH','delete':'DELETE'}[action]
    params = {} if action == 'insert' else {column:'eq.'+str(key)}
    params['select'] = column
    body = {**values,column:key} if action == 'insert' else (values if action == 'update' else None)
    try:
        headers = {'apikey':api_key,'prefer':'return=representation',
                   'x-minslab-field-admin':KEY_PATH.read_text().strip()}
        if api_key.startswith('eyJ'):
            headers['Authorization'] = 'Bearer '+api_key
        async with httpx.AsyncClient(timeout=12,trust_env=False) as client:
            response = await client.request(method, f'{origin}/rest/v1/{table}', headers=headers,
                                            params=params, json=body)
        if not response.is_success:
            return 409 if response.status_code == 409 else 502
        return 200 if response.json() == [{column:key}] else 409
    except (OSError, httpx.HTTPError, ValueError):
        return 503


if __name__ == '__main__':
    if not KEY_PATH.exists():
        KEY_PATH.touch(mode=0o600, exist_ok=False)
        KEY_PATH.write_text(secrets.token_urlsafe(48))
    key = KEY_PATH.read_text().strip()
    if len(key) < 48:
        raise ValueError('관리자 키 설정을 확인하세요.')
    # Only the fingerprint belongs in the RLS policy.
    print(hashlib.sha256(key.encode()).hexdigest())
