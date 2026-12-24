from pathlib import Path
import tempfile
from unittest import IsolatedAsyncioTestCase, mock

import httpx

import field_admin
import main


class FieldAdminTests(IsolatedAsyncioTestCase):
    async def test_admin_guard_and_fixed_upstream(self):
        origin = "https://www.minslab.kr"
        c = await self.enterAsyncContext(httpx.AsyncClient(
            base_url=origin, transport=httpx.ASGITransport(app=main.app), headers={'origin':origin}))
        url = field_admin.PREFIX+'assets'
        payload = {'id':'test-1','action':'delete'}
        self.assertEqual((await c.post(url,json=payload)).status_code,401)
        self.enterContext(mock.patch.object(main,'admin_session',return_value={'exp':1}))
        self.assertEqual((await c.post(url,json=payload,headers={'origin':'https://other.test'})).status_code,403)
        self.assertEqual((await c.post(field_admin.PREFIX+'results',json=payload)).status_code,400)
        self.assertEqual((await c.post(url,json={**payload,'id':'a,b'})).status_code,400)
        self.assertEqual((await c.post(url,json={**payload,'action':'insert','values':{'name':'only'}})).status_code,400)
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'key'
        tmp.write_text('only-for-test')
        self.enterContext(mock.patch.object(field_admin,'KEY_PATH',tmp))
        self.enterContext(mock.patch.object(field_admin,'env_first',side_effect=['https://example.supabase.co','test']))
        with mock.patch.object(httpx.AsyncClient,'request',autospec=True) as send:
            send.return_value = httpx.Response(200,json=[{'asset_id':'test-1'}])
            self.assertEqual(await field_admin.write('assets',b'{"action":"delete","id":"test-1"}'),200)
            self.assertEqual(send.call_args.args[1:],('DELETE','https://example.supabase.co/rest/v1/assets'))
            self.assertEqual(send.call_args.kwargs['params'],{'asset_id':'eq.test-1','select':'asset_id'})
            self.assertEqual(send.call_args.kwargs['headers']['x-minslab-field-admin'],'only-for-test')
