const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const { test } = require('node:test');
const code = fs.readFileSync(path.join(__dirname, '../app.js'), 'utf8');
const ctx = vm.createContext({});
vm.runInContext(code.slice(code.indexOf('function summarizeUtterance('),
  code.indexOf('function renderLiveTranscript(')), ctx);

function caption(i, text) {
  return {segment_id: String(i), source_segment_id:'smi-'+i, broadcast_id:'b',
    cursor:i, received_at:new Date(Date.UTC(2026,11,22,0,0,i*3)).toISOString(),
    text, is_final:true, speaker_label:'화자 미확인', summary:'표시 금지'};
}
test('verbatim panel retains more than 160 paragraphs and repeated quotes in time order',()=>{
  const input = Array.from({length:2200},(_,i)=>caption(i,i%3===0?'반복 구절.':'공식 자막 '+i+'.'));
  const rows = ctx.transcriptParagraphs([...input].reverse());
  assert.ok(rows.length>160);
  assert.equal(rows.map(r=>r.text).join(' '), input.map(s=>s.text).join(' '));
  assert.equal(rows.flatMap(r=>r.ids).length, input.length);
  assert.ok(!rows[0].speaker && !rows[0].stt);
});
test('regular caption turns stay bounded and preserve every original segment',()=>{
  const input = Array.from({length:961},(_,i)=>caption(i,'발언입니다.'));
  const turns=ctx.groupTranscriptSegments(input);
  assert.equal(turns.length,25);
  assert.equal(turns[0].text,ctx.groupTranscriptSegments(input.slice(0,50))[0].text);
  assert.equal(turns.flatMap(t=>t.segment_ids).length,961);
  input[1].text='-다음 의원입니다.';
  assert.equal(ctx.groupTranscriptSegments(input)[0].segment_count,1);
});
test('transcription is marked and separate from the caption, without exposing internal codes',()=>{
  const stt={...caption(0,'발언'),source_segment_id:'stt-000-1',speaker_label:'chunk-1:spk:0'};
  const rows=ctx.transcriptParagraphs([stt,caption(1,'공식')]);
  assert.equal(rows.length,2);
  assert.ok(rows[0].stt && !rows[0].speaker && !rows[1].stt);
});
