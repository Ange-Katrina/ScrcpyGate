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
  for (const page of ['login','site','mirror-admin','push','security']) {
    assert.ok(!scripts[page+'.html'].some(s => s.includes('v2-adapter.js')), page);
  }
});

// Run the same dispatcher and snapshot adapter as the workbench without opening a browser.
function workbenchClient(notify = () => {}) {
  const window = {ScrcpyGateConfig:{endpoints}};
  const document = {addEventListener() {}};
  window.dispatchEvent = notify;
  const ctx = {window, document, CustomEvent:class {
    constructor(type, options) { this.type = type; this.detail = options.detail; }
  }};
  for (const name of ['api','session','v2-adapter']) {
    vm.runInNewContext(fs.readFileSync(require.resolve('../static/shared/'+name+'.js'),'utf8'),ctx);
  }
  window.ScrcpyGateSession.current = () => ({roleKey:'admin'});
  return window.ScrcpyGateApi;
}

// A failed read must never multiply requests or bypass the permission-scoped snapshot.
test('devices keep one snapshot per refresh, including network failures', async () => {
  const api = workbenchClient(), calls = [];
  let error;
  api.request = async path => {
    calls.push(path);
    if (error) throw error;
    return {user:{role:'admin'}, devices:[{id:'dev_a',name:'Phone',can_view:true}],
      admin_devices:[{id:'a',public_id:'dev_a'}], admin_sessions:[], alas_assignments:[]};
  };
  const first = await api.configured('devices.list');
  assert.equal(first.items[0].internalId, 'a');
  for (error of [{code:'TIMEOUT'}, {code:'NETWORK_ERROR'}, {detail:{status:404}}, {detail:{status:405}}]) {
    await assert.rejects(api.configured('devices.list'), reason => reason === error);
  }
  error = {detail:{status:429}};
  const last = await api.configured('devices.list');
  assert.equal(last.stale, true);
  assert.equal(last.items[0].id, 'dev_a');
  assert.deepEqual(calls, Array(6).fill('/api/workbench/snapshot'));
});

// The picture controls must still initialize when local recording UI is simplified.
test('every workbench drawer retains its own event backdrop', () => {
  const html = fs.readFileSync(require.resolve('../static/pages/mirror.html'), 'utf8');
  for (const id of ['vp','ap','up','tl']) {
    assert.ok(html.includes('id="'+id+'-panel"'));
    assert.ok(html.includes('id="'+id+'-backdrop"'), id);
  }
});

// Repeated device reads must not force live ALAS discovery or reset the grid timer.
test('ALAS availability is announced initially and only when it changes', async () => {
  const events = [];
  const api = workbenchClient(e => {
    if (e.type === 'scrcpygate:workbench-alas-availability') events.push(e.detail.enabled);
  });
  for (const enabled of [false, false, true, true, false]) {
    api.request = async () => ({user:{role:'user'}, devices:[], alas_enabled:enabled});
    await api.configured('devices.list', {force:true});
  }
  assert.deepEqual(events, [false,true,false]);
});

test('only a change of workbench role invalidates the current role scope', async () => {
  const roles = [];
  const api = workbenchClient(event => {
    if (event.type === 'scrcpygate:workbench-role') roles.push(event.detail.role);
  });
  for (const role of ['admin','admin','user','user','admin']) {
    api.request = async () => ({user:{role}, devices:[], alas_enabled:true});
    await api.configured('devices.list', {force:true});
  }
  assert.deepEqual(roles, ['user','admin']);
});

// Permissions and expiry are managed by the administrator.
test('the workbench offers no unsupported permission or renewal action', () => {
  const api = workbenchClient();
  for (const name of ['permissions.request','devices.permission.request','account.renewal.request','users.renewal.request']) {
    assert.equal(api.isConfigured(name), false, name);
  }
  const html = fs.readFileSync(require.resolve('../static/pages/mirror.html'), 'utf8');
  assert.doesNotMatch(html, /noperm-apply|expired-renew/);
});

// A single catalog response contains presets and the effective viewer policy.
test('quality uses one request per read or save, including administrator sessions', async () => {
  const api = workbenchClient(), calls = [];
  api.request = async (path, opts) => {
    calls.push([path,opts.method]);
    return {defaults:{profile:'balanced'}, effective:{profile:'balanced'}, max_session_minutes:90,
      preset_catalog:[{id:'balanced',display_name:'720p',width:1280,height:720,fps:30,bitrate_mbps:3,builtin:true}]};
  };
  assert.equal((await api.configured('quality.config')).presets.items[0].id, 'balanced');
  const result = await api.configured('quality.admin.update', {body:{sessionLimitH:90}});
  assert.equal(result.config.sessionLimitH, '90');
  assert.deepEqual(calls, [['/api/video/preferences','GET'],['/api/admin/video','PUT']]);
});

// Security actions use the same path interpolation as the other direct endpoints.
test('security actions are available without the workbench adapter', async () => {
  const api = client();
  assert.deepEqual(await api.configured('access.records'), ['/api/admin/access/records','GET']);
  assert.deepEqual(await api.configured('access.export'), ['/api/admin/access/export','POST']);
  assert.deepEqual(await api.configured('access.settings.update'), ['/api/admin/settings','PUT']);
  const params = {ip:'2001:db8::1'};
  assert.deepEqual(await api.configured('ban.lift',{params}), ['/api/admin/ip-bans/2001%3Adb8%3A%3A1','DELETE']);
});

// Removed tabs must not leave a section labelled by an element that no longer exists.
test('dashboard and security panels point to live section labels', () => {
  for (const page of ['admin','security','logs']) {
    const html = fs.readFileSync(require.resolve('../static/pages/'+page+'.html'),'utf8');
    for (const [,names] of html.matchAll(/aria-labelledby="([^"]+)"/g)) {
      for (const id of names.split(/\s+/)) assert.ok(html.includes('id="'+id+'"'), page+' '+id);
    }
  }
});

// Log exports must preserve CSV quoting and treat user-controlled formulas as text.
test('access, runtime and audit CSV share escaping without the V2 adapter', () => {
  const csv = client().toCsv(['account','path'], [{account:'  =1+1',path:'/a,"b"'}]);
  assert.equal(csv, '\ufeffaccount,path\r\n\'  =1+1,"/a,""b"""');
});

// Common stop controls stay visible while one advanced disclosure preserves mode-specific settings.
test('quality stop policies expose applicable timers and open the encoder cleanup field', () => {
  const html = fs.readFileSync(require.resolve('../static/pages/quality.html'),'utf8');
  const quality = fs.readFileSync(require.resolve('../static/shared/quality-page.js'),'utf8');
  const runtime = fs.readFileSync(require.resolve('../static/shared/runtime-settings.js'),'utf8');
  const i18n = fs.readFileSync(require.resolve('../static/shared/i18n.js'),'utf8');
  const session = html.slice(html.indexOf('id="seg-panel-session"'), html.indexOf('id="seg-panel-runtime"'));
  assert.equal((session.match(/<details\b/g) || []).length, 1);
  assert.match(session, /id="stop-policy-main"/);
  assert.match(session, /data-open-transport-settings="MIRROR_VIEWER_DISCONNECT_GRACE"/);
  const main = session.slice(session.indexOf('id="stop-policy-main"'), session.indexOf('<details'));
  for (const name of ['control_idle_minutes','viewer_focus_timeout_seconds','viewer_warning_seconds']) {
    assert.ok(main.includes('id="' + name + '"'), name);
    assert.equal(session.split('id="' + name + '"').length, 2);
  }
  const toggle = quality.match(/function syncFocusRows\(\) \{[\s\S]*?\n      \}/)[0];
  // Exercise the policy toggle with lightweight DOM nodes to verify both modes.
  function policyState(enabled) {
    const nodes = new Map();
    const context = {
      current: {viewer_focus_enabled:enabled},
      tr: value => value,
      $: id => {
        if (!nodes.has(id)) nodes.set(id, {hidden:false,open:false,textContent:''});
        return nodes.get(id);
      }
    };
    vm.runInNewContext(toggle+'\nsyncFocusRows()', context);
    return nodes;
  }
  const focused = policyState(true), independent = policyState(false);
  assert.equal(focused.get('stop-policy-advanced').open, false);
  assert.equal(focused.get('row-viewer_focus_timeout_seconds').hidden, false);
  assert.equal(focused.get('row-viewer_focus_grace_seconds').hidden, false);
  assert.equal(focused.get('stop-policy-independent').hidden, true);
  assert.equal(independent.get('stop-policy-advanced').open, true);
  assert.equal(independent.get('row-viewer_focus_timeout_seconds').hidden, true);
  assert.equal(independent.get('stop-policy-independent').hidden, false);
  assert.match(runtime, /selectGroup\('transport'\);\s*if \(field\) reveal\(\$\(field\)\)/);
  for (const copy of ['自动释放空闲控制权、停止无人观看的编码，并在到期前提醒','常用停止策略','更多停止策略',
    '最后一名观看者离开后停止编码设置','离开页面后停止观看','焦点模式下，页面停止倒计时在失焦宽限期结束后开始。']) {
    assert.ok(i18n.includes("'"+copy+"':"), copy);
  }
});
