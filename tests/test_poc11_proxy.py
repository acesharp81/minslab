import gzip
import hashlib
import hmac
import unittest
from unittest.mock import patch
import httpx
from poc11_proxy import proxy_inspection

class InspectionProxyTests(unittest.IsolatedAsyncioTestCase):
    async def invoke(self,admin=False,body=b'',path='/poc/image-inspection/api/jobs',status=200,method='POST'):
        seen=[];sent=[]
        async def receive():return {'type':'http.request','body':body,'more_body':False}
        async def send(message):sent.append(message)
        async def handler(request):
            seen.append(request)
            cookie='poc11_session=; Max-Age=0; HttpOnly; Path=/poc/image-inspection' if path.endswith('/logout') else 'poc11_session=abc; HttpOnly; Path=/poc/image-inspection'
            return httpx.Response(status,headers={'set-cookie':cookie,'content-type':'application/json'},stream=httpx.ByteStream(b'{"ok":true}'))
        client=httpx.AsyncClient
        with patch('poc11_proxy.secret',return_value='test-secret'),patch('poc11_proxy.httpx.AsyncClient',side_effect=lambda **kw:client(transport=httpx.MockTransport(handler),**kw)):
            await proxy_inspection({'path':path,'method':method,'query_string':b'',
               'headers':[(b'cookie',b'admin=private; poc11_session=own; other=secret'),(b'x-inspection-admin',b'forged'),(b'host',b'minslab.kr'),(b'origin',b'https://minslab.kr'),(b'content-type',b'application/json')]},receive,send,'http://inspection',is_admin=admin)
        return seen,sent
    async def test_cookie_isolation_and_no_forged_auth(self):
        seen,sent=await self.invoke(body=b'{}')
        self.assertEqual(seen[0].headers['cookie'],'poc11_session=own')
        self.assertNotIn('x-inspection-admin',seen[0].headers)
        self.assertIn(b'set-cookie',dict(sent[0]['headers']))
        self.assertIn(b'; Secure',dict(sent[0]['headers'])[b'set-cookie'])
        self.assertEqual(seen[0].content,b'{}')
    async def test_daily_password_requires_the_shared_site_session(self):
        path='/poc/image-inspection/api/admin/daily-passwords/reviewer'
        seen,sent=await self.invoke(path=path)
        self.assertFalse(seen)
        self.assertEqual(sent[0]['status'],401)
        self.assertEqual(dict(sent[0]['headers'])[b'cache-control'],b'no-store')
        seen,_=await self.invoke(path=path,admin=True)
        self.assertIn('x-inspection-admin',seen[0].headers)
    async def test_admin_signs_method_path(self):
        seen,_=await self.invoke(admin=True)
        stamp,digest=seen[0].headers['x-inspection-admin'].split(':')
        self.assertEqual(digest,hmac.new(b'test-secret',f'{stamp}:POST:/poc/image-inspection/api/jobs'.encode(),hashlib.sha256).hexdigest())
    async def test_oversize_body_never_reaches_upstream(self):
        seen,sent=await self.invoke(body=b'x'*(21*1024*1024+1))
        self.assertFalse(seen);self.assertEqual(sent[0]['status'],413)

    async def test_logout_clears_local_and_shared_browser_cookies(self):
        for admin in (False,True):
            _,sent=await self.invoke(admin=admin,path='/poc/image-inspection/api/logout')
            cookies=[v.decode() for k,v in sent[0]['headers'] if k==b'set-cookie']
            self.assertEqual(len(cookies),2)
            self.assertTrue(any('poc11_session=' in c and 'Max-Age=0' in c for c in cookies))
            self.assertTrue(any('minslab_admin_session=' in c and 'Path=/;' in c and 'Max-Age=0' in c for c in cookies))

    async def test_failed_logout_or_other_request_does_not_end_shared_session(self):
        for path,status,method in [('/poc/image-inspection/api/logout',403,'POST'),('/poc/image-inspection/api/logout',500,'POST'),('/poc/image-inspection/api/logout',200,'GET'),('/poc/image-inspection/api/jobs',200,'POST')]:
            _,sent=await self.invoke(admin=True,path=path,status=status,method=method)
            self.assertFalse(any(b'minslab_admin_session=' in v for k,v in sent[0]['headers'] if k==b'set-cookie'))

    async def test_compressed_wire_bytes_and_validators_survive_the_proxy(self):
        raw='검사 결과 '*1000;compressed=gzip.compress(raw.encode());sent=[];seen=[]
        async def receive():return {'type':'http.request','body':b'','more_body':False}
        async def send(msg):sent.append(msg)
        async def handler(request):
            seen.append(request)
            if 'if-none-match' in request.headers:
                return httpx.Response(304,headers={'etag':'W/"evidence"','cache-control':'private, no-cache','vary':'Cookie'},stream=httpx.ByteStream(b''))
            return httpx.Response(200,headers={'content-encoding':'gzip','content-type':'application/json','etag':'W/"evidence"','vary':'Accept-Encoding'},stream=httpx.ByteStream(compressed))
        client=httpx.AsyncClient
        with patch('poc11_proxy.httpx.AsyncClient',side_effect=lambda **kw:client(transport=httpx.MockTransport(handler),**kw)):
            scope={'path':'/poc/image-inspection/api/jobs/j','method':'GET','headers':[(b'accept-encoding',b'gzip')]}
            await proxy_inspection(scope,receive,send,'http://inspection')
            headers=dict(sent[0]['headers'])
            self.assertEqual(seen[0].headers['accept-encoding'],'gzip')
            self.assertEqual(headers[b'content-encoding'],b'gzip')
            self.assertEqual(headers[b'etag'],b'W/"evidence"')
            self.assertEqual(headers[b'vary'],b'Accept-Encoding')
            self.assertEqual(int(headers[b'content-length']),len(compressed))
            self.assertEqual(sent[1]['body'],compressed)
            self.assertEqual(gzip.decompress(sent[1]['body']).decode(),raw)
            sent.clear();scope['headers']=[(b'if-none-match',b'W/"evidence"')]
            await proxy_inspection(scope,receive,send,'http://inspection')
            self.assertEqual(seen[-1].headers['if-none-match'],'W/"evidence"')
            self.assertEqual(seen[-1].headers['accept-encoding'],'identity')
            self.assertEqual(sent[0]['status'],304)
            self.assertNotIn(b'content-length',dict(sent[0]['headers']))
            self.assertEqual(sent[1]['body'],b'')
