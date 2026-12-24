"""Exercise the real Google verifier with a local test issuer key, never Google accounts."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from google.auth import crypt, jwt

import google_admin
import main
from admin_auth import AdminAuth, SESSION_COOKIE

CLIENT = '1000000000-testing.apps.googleusercontent.com'
ORIGIN = 'https://www.minslab.kr'


class GoogleAdminTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.signer = crypt.RSASigner(key, key_id='local')
        pub = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        cls.certs = SimpleNamespace(status=200, data=json.dumps({'local': pub.decode()}).encode())

    async def asyncSetUp(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'test.sqlite3'
        self.owner = google_admin.GoogleAdmin(path)
        self.owner.initialize('owner@gmail.com')
        self.auth = AdminAuth(password='setup-only', google=self.owner)
        self.enterContext(patch.object(main, 'ADMIN_AUTH', self.auth))
        self.transport = self.enterContext(patch('google_admin.Request'))
        self.transport.return_value.return_value = self.certs
        self.c = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url=ORIGIN, headers={'origin':ORIGIN}))

    async def setup_login(self):
        r = await self.c.post('/api/admin/login', json={'password':'setup-only'})
        self.assertEqual(r.status_code, 200)
        return self.c.cookies[SESSION_COOKIE]

    async def start(self):
        r = await self.c.post('/api/admin/google/start', json={'client_id':CLIENT})
        self.assertEqual(r.status_code, 200)
        self.assertIn('HttpOnly',r.headers['set-cookie'])
        self.assertEqual(r.headers['cache-control'],'no-store')
        self.assertEqual(r.json()['client_id'], CLIENT)
        return r.json()['nonce']

    async def finish(self, nonce, **claims):
        now = int(time.time())
        payload = dict(sub='owner-1', iss='https://accounts.google.com', aud=CLIENT,
                       iat=now-1, exp=now+300, email_verified=True, email='owner@gmail.com', nonce=nonce)
        payload.update(claims)
        credential = jwt.encode(self.signer,payload).decode()
        return await self.c.post('/api/admin/google/complete',json={'credential':credential})

    async def test_verified_google_replaces_all_password_sessions_and_survives_restart(self):
        old = await self.setup_login()
        self.assertIn('웹 클라이언트 ID', (await self.c.get('/admin/google')).text)
        r = await self.finish(await self.start())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.auth.mode,'google')
        self.assertIsNone(self.auth.verify_session(old))
        self.assertEqual((await self.c.post('/api/admin/login',json={'password':'setup-only'})).status_code,410)
        self.assertEqual((await self.c.get('/api/admin/session')).status_code,200)
        self.assertNotIn('type="password"', (await self.c.get('/admin')).text)
        token = self.c.cookies[SESSION_COOKIE]
        restarted = AdminAuth(google=google_admin.GoogleAdmin(self.owner.path))
        self.assertTrue(restarted.verify_session(token))
        await self.c.post('/api/admin/logout')
        self.assertIsNone(restarted.verify_session(token))
        page = (await self.c.get('/admin')).text
        self.assertIn('accounts.google.com/gsi/client',page)
        self.assertNotIn('type="password"',page)
        self.assertNotIn('owner@gmail.com',page)
        self.assertEqual((await self.finish(await self.start(),sub='different')).status_code,403)
        self.assertEqual((await self.finish(await self.start())).status_code,200)
        self.assertEqual(self.transport.return_value.call_args.kwargs['timeout'],6)

    async def test_rejects_wrong_identity_and_invalid_tokens_without_linking(self):
        await self.setup_login()
        for claims in [{'email':'other@gmail.com'}, {'email_verified':False}, {'sub':''},
                       {'aud':'other'}, {'azp':'other'}, {'exp':1}, {'iss':'other'}]:
            with self.subTest(fields=list(claims)):
                r = await self.finish(await self.start(), **claims)
                self.assertIn(r.status_code, (401,403))
                self.assertEqual(self.auth.mode,'setup')
        await self.start()
        self.assertEqual((await self.finish('wrong')).status_code,401)
        self.assertEqual(self.auth.mode,'setup')

    async def test_origin_cookie_expiry_and_replay(self):
        url='/api/admin/google/start'
        self.assertEqual((await self.c.post(url,json={'client_id':CLIENT})).status_code,403)
        await self.setup_login()
        self.assertEqual((await self.c.post(url,headers={'origin':'https://other.test'},json={})).status_code,403)
        self.assertEqual((await self.c.post(url,json={'client_id':'bad'})).status_code,400)
        nonce = await self.start()
        self.assertEqual((await self.finish(nonce,email='somebody@gmail.com')).status_code,403)
        self.assertEqual((await self.finish(nonce)).status_code,401)
        nonce = await self.start()
        with patch('google_admin.time.time',return_value=time.time()+601):
            self.assertEqual((await self.finish(nonce)).status_code,401)
        self.assertEqual(self.auth.mode,'setup')

    async def test_google_json_cookie_does_not_hide_site_session(self):
        await self.setup_login()
        result = await self.finish(await self.start())
        self.assertEqual(result.status_code,200)
        token = self.c.cookies[SESSION_COOKIE]
        cookie = 'g_state={"i_l":0,"i_ll":123}; '+SESSION_COOKIE+'='+token
        headers = {'cookie':cookie}
        self.assertEqual((await self.c.get('/api/admin/session',headers=headers)).status_code,200)
        page = (await self.c.get('/admin',headers=headers)).text
        self.assertIn('id="adminView"',page)
        self.assertNotIn('gsi/client',page)
        await self.c.post('/api/admin/logout',headers=headers)
        self.assertIsNone(self.auth.verify_session(token))

    async def test_preconfigured_client_accepts_only_registered_gmail(self):
        direct = google_admin.GoogleAdmin(self.owner.path.with_name("direct.sqlite3"))
        direct.initialize("owner@gmail.com",CLIENT)
        self.auth.google = direct
        self.assertEqual((await self.c.post("/api/admin/login",json={"password":"setup-only"})).status_code,410)
        self.assertEqual((await self.finish(await self.start(),email="other@gmail.com")).status_code,403)
        self.assertEqual((await self.finish(await self.start())).status_code,200)
        self.assertEqual((await self.c.get("/api/admin/session")).status_code,200)

    async def test_missing_database_does_not_enable_password_fallback(self):
        old = await self.setup_login()
        self.owner.path.unlink()
        self.assertIsNone(self.auth.verify_session(old))
        self.assertEqual((await self.c.post('/api/admin/login',json={'password':'setup-only'})).status_code,410)
        self.assertEqual((await self.c.get('/admin')).status_code,503)
