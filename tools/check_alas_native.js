const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

// Read exactly the browser scripts shipped by the Go server.
function read(file) { return fs.readFileSync(file, 'utf8'); }

test('ALAS uses the WebUI password only when entered, including an explicit reset', async () => {
  const src = read('static/shared/v2-adapter.js');
  const ctx = {apiPut: async (_, body) => body, apiPost: async (_, body) => body};
  vm.runInNewContext(src.slice(src.indexOf('function handlerAlasSettingsUpdate'),src.indexOf('function handlerAlasConfigAction')), ctx);
  const save = body => ctx.handlerAlasSettingsUpdate({body});
  assert.deepEqual(Object.keys(await save({baseUrl:'http://alas:22267'})), ['base_url']);
  assert.equal((await save({password:' x '})).password, ' x ');
  assert.equal((await save({password:''})).password, '');
});

test('both ALAS entry points use the same local controls without embedding upstream HTML', () => {
  const pages = JSON.parse(read('server/internal/web/pages.json'));
  for (const name of ['alas','mirror']) {
    assert.ok(pages.scripts[name+'.html'].some(asset=>asset.includes('alas-native.js')));
    for (const src of [read('static/pages/'+name+'.html'), read('static/shared/'+name+'-page.js'),read('static/shared/v2-adapter.js')]) {
      assert.equal(/\/alas\/(embed|setup|runtime-package)|alasTokenInput|alas-float-frame/.test(src),false);
    }
  }
  const src = read('static/shared/alas-native.js');
  assert.doesNotMatch(src,/innerHTML|eval\(/);
  assert.match(src,/\/api\/alas\/logs/);
  assert.match(src,/\/api\/alas\/config-fields/);
});

// Verify the same messages are used for probes, saves and opening an instance.
test('ALAS distinguishes unexpected forms and disconnections from login failures', () => {
  const window = {ScrcpyGateI18n:{t:s => s}, addEventListener() {}};
  vm.runInNewContext(read('static/shared/alas-native.js'), {window, document:{getElementById() {}}});
  const message = window.ScrcpyGateAlas.connectionMessage;
  assert.equal(message('password_required'), '需要 WebUI 密码');
  assert.equal(message('password_invalid'), 'WebUI 密码错误');
  assert.equal(message('protocol_error'), 'ALAS 协议异常');
  assert.equal(message('unreachable'), '服务不可达');
  assert.equal(message('password'), '');
});

// The browser queues the close event, so a new instance may already own the dialog.
test('a delayed close event cannot tear down a reopened ALAS instance', () => {
  const src = read('static/shared/alas-page.js');
  let closed = 0;
  const dialog = {open:true, addEventListener(type, fn) { this[type] = fn; }};
  const window = {ScrcpyGateAlas:{close() { closed++; }}};
  vm.runInNewContext(src.slice(src.indexOf("$('alasTasks').addEventListener('close'"), src.indexOf('function filterConflictUsers')), {$:() => dialog, window});
  dialog.close();
  assert.equal(closed, 0);
  dialog.open = false;
  dialog.close();
  assert.equal(closed, 1);
});

// An upstream login failure needs an administrator, while a network outage should retry.
test('ALAS retries transport failures but pauses logs on rejected WebUI credentials', () => {
  const src = read('static/shared/alas-native.js');
  const view = {query:{config:'password'}, stream:{}, delay:1500};
  let retries = 0;
  const ctx = {current:view, URL, URLSearchParams, location:new URL('https://gateway.test/alas'),
    WebSocket:class {}, tr:text => text, setTimeout() { retries++; }};
  vm.runInNewContext(src.slice(src.indexOf('function follow('), src.indexOf('function fieldRow(')), ctx);
  ctx.follow(view);
  view.socket.onclose({code:4502});
  assert.equal(retries, 0);
  assert.equal(view.socket, null);
  ctx.follow(view);
  view.socket.onclose({code:1006});
  assert.equal(retries, 1);
});
