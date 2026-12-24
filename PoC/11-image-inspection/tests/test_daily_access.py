import hashlib
import hmac
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import main
from app.config import Settings
from app.daily_access import KST, access_window, daily_password

SECRET = 'test-only-inspection-secret'
MIDNIGHT = int(datetime(2027, 1, 1, tzinfo=KST).timestamp())
PREFIX = '/poc/image-inspection'


@pytest.fixture
def access(tmp_path, monkeypatch):
    clock = SimpleNamespace(now=MIDNIGHT - 10)
    monkeypatch.setattr(main, 'time', SimpleNamespace(time=lambda: clock.now))
    settings = Settings({'DATA_DIR': str(tmp_path), 'SESSION_SECRET': SECRET,
                         'ADMIN_PASSWORD': 'obsolete', 'REVIEWER_PASSWORD': 'obsolete',
                         'COOKIE_SECURE': 'true', 'EXTERNAL_API_ENABLED': 'false'})
    with TestClient(main.create_app(settings), base_url='https://testserver') as client:
        yield client, clock


def reveal(client, role, stamp):
    path = f'{PREFIX}/api/admin/daily-passwords/{role}'
    signature = hmac.digest(SECRET.encode(), f'{stamp}:POST:{path}'.encode(), 'sha256').hex()
    return client.post(path, headers={'x-inspection-admin': f'{stamp}:{signature}'})


def login(client, role, password):
    return client.post(PREFIX + '/api/login', json={'role': role, 'password': password})


def test_only_site_admin_can_reveal_one_role(access):
    client, clock = access
    path = PREFIX + '/api/admin/daily-passwords/admin'
    assert client.post(path).status_code == 403
    assert client.post(path, headers={'x-inspection-admin': '1:invalid'}).status_code == 403
    assert reveal(client, 'admin', clock.now - 61).status_code == 403
    assert reveal(client, 'owner', clock.now).status_code == 404
    admin = reveal(client, 'admin', clock.now)
    reviewer = reveal(client, 'reviewer', clock.now)
    assert admin.headers['cache-control'] == 'no-store'
    assert admin.json()['password'] not in reviewer.text
    assert reviewer.json()['password'] not in admin.text
    for response in (admin, reviewer):
        role, password = response.json()['role'], response.json()['password']
        assert login(client, role, 'obsolete').status_code == 401
        assert login(client, role, '한글').status_code == 401
        other = 'reviewer' if role == 'admin' else 'admin'
        assert login(client, other, password).status_code == 401
        assert login(client, role, password).status_code == 200
        assert client.get(PREFIX + '/api/config').json()['role'] == role
        assert client.post(path).status_code == 403
        assert password not in client.get(PREFIX + '/api/config').text


@pytest.mark.parametrize('role', ['reviewer', 'admin'])
def test_password_and_cookie_roll_over_at_korean_midnight(access, role):
    client, clock = access
    data = reveal(client, role, clock.now).json()
    assert data['day'] == '2026-12-31' and data['expires_at'] == MIDNIGHT
    assert data['password'] == daily_password(SECRET, role, access_window(MIDNIGHT - 86400)[0])
    response = login(client, role, data['password'])
    assert 'Max-Age=10;' in response.headers['set-cookie']
    assert client.get(PREFIX + '/api/jobs').status_code == 200
    clock.now = MIDNIGHT
    assert client.get(PREFIX + '/api/jobs').status_code == 401
    assert login(client, role, data['password']).status_code == 401
    new = reveal(client, role, clock.now).json()
    assert new['day'] == '2027-01-01' and new['password'] != data['password']
    assert 'Max-Age=28800;' in login(client, role, new['password']).headers['set-cookie']
    clock.now += 8 * 3600
    assert client.get(PREFIX + '/api/jobs').status_code == 401


def test_no_legacy_session_or_password_fallback(access):
    client, clock = access
    with client.app.state.store.connect() as db:
        db.execute('INSERT INTO sessions VALUES (?,?,?)',
                   (hashlib.sha256(b'old').hexdigest(), 'admin', clock.now + 3600))
    assert client.get(PREFIX + '/api/jobs', headers={'cookie': 'poc11_session=old'}).status_code == 401
    client.app.state.settings.values['SESSION_SECRET'] = ''
    assert login(client, 'admin', 'obsolete').status_code == 503
    assert reveal(client, 'admin', clock.now).status_code == 403
