const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

// Read exactly the browser scripts shipped by the Go server.
function read(file) { return fs.readFileSync(file, 'utf8'); }

test('ALAS uses the WebUI password only when entered, including an explicit reset', async () => {
  const src = read('static/shared/alas-api.js');
  const ctx = {apiPut: async (_, body) => body, apiPost: async (_, body) => body};
  vm.runInNewContext(src.slice(src.indexOf('function handlerAlasSettingsUpdate'),src.indexOf('function handlerAlasConfigAction')), ctx);
  const save = body => ctx.handlerAlasSettingsUpdate({body});
  assert.deepEqual(Object.keys(await save({baseUrl:'http://alas:22267'})), ['base_url']);
  assert.equal((await save({password:' x '})).password, ' x ');
  assert.equal((await save({password:''})).password, '');
  const menus = await save({hiddenTasks:[], hiddenWebUIMenus:['Update']});
  assert.deepEqual(menus.hidden_tasks, []);
  assert.deepEqual(menus.hidden_webui_menus, ['Update']);
});

test('both ALAS entry points use the same local controls without embedding upstream HTML', () => {
  const pages = JSON.parse(read('server/internal/web/pages.json'));
  for (const name of ['alas','mirror']) {
    assert.ok(pages.scripts[name+'.html'].some(asset=>asset.includes('alas-native.js')));
    for (const src of [read('static/pages/'+name+'.html'), read('static/shared/'+name+'-page.js'),read('static/shared/alas-api.js')]) {
      assert.equal(/\/alas\/(embed|setup|runtime-package)|alasTokenInput|alas-float-frame/.test(src),false);
    }
  }
  const src = read('static/shared/alas-native.js');
  assert.doesNotMatch(src,/innerHTML|eval\(/);
  assert.doesNotMatch(src,/\/api\/alas\/logs|new WebSocket/);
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

// The isolated, full WebUI is a separate administrator action on both pages.
test('only administrators get a link to the native ALAS WebUI', () => {
  for (const page of ['alas', 'mirror']) {
    const html = read('static/pages/'+page+'.html');
    assert.match(html, /href="\/api\/admin\/alas\/webui\/" target="_blank" rel="noopener noreferrer" hidden/);
  }
  assert.match(read('static/shared/mirror-page.js'), /'ap-webui'\).hidden\s*=\s*!mirrorIsAdmin\(\)/);
});

// The management payload already includes the public device grants for the editor.
test('one ALAS request covers assigned and unassigned configurations', async () => {
  const requests = [];
  const ctx = {
    state:{}, userStatusOf:()=>'active', dateStr:String, fmtTs:String, deviceConnection:d=>({online:d.adb_state==='device'}),
    dashboardAlasEntry:s=>({code:s.status}), settingBoolean:Boolean,
    apiRequest: async path => {
      requests.push(path);
      return {settings:{enabled:true,hidden_tasks:['Main'],hidden_webui_menus:['Remote']}, users:[{username:'guest',device_ids:['A']}], devices:[{device_id:'A',adb_state:'device'}],
        assignments:[{username:'guest',config_name:'Demo',device_id:'A',can_run:true}],
        status:{config_statuses:[{config:'Other',status:'idle'}],remote_configs:['Other','Demo']}};
    }
  };
  const src = read('static/shared/alas-api.js');
  vm.runInNewContext(src.slice(src.indexOf('function alasConnState('),src.indexOf('function handlerAlasOverview')), ctx);
  const result = await ctx.adaptAlasOverview({refresh:true});
  assert.deepEqual(requests,['/api/admin/alas']);
  assert.deepEqual(result.users[0].deviceIds,['A']);
  assert.equal(result.devices[0].online,true);
  assert.equal(result.configs.length,2);
  assert.equal(result.configs[1].state,'idle');
  assert.equal(result.relations[0].run,true);
  assert.deepEqual(result.hiddenTasks,['Main']);
  assert.deepEqual(result.hiddenWebUIMenus,['Remote']);
});

// API modules must be installed before the adapter on every page that calls them.
test('admin and workbench pages load only the adapters their actions use', () => {
  const {scripts} = JSON.parse(read('server/internal/web/pages.json'));
  for (const [page,assets] of Object.entries(scripts)) {
    const main = assets.findIndex(s=>s.includes('v2-adapter.js'));
    if (main < 0) continue;
    const needs = {
      'mirror-transport':['mirror'],
      'alas-api':['admin','devices','mirror','users','alas'],
      'users-api':['devices','users']
    };
    for (const [file, pages] of Object.entries(needs)) {
      const index = assets.findIndex(s=>s.includes('/'+file+'.js'));
      assert.equal(index >= 0 && index < main,pages.includes(page.split('.')[0]),page+' '+file);
    }
  }
});

test('inline ALAS isolates dialog grants and ignores late replies after switch, denial or close', async () => {
  const node = () => ({
    children:[], setAttribute() {}, append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.textContent = ''; this.children = items; }
  });
  const inline = node(), dialog = node(), calls = [];
  const document = {createElement:node, getElementById:id => id === 'alasNative' ? dialog : inline};
  const window = {ScrcpyGateI18n:{t:s => s}, addEventListener() {}, ScrcpyGateApi:{
    request(path, {query}) { return new Promise((resolve, reject) => calls.push({path, query, resolve, reject})); }
  }};
  vm.runInNewContext(read('static/shared/alas-native.js'), {window, document});
  const editor = window.ScrcpyGateAlas;
  const page = {tasks:[], task:'Main', fields:[{name:'value'}], can_edit:false};
  const denied = {detail:{status:403}};
  editor.open('Admin');
  editor.openInline('A', 'dev_A');
  const oldRefresh = inline.children[0].children[1];
  editor.openInline('B', 'dev_B');
  oldRefresh.onclick();
  assert.equal(calls.length, 3);
  assert.equal(calls[2].path, '/api/alas/config-fields');
  assert.equal(calls[2].query.device_id, 'dev_B');
  assert.equal(calls[2].query.config, 'B');
  calls[0].resolve(page);
  calls[1].reject(denied);
  calls[2].resolve(page);
  await new Promise(setImmediate);
  assert.equal(inline.children[1].children.length, 1);
  editor.refreshInline();
  editor.refreshInline();
  calls[4].reject(denied);
  calls[3].resolve(page);
  await new Promise(setImmediate);
  assert.equal(inline.textContent, '没有访问权限');
  assert.equal(inline.children.length, 0);
  editor.openInline('C', 'dev_C');
  editor.closeInline();
  calls[5].reject(denied);
  await new Promise(setImmediate);
  assert.equal(inline.textContent, '');
  assert.equal(inline.children.length, 0);
  assert.equal(dialog.children[1].children.length, 1);
});
