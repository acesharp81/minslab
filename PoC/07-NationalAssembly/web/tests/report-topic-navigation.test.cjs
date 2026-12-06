const fs = require('node:fs'), vm = require('node:vm');
const assert = require('node:assert/strict');
const {test} = require('node:test');
const path = require('node:path');
const app = fs.readFileSync(path.join(__dirname, '../app.js'), 'utf8');
const reports = fs.readFileSync(path.join(__dirname, '../topic-reports.js'), 'utf8');
function context(href = 'https://example.test/poc/national-assembly/?report=other#topic-reports') {
  const c = vm.createContext({URL, window:{location:{href}}});
  vm.runInContext(app.slice(app.indexOf('function meetingReportSourceTarget('),
    app.indexOf('function restoredMeetingReportId(')), c);
  vm.runInContext(reports.slice(reports.indexOf('  function meetingReportHref('),
    reports.indexOf('  let meetingNavigationRequest')), c);
  return c;
}
test('structured result carries its exact issue ID and structured view in the link', () => {
  const c = context();
  const url = new URL(c.meetingReportHref({broadcast_id:'meeting', id:'meeting:structured-topic-mobile-id', authority_status:'PROVISIONAL'}), 'https://example.test');
  assert.equal(url.searchParams.get('report'), 'meeting');
  assert.equal(url.searchParams.get('report-topic'), 'structured-topic-mobile-id');
  assert.equal(url.searchParams.get('report-view'), 'structured');
  assert.equal(url.pathname, '/poc/national-assembly/');
  assert.equal(url.hash, '#reports');
});
test('official integration and original summaries use their own view and preserve colons in IDs', () => {
  const c = context();
  for (const [authority, view] of [['OFFICIAL_INTEGRATED','official'],['PROVISIONAL','provisional']]) {
    const target = c.meetingReportSourceTarget({broadcast_id:'meeting',id:'meeting:issue:sub-id',authority_status:authority});
    assert.equal(target.topicId, 'issue:sub-id');
    assert.equal(target.view, view);
  }
});
test('official executive material targets the source agenda instead of a LIVE topic', () => {
  const target = context().meetingReportSourceTarget({broadcast_id:'broadcast',id:'executive-official:148970595:report-3'});
  assert.equal(target.topicId, 'report-3');
  assert.equal(target.view, 'executive');
});
test('missing source IDs do not inherit an unrelated topic from the current URL', () => {
  const c = context('https://example.test/?report=old&report-topic=old-topic&report-view=structured');
  const url = new URL(c.meetingReportHref({broadcast_id:'meeting'}), 'https://example.test');
  assert.equal(url.searchParams.has('report-topic'), false);
  assert.equal(url.searchParams.has('report-view'), false);
});
test('a target applies only to its own meeting and a recognized view', () => {
  const c = context('https://example.test/?report=meeting&report-topic=issue&report-view=structured');
  assert.equal(c.requestedMeetingReportTopic('meeting').topicId, 'issue');
  assert.equal(c.requestedMeetingReportTopic('other'), null);
  c.window.location.href = 'https://example.test/?report=meeting&report-topic=issue&report-view=unknown';
  assert.equal(c.requestedMeetingReportTopic('meeting'), null);
});

test('report entry selects one evidence target and respects a search, refresh, or explicit deselection', () => {
  const selection = app.slice(app.indexOf('  const focusTopic =', app.indexOf('function renderMeetingBrief(')),
    app.indexOf('\nfunction renderOfficialUtteranceBrowser('));
  const first = {type:'topic_group', id:'g1', title:'첫 대주제'};
  const second = {type:'topic_group', id:'g2', title:'다른 대주제'};
  const issue = {id:'s1', source_structured_topic_id:'issue', title:'검색한 쟁점'};
  const calls = [];
  const c = vm.createContext({
    brief: {report_summary:{topics:[issue]}}, briefView:'structured', item:{}, topicById:new Map(),
    document:{getElementById:() => ({})}, root:{querySelector:() => ({}), prepend() {}},
    CSS:{escape:v => v}, focusMeetingReportTopic:() => true, magazineElement:() => ({setAttribute() {}}),
    openMeetingBriefEvidence:(_item, type, id) => calls.push([type, id]),
  });
  vm.runInContext('function renderSelection(firstGroupEvidence, record, options, previousPanel) {\n' + selection, c);
  function check(expected, record = {}, options = {}, previousPanel = null, group = first) {
    calls.length = 0;
    c.renderSelection(group, record, options, previousPanel);
    assert.deepEqual(calls, expected);
  }
  check([['topic_group', 'g1']]);
  check([['summary_topic', 's1']], {_focus_topic_id:'issue'});
  check([['topic_group', 'g2']], {}, {evidence:second});
  check([['topic_group', 'g2']], {}, {}, {view:'structured', selection:second});
  check([], {}, {}, {view:'structured', selection:null});
  check([], {_focus_topic_id:'removed'});
  check([], {}, {}, null, null);
});
