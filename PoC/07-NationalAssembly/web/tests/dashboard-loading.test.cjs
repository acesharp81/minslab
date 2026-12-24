const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {test} = require('node:test');
const assert = require('node:assert/strict');
const src = fs.readFileSync(path.join(__dirname,'../dashboard.js'), 'utf8');
const init = src.slice(src.indexOf("let dashboardStarted"), src.indexOf('document.querySelector("#refreshButton")'));

test('hidden historical panels never trigger dashboard requests on current tabs', () => {
  let calls = 0, visible = false, onChange;
  const document = {
    querySelector(selector) {
      assert.match(selector,/assembly/);
      assert.match(selector,/cabinet/);
      return visible ? {} : null;
    },
    addEventListener(event, fn) {
      assert.equal(event, 'workspace-tab-change');
      onChange = fn;
    }
  };
  vm.runInNewContext(init,{document, initializeDashboard: () => { calls++; }});
  for (const tab of ['reports','live','extras','topic-reports']) onChange({detail:{tab}});
  assert.equal(calls,0);
  visible = true;
  onChange();
  onChange();
  assert.equal(calls,1);
});
