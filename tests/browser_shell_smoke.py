"""Run with Playwright Python installed: browser_shell_smoke.py --html rendered.html.

Executes the real inline browser code with isolated API responses; no provider calls
or production data writes. --url checks a deployed shell with the same API fixtures.
"""
import argparse,json
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright,expect

def check(page,html=None,url='https://www.minslab.kr/'):
    errors=[];seen=[]
    admin=False
    page.on('pageerror',lambda error:errors.append(str(error)))
    def serve(route):
        path=urlparse(route.request.url).path
        if route.request.url.split('#')[0]==url and html is not None:
            route.fulfill(content_type='text/html',body=html)
        elif path=='/api/home-chat/models':
            route.fulfill(json={'models':[
                {'name':'gpt-5.4-mini','label':'gpt 5.4 mini','disabled':False},
                {'name':'gpt-5.4','label':'gpt 5.4','disabled':False},
                {'name':'gpt-6.3-astra','label':'gpt 6.3' if admin else 'gpt 6.3(로그인 필요)','disabled':not admin},
            ],'default':'gpt-5.4-mini'})
        elif path=='/api/health':
            route.fulfill(json={'ok':True,'services':{},'stats':{}})
        elif path=='/api/history':
            route.fulfill(json={'saved':True,'items':[
                {'id':'history-test','title':'관리자 대화','model':'gpt-6.3-astra',
                 'messages':[{'role':'assistant','content':'저장된 답변'}]},
            ],'storage':'local'})
        elif path=='/api/home-chat':
            seen.append(route.request.post_data_json)
            if seen[-1]['model']=='gpt-6.3-astra' and not admin:
                route.fulfill(status=401,json={'error':'GPT 6.3은 관리자 로그인이 필요합니다.'})
                return
            route.fulfill(content_type='application/x-ndjson',body=json.dumps({'type':'token','content':'검증 응답입니다.'},ensure_ascii=False)+'\n'+json.dumps({'type':'done','metrics':{}})+'\n')
        elif path.startswith('/api/'):
            route.fulfill(json={})
        elif route.request.is_navigation_request() and route.request.frame!=page.main_frame:
            route.fulfill(content_type='text/html',body='<!doctype html><title>Isolated service frame</title>')
        elif urlparse(route.request.url).hostname not in {'www.minslab.kr','127.0.0.1','localhost'}:
            route.fulfill(body='',content_type='text/javascript' if route.request.resource_type=='script' else 'text/css')
        else:route.continue_()
    page.route('**/*',serve)
    page.goto(url,wait_until='domcontentloaded')
    menu=page.locator('#modelSelect')
    locked=menu.locator('option[value="gpt-6.3-astra"]')
    expect(menu).to_have_value('gpt-5.4-mini')
    expect(menu.locator('option')).to_have_text(['gpt 5.4 mini','gpt 5.4','gpt 6.3(로그인 필요)'])
    expect(locked).to_be_disabled()
    page.locator('[data-history="history-test"]').evaluate('button=>button.click()')
    expect(menu).to_have_value('gpt-5.4-mini')
    expect(page.locator('.message.assistant .message-role')).to_have_text('gpt 6.3')
    menu.select_option('gpt-5.4')
    admin=True
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    expect(locked).to_have_text('gpt 6.3')
    expect(locked).to_be_enabled()
    expect(menu).to_have_value('gpt-5.4')
    menu.select_option('gpt-6.3-astra')
    admin=False
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    expect(locked).to_be_disabled()
    expect(menu).to_have_value('gpt-5.4-mini')
    expect(page.locator('#healthLabel')).to_have_text('서버 정상')
    assert page.evaluate('typeof document.querySelector("#chatForm").onsubmit')=='function'
    page.locator('#chatInput').fill('초기화 회귀 검증')
    page.locator('#chatInput').press('Enter')
    expect(page.locator('.message.assistant .message-body').last).to_have_text('검증 응답입니다.')
    assert seen and seen[0]['messages'][-1]['content']=='초기화 회귀 검증'
    assert seen[0]['model']=='gpt-5.4-mini' and seen[0]['max_tokens']==16384
    expect(page.locator('#sendButton')).to_be_enabled()
    admin=True
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    expect(locked).to_be_enabled()
    menu.select_option('gpt-6.3-astra')
    admin=False
    page.locator('#chatInput').fill('세션 만료 검증')
    page.locator('#chatInput').press('Enter')
    expect(page.locator('.message.assistant .message-body').last).to_contain_text('관리자 로그인')
    expect(locked).to_be_disabled()
    expect(menu).to_have_value('gpt-5.4-mini')
    assert [request['model'] for request in seen]==['gpt-5.4-mini','gpt-6.3-astra']
    for menu in ['portfolio','poc','presentations','home']:
        page.locator(f'.site-nav [data-page="{menu}"]').click()
        expect(page.locator(f'.site-nav [data-page="{menu}"]')).to_have_class('active')
    assert errors==[],errors
    return {'chat_submit_and_stream':True,'navigation':['portfolio','poc','presentations','home'],'page_errors':errors}

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--html',type=Path);parser.add_argument('--url',default='https://www.minslab.kr/');args=parser.parse_args()
    with sync_playwright() as p:
        options={'headless':True,'args':['--no-sandbox']}
        installed=list(Path('/home/ubuntu/.cache/ms-playwright/chromium-1248').glob('chrome-linux*/chrome'))
        if installed:options['executable_path']=str(installed[0])
        with p.chromium.launch(**options) as browser:
            for viewport in [{'width':1440,'height':1000},{'width':390,'height':844}]:
                page=browser.new_page(viewport=viewport)
                print(json.dumps({'viewport':viewport,**check(page,args.html.read_text() if args.html else None,args.url)},ensure_ascii=False));page.close()

if __name__=='__main__':main()
