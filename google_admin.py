"""One Google owner, browser-bound sign-in challenges and revocable sessions."""
from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from google.auth import exceptions
from google.auth.transport.requests import Request
from google.oauth2 import id_token

DB = Path(__file__).resolve().parent / 'data' / 'google-admin.sqlite3'
CLIENT = re.compile(r'[0-9]{1,32}-[a-zA-Z0-9_-]{1,160}\.apps\.googleusercontent\.com')
CHALLENGE_COOKIE = '__Host-minslab_google'
TTL = 600


class SignInError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def verify_google(credential, client):
    def transport(url, **kwargs):
        return Request()(url, **{**kwargs, 'timeout': 6})
    try:
        return id_token.verify_oauth2_token(credential, transport, audience=client)
    except exceptions.TransportError:
        raise SignInError(503, 'Google 인증 서버에 연결할 수 없습니다.') from None
    except (ValueError, TypeError, KeyError, exceptions.GoogleAuthError):
        raise SignInError(401, 'Google 인증을 다시 시도해 주세요.') from None


class GoogleAdmin:
    def __init__(self, path=DB):
        self.path = Path(path)

    def initialize(self, email, client=''):
        """Run locally once. Never recreate a missing owner record on a web request."""
        email = email.strip().lower()
        if not re.fullmatch(r'[a-z0-9.]+@gmail\.com', email) or (client and not CLIENT.fullmatch(client)):
            raise ValueError('Gmail 주소 또는 웹 클라이언트 ID를 확인하세요.')
        self.path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
        self.path.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE owner(id INTEGER PRIMARY KEY CHECK(id=1), email TEXT NOT NULL,
                    client TEXT NOT NULL, subject TEXT NOT NULL);
                CREATE TABLE challenges(key TEXT PRIMARY KEY, nonce TEXT NOT NULL,
                    client TEXT NOT NULL, expires INTEGER NOT NULL);
                CREATE TABLE sessions(key TEXT PRIMARY KEY, subject TEXT NOT NULL, expires INTEGER NOT NULL);
            """)
            db.execute("INSERT INTO owner VALUES(1,?,?,'')", (email, client))

    def connect(self):
        return sqlite3.connect(self.path.resolve().as_uri()+'?mode=rw', uri=True, timeout=3)

    def mode(self):
        try:
            with closing(self.connect()) as db:
                row = db.execute('SELECT client,subject FROM owner WHERE id=1').fetchone()
            if row:
                return 'google' if row[0] else ('locked' if row[1] else 'setup')
        except sqlite3.Error:
            pass
        return 'locked'

    def start(self, candidate, setup_authorized):
        now = int(time.time())
        key, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            client, subject = db.execute('SELECT client,subject FROM owner WHERE id=1').fetchone()
            if not client:
                if subject or not setup_authorized:
                    raise SignInError(403, '먼저 홈페이지에 로그인하세요.')
                client = candidate
            if not CLIENT.fullmatch(client):
                raise SignInError(400, 'Google 웹 클라이언트 ID 형식을 확인하세요.')
            db.execute('DELETE FROM challenges WHERE expires<=?', (now,))
            if db.execute('SELECT count(*) FROM challenges').fetchone()[0] >= 2048:
                raise SignInError(429, '잠시 후 다시 시도해 주세요.')
            db.execute('INSERT INTO challenges VALUES (?,?,?,?)', (digest(key), nonce, client, now+TTL))
        return key, {'client_id': client, 'nonce': nonce}

    def complete(self, key, credential, setup_authorized, lifetime):
        with closing(self.connect()) as db, db:
            row = db.execute('DELETE FROM challenges WHERE key=? RETURNING nonce,client,expires',
                             (digest(key),)).fetchone()
        if not row or row[2] <= time.time():
            raise SignInError(401, '로그인 요청이 만료되었습니다. 다시 시도하세요.')
        nonce, client, _ = row
        claims = verify_google(credential, client)
        sub = claims.get('sub')
        if (claims.get('iss') not in ('accounts.google.com', 'https://accounts.google.com')
                or claims.get('aud') != client or claims.get('azp', client) != client
                or claims.get('nonce') != nonce or claims.get('email_verified') is not True
                or not isinstance(claims.get('exp'), (int, float)) or claims['exp'] <= time.time()
                or not isinstance(sub, str) or not sub or len(sub) > 255):
            raise SignInError(401, '유효한 Google 인증 정보가 필요합니다.')
        now = int(time.time())
        token = 'g1.' + secrets.token_urlsafe(32)
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            email, saved_client, saved_sub = db.execute('SELECT email,client,subject FROM owner WHERE id=1').fetchone()
            if (str(claims.get('email')).lower() != email
                    or (saved_client and saved_client != client)
                    or (not saved_client and not setup_authorized)
                    or (saved_sub and saved_sub != sub)):
                raise SignInError(403, '등록된 관리자 Google 계정으로 로그인하세요.')
            if not saved_sub:
                db.execute('UPDATE owner SET client=?,subject=? WHERE id=1', (client, sub))
                db.execute('DELETE FROM challenges')
            db.execute('DELETE FROM sessions WHERE expires<=?', (now,))
            db.execute('INSERT INTO sessions VALUES(?,?,?)', (digest(token), sub, now+lifetime))
        return token

    def session(self, token):
        if not token.startswith('g1.') or len(token) != 46:
            return None
        with closing(self.connect()) as db:
            row = db.execute("""SELECT s.expires FROM sessions s JOIN owner o ON o.subject=s.subject
                WHERE o.id=1 AND o.subject<>'' AND o.client<>'' AND s.key=? AND s.expires>?""",
                (digest(token), time.time())).fetchone()
        return {'exp': row[0], 'provider':'google'} if row else None

    def logout(self, token):
        if token.startswith('g1.'):
            with closing(self.connect()) as db, db:
                db.execute('DELETE FROM sessions WHERE key=?', (digest(token),))


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='관리자 Gmail 계정 최초 등록')
    parser.add_argument('--email', required=True)
    parser.add_argument('--client-id', default='')
    args = parser.parse_args()
    GoogleAdmin().initialize(args.email, args.client_id)


def challenge_cookie(key=''):
    return (f'{CHALLENGE_COOKIE}={key}; Path=/; Max-Age={TTL if key else 0}; '
            'HttpOnly; Secure; SameSite=Strict').encode('ascii')


def handle_login(auth, action, headers, payload, key, authorized):
    if (headers.get('origin') != 'https://' + headers.get('host', '')
            or not headers.get('host')
            or headers.get('content-type', '').split(';')[0].strip() != 'application/json'):
        raise SignInError(403, '홈페이지에서 다시 로그인하세요.')
    if not auth.google or auth.mode == 'locked':
        raise SignInError(503, '관리자 계정 설정을 확인하세요.')
    if action == 'start':
        key, options = auth.google.start(str(payload.get('client_id', '')).strip(), authorized)
        return options, [challenge_cookie(key)]
    credential = payload.get('credential')
    if not key:
        raise SignInError(401, '로그인 요청이 만료되었습니다. 다시 시도하세요.')
    if not isinstance(credential, str) or not 1 <= len(credential) <= 12000:
        raise SignInError(400, '로그인 요청을 확인하세요.')
    token = auth.google.complete(key, credential, authorized, auth.session_seconds)
    return {'authenticated': True}, [challenge_cookie(), auth.cookie_header(token).encode('ascii')]
