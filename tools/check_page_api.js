const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {endpoints, scripts} = require('../server/internal/web/pages.json');

// Exercise the page dispatcher against a local request recorder.
function client() {
  const window = {ScrcpyGateConfig:{endpoints}};
  const document = {addEventListener() {}};
  vm.runInNewContext(fs.readFileSync(require.resolve('../static/shared/api.js'), 'utf8'), {window, document});
  const api = window.ScrcpyGateApi;
  api.request = async (path, opts) => [path, opts.method];
  return api;
}

// Browser focus needs to stay in the originating keyboard gesture.
test('local actions run synchronously and failures stay catchable', async () => {
  const api = client();
  let active = false;
  api.register({'keyboard.focus': () => { active = true; throw new Error('unavailable'); }});
  const result = api.configured('keyboard.focus');
  assert.equal(active, true);
  await assert.rejects(result, /unavailable/);
  assert.equal(api.isConfigured('sessions.create'), false);
  await assert.rejects(api.configured('sessions.create'), {code:'API_NOT_CONFIGURED'});
});

// Administrator actions must never take the local stop-self path.
test('admin controls use direct HTTP routes without loading the player', async () => {
  const api = client();
  const opts = {params:{deviceId:'lab/1'}};
  assert.deepEqual(await api.configured('devices.stop',opts), ['/api/devices/lab%2F1/mirror/stop','POST']);
  assert.deepEqual(await api.configured('devices.release',opts), ['/api/devices/lab%2F1/control/release','POST']);
  for (const [page,assets] of Object.entries(scripts)) {
    assert.equal(assets.some(s => s.includes('mirror-transport.js')), page === 'mirror.html', page);
  }
  for (const page of ['login','site','mirror-admin','push']) {
    assert.ok(!scripts[page+'.html'].some(s => s.includes('v2-adapter.js')), page);
  }
});
