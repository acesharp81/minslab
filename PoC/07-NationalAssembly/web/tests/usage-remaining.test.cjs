const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const {test}=require('node:test');
const code=fs.readFileSync(require('node:path').join(__dirname,'../app.js'),'utf8');
const source=code.slice(code.indexOf('function aiRemainingCards('),code.indexOf('function renderAiUsage('));
function cards(payload){const c=vm.createContext({payload});vm.runInContext(source,c);return JSON.parse(vm.runInContext('JSON.stringify(aiRemainingCards(payload))',c));}
const payload=()=>({status:'AVAILABLE',workload_groups:[{models:[
{id:'mini',label:'Mini',limit:10000000,remaining:9800000,unit:'tokens',period:'DAILY_UTC'},
{id:'openrouter',label:'OpenRouter',limit:950,remaining:0,unit:'requests',period:'DAILY_UTC'},
{id:'main',label:'GPT-5.4',limit:1000000,remaining:700000,unit:'tokens',period:'DAILY_UTC'},
{id:'terra',label:'Terra',limit:100,remaining:7.5,unit:'USD'},
{id:'mistral',label:'Mistral',limit:10,remaining:8.35,unit:'USD'}]}]});
test('four text models exclude Solar and retired audio credit',()=>{
 const c=cards(payload());assert.equal(c.length,4);assert.equal(c[0].label,'(일) 980만');assert.equal(c[1].label,'(일) 소진');assert.equal(c[2].label,'(일) 70만');assert.equal(c[3].label,'(월) $7.500');assert.ok(c.every(item=>item.id!=='mistral'));
});
test('missing or unavailable usage is never presented as a full balance',()=>{
 assert.ok(cards({status:'UNAVAILABLE'}).every(c=>c.percent===null));assert.ok(cards({}).every(c=>c.percent===null));
});
test('unconfirmed credit is distinguished from exhausted credit',()=>{
 const p=payload();p.workload_groups[0].models[3]={id:'terra',status:'CREDIT_UNCONFIRMED'};
 assert.equal(cards(p)[3].label,'크레딧 확인');
});
test('negative remaining is clamped and service scope is disclosed',()=>{
 const p=payload();p.workload_groups[0].models[0].remaining=-100;
 assert.equal(cards(p)[0].percent,0);assert.match(cards(p)[2].title,/계정 전체 잔액과 다를/);
});

test('Terra is a fraction of the monthly $100, not of its $8 opening balance',()=>{ assert.equal(cards(payload())[3].percent,7.5); });

 test('central balance overrides local groups without displaying Solar',()=>{
 const p=payload();p.shared_budget={models:[{id:'gpt-5.4',label:'GPT 5.4',unit:'tokens',limit:1000000,remaining:1234},{id:'solar-pro4',label:'Solar',unit:'USD',limit:110,remaining:109.7}]};
 const c=cards(p);assert.ok(Math.abs(c[2].percent-.1234)<1e-10);assert.match(c[2].title,/PoC7·PoC10·PoC11/);assert.equal(c.length,4);assert.ok(c.every(item=>item.id!=='solar'));
});

 test('monthly processing never replaces the mini daily usage display',()=>{
 const p=payload();p.workload_groups[0].models[0]={id:'realtime-credit',label:'GPT-6 Luna',model:'gpt-6-luna',provider:'OpenAI',remaining:19.99,limit:20,unit:'USD',period:'CREDIT_GRANT',billing_route:'MONTHLY_CREDIT_SPILLOVER'};
 p.shared_budget={models:[{id:'gpt-5.4-mini',label:'GPT-5.4 mini',unit:'tokens',limit:10000000,remaining:0}]};
 const c=cards(p);assert.equal(c[0].id,'mini');assert.equal(c[0].name,'GPT-5.4 mini');assert.equal(c[0].label,'(일) 소진');assert.doesNotMatch(c[0].title,/Luna|달러/);assert.equal(c.length,4);
 p.workload_groups[0].models[0]=payload().workload_groups[0].models[0];
 p.shared_budget.models[0].remaining=10000000;
 assert.equal(cards(p)[0].name,'GPT-5.4 mini');assert.equal(cards(p)[0].label,'(일) 1,000만');
});
