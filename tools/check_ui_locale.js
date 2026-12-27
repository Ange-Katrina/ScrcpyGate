// Run with node --test tools/check_ui_locale.js.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require.resolve('../static/shared/i18n.js'), 'utf8');

function boot(serverLocale, initialStorage) {
  const storage = new Map(Object.entries(initialStorage || {}));
  // The DOM takes a snapshot; a listener added inside the change event
  // first participates in the next dispatch, not in the one running now.
  const listeners = [];
  const select = {
    value: '', options: [{value:'zh-CN'}, {value:'en'}],
    addEventListener(name, fn) { if (name==='change') listeners.push(fn); },
    change() { for (const fn of listeners.slice()) fn(); }
  };
  const document = Object.assign(new EventTarget(), {
    readyState: 'loading',
    documentElement: {},
    querySelector: () => select,
    querySelectorAll: () => [select],
    getElementById: () => null,
    createElement: () => ({}),
    head: {appendChild() {}},
    cookie: ''
  });
  const window = {};
  vm.runInNewContext(source, {window, document, localStorage: {
    getItem: key => storage.get(key) || null,
    setItem: (key,value) => storage.set(key,value)
  }});
  // The server injects its configuration after the early language script.
  window.ScrcpyGateConfig = {locale: serverLocale};
  document.dispatchEvent(new Event('DOMContentLoaded'));
  return {i18n:window.ScrcpyGateI18n, document, select, storage};
}

test('first visit uses the server-resolved locale without pinning it', () => {
  const {i18n, document, select, storage} = boot('en-US');
  assert.equal(i18n.getLang(), 'en-US');
  assert.equal(document.documentElement.lang, 'en-US');
  assert.equal(select.value, 'en');
  assert.equal(storage.size, 0);
  assert.equal(document.cookie, '');
});

test('legacy local preference is honored, recent shared preference wins over it', () => {
  const legacy = boot('zh-CN', {'scrcpygate-lang':'en'});
  assert.equal(legacy.i18n.getLang(),'en-US');
  assert.match(legacy.document.cookie,/^scrcpygate_locale=en-US;/);
  const shared = boot('en-US', {'scrcpygate-lang':'en-US','scrcpygate:locale':'zh-CN'});
  assert.equal(shared.i18n.getLang(),'zh-CN');
  assert.equal(shared.document.documentElement.lang,'zh-CN');
});

test('each language change emits once and persists the same locale as ALAS', () => {
  const {i18n, document, select, storage} = boot('zh-CN');
  const events = [];
  i18n.on(value => events.push(value));
  for(const value of ['en','zh-CN','en','zh-CN','en']) {
    select.value = value;
    select.change();
  }
  assert.deepEqual(events, ['en-US','zh-CN','en-US','zh-CN','en-US']);
  assert.equal(storage.get('scrcpygate:locale'), 'en-US');
  assert.match(document.cookie, /^scrcpygate_locale=en-US;/);
});

// Keep the action implied by each ADB state visible in both locales.
test('device status distinguishes network failure from a pending authorization', () => {
  const adapter = fs.readFileSync(require.resolve('../static/shared/v2-adapter.js'), 'utf8');
  const code = adapter.slice(adapter.indexOf('function deviceConnection('), adapter.indexOf('function lockUsername('));
  const connection = vm.runInNewContext(code + 'deviceConnection');
  const {i18n} = boot('en-US');
  for (const [adb_state, status, label] of [
    ['network_unreachable', 'offline', 'Network unreachable'],
    ['unauthorized', 'check-fail', 'Waiting for device authorization']
  ]) {
    const result = connection({adb_state});
    assert.equal(result.status, status);
    assert.equal(i18n.t(result.connectionLabel), label);
  }
});

// Keep the collection default and empty state clear when the access panel switches locale.
test('access detail labels explain opt-in collection in English', () => {
  const {i18n} = boot('en-US');
  assert.equal(i18n.t('访问明细'), 'Access records');
  assert.equal(i18n.t('没有访问明细'), 'No access records');
  assert.equal(i18n.t('访问明细默认关闭。开启后保存脱敏后的请求记录。'), 'Access logging is off by default. Turn it on to save redacted request records.');
});
