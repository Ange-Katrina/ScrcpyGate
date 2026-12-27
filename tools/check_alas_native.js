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
