(function () {
  'use strict';
  var api = window.ScrcpyGateApi;
  var english = String((window.ScrcpyGateConfig || {}).locale || '').toLowerCase().startsWith('en');
  function t(zh, en) { return english ? en : zh; }
  if (english) {
    document.documentElement.lang = 'en';
    document.querySelectorAll('[data-en]').forEach(function (node) { node.textContent = node.getAttribute('data-en'); });
    document.title = 'Notifications - ScrcpyGate';
    document.querySelectorAll('.sidebar-group-label').forEach(function (node) {
      node.textContent = ({ '工作台': 'Workspace', '资源管理': 'Resources', '系统': 'System' })[node.textContent] || node.textContent;
    });
    var labels = {
      '仪表盘': 'Dashboard', '概览统计': 'Overview', '设备管理': 'Devices', '投屏与状态': 'Mirroring and status',
      '用户与权限': 'Users and access', '角色与到期': 'Roles and expiry', '投屏管理': 'Mirror settings',
      '菜单与控件': 'Menus and controls', 'ALAS 管理': 'ALAS', '配置与绑定': 'Profiles and bindings',
      '画质与传输': 'Video quality', '分辨率与码率': 'Resolution and bitrate', '安全机制': 'Security',
      '登录防护': 'Login protection', '日志审计': 'Audit logs', '记录与追踪': 'Events and traces',
      '返回投屏工作台': 'Back to workbench', '前往画面与控制': 'View and control',
      '首页': 'Home', '管理后台': 'Administration', '退出登录': 'Sign out'
    };
    document.querySelectorAll('.admin-rail .menu-text b, .admin-rail .menu-text small, .breadcrumb a, .menu-item span').forEach(function (node) {
      node.textContent = labels[node.textContent] || node.textContent;
    });
    document.getElementById('push-url').placeholder = 'https://example.com/notify';
    document.getElementById('push-token').placeholder = 'Leave blank to keep the saved token';
    var refresh = document.getElementById('push-deliveries-refresh');
    refresh.setAttribute('aria-label', 'Refresh delivery records');
    refresh.title = 'Refresh delivery records';
  }
  var form = document.getElementById('push-form');
  var status = document.getElementById('push-status');
  var badge = document.getElementById('push-badge');
  function el(id) { return document.getElementById(id); }
  function channel() { return form.querySelector('[name=channel]:checked').value; }
  var template = el('push-template'), saved = {}, dirty = false, ready = false, busy = false;
  var alasDirty = false, savedAlasName = '', savedAlasField = '';
  window.addEventListener('beforeunload', function(event){
    if(!dirty && !alasDirty) return;
    event.preventDefault();
    event.returnValue = '';
  });
  var defaults = { user_id: '{qq}', title: '{title}', content: '{message}', event: '{event}' };
  var qqInput = el('push-test-qq');
  qqInput.placeholder = t('测试收件 QQ', 'Test QQ number');
  qqInput.setAttribute('aria-label', qqInput.placeholder);
  function result(id, text, tone) {
    el(id).textContent = text;
    el(id).dataset.tone = tone || '';
  }
  function errorText(err) {
    var detail = err && err.detail;
    var code = detail && detail.payload && detail.payload.detail || detail;
    var map = {
      invalid_notification_url: t('请检查接口地址和端口。','Check the endpoint and port.'),
      invalid_notification_headers: t('请求头最多 8 项，值必须为字符串。','Use up to 8 headers with string values.'),
      invalid_notification_template: t('请检查模板格式和长度。','Check template format and length.'),
      'ALAS recipient field is missing': t('模板中没有此收件人字段。','Recipient field not found in template.'),
      'ALAS template cannot be read': t('无法读取 ALAS 模板。','Cannot read the ALAS template.')
    };
    return map[code] || (api.errorMessage && api.errorMessage(err)) || err.message || t('请求失败','Request failed');
  }
  function refreshDeliveries() {
    return api.configured('push.deliveries').then(function (result) {
      var list = document.getElementById('push-deliveries');
      list.replaceChildren();
      (result.items || []).forEach(function (item) {
        var row = document.createElement('li');
        var who = document.createElement('span');
        var detail = document.createElement('small');
        var state = document.createElement('span');
        var names = { device_offline: t('设备离线', 'Device offline'), account_expiring: t('即将到期', 'Expiring'), account_expired: t('已到期', 'Expired') };
        var states = { sent: t('已发送', 'Sent'), pending: t('待重试', 'Retrying'), failed: t('失败', 'Failed'), skipped: t('已跳过', 'Skipped') };
        who.textContent = item.username || '';
        if (item.state === 'pending' && item.attempts && item.next_attempt_at) {
          detail.dataset.retry = t('重试时间 ','Retry at ') + new Date(item.next_attempt_at * 1000).toLocaleString();
        }
        detail.textContent = (names[item.event] || item.event) + ' · ' + new Date(Number(item.created_at) * 1000).toLocaleString() + (item.attempts > 1 ? ' · ' + item.attempts + t(' 次尝试',' attempts') : '') + (detail.dataset.retry ? ' · ' + detail.dataset.retry : '');
        state.className = 'push-delivery-state';
        state.dataset.state = item.state || '';
        state.textContent = states[item.state] || item.state || '';
        row.append(who, detail, state);
        list.appendChild(row);
      });
      if (!list.children.length) {
        var empty = document.createElement('li');
        empty.textContent = t('暂无投递记录', 'No delivery records');
        list.appendChild(empty);
      }
    });
  }
  function updateTest() {
    var sample = (saved.samples || {})[el('test-event').value] || {title:'ScrcpyGate', message:'Test notification'};
    el('preview-title').textContent = sample.title;
    el('preview-message').textContent = sample.message;
    el('push-test').disabled = busy || dirty || !saved.configured;
    if (!dirty && saved.configured && saved.uses_qq === false) {
      return result('test-result',t('模板缺少 {qq}，测试 QQ 无效。实际收件人由 Webhook 决定。','No {qq} in template. The webhook determines the recipient instead of the test QQ.'),'error');
    }
    result('test-result', dirty ? t('先保存更改，再发送测试。','Save your changes to test them.') :
      saved.configured ? t('仅发送给测试 QQ，不触发自动推送。','Only the test recipient will be notified.') :
      t('保存渠道后即可测试，无需启用自动推送。','Save a channel to test it. Automatic alerts can stay off.'));
  }
  function sync() {
    var custom = channel() === 'custom', same = saved.configured && saved.provider === channel();
    el('push-change').hidden = !saved.configured || same;
    el('method-field').hidden = !custom;
    el('push-template-field').hidden = !custom;
    el('token-field').hidden = custom;
    el('push-clear-token').parentElement.hidden = !same || !saved.token_set;
    el('push-clear-headers').parentElement.hidden = !same || !saved.headers_set;
    el('push-token').placeholder = same && saved.token_set ? t('已配置，留空保留','Saved · leave blank to keep') : t('可选','Optional');
    el('headers-state').textContent = same && saved.headers_set ? t('已配置，留空保留','Saved · leave blank to keep') : t('可选','Optional');
    el('body-label').textContent = el('push-method').value === 'GET' ? t('查询参数','Query parameters') : t('消息模板','Message template');
    el('body-state').textContent = same && saved.template_custom ? t('已自定义，留空保留','Custom · leave blank to keep') : t('默认模板可直接使用','Default available');
    el('push-url').placeholder = same ? saved.endpoint_host + t(' · 留空保留',' · leave blank to keep') : custom ? 'https://example.com/notify' : 'http://napcat:3000';
    el('push-url-note').textContent = custom ? t('公网接口须使用 HTTPS，内网主机需加入允许列表。','Use HTTPS for public URLs. Allowlist private hosts first.') :
      t('填写 OneBot HTTP 服务地址，自动追加 /send_msg。','Enter the OneBot HTTP base URL. /send_msg is appended automatically.');
    updateTest();
  }
  var drafts = {}, activeChannel, savedFields;
  function formValues() {
    return Array.from(form.querySelectorAll('input,select,textarea'),function(input){
      return input.type==='checkbox'||input.type==='radio' ? input.checked : input.value;
    });
  }
  function channelHasEdits() {
    return formValues().some(function(value,index){return value!==savedFields[index];}) ||
      Object.keys(drafts).some(function(key){
        return key!==activeChannel && Object.values(drafts[key]).some(Boolean);
      });
  }
  function apply(data) {
    drafts = {};
    activeChannel = data.provider || 'custom';
    saved = data;
    form.reset();
    form.querySelector('[value="'+(data.provider === 'gocqhttp' ? 'gocqhttp' : 'custom')+'"]').checked = true;
    el('push-method').value = data.method || 'POST';
    el('push-enabled').checked = !!data.enabled;
    template.value = data.configured && data.template_custom !== false ? '' : JSON.stringify(defaults,null,2);
    template.placeholder = t('留空保留已保存的模板','Leave blank to keep the saved template');
    form.querySelectorAll('[name=event]').forEach(function(box){box.checked=(data.events || []).includes(box.value);});
    badge.dataset.enabled = String(!!data.enabled);
    badge.textContent = data.enabled ? t('已启用','Enabled') : data.configured ? t('已停用','Disabled') : t('未配置','Not configured');
    el('variables').replaceChildren();
    (data.variables || []).forEach(function(key){
      var button = document.createElement('button');
      button.type = 'button';
      button.textContent = '{'+key+'}';
      button.onclick = function(){
        template.focus();
        template.setRangeText(button.textContent,template.selectionStart,template.selectionEnd,'end');
        template.dispatchEvent(new Event('input',{bubbles:true}));
      };
      el('variables').appendChild(button);
    });
    ready = true;
    savedFields = formValues();
    dirty = false;
    sync();
  }
  function lockForm(lock) {
    Array.from(form.elements).forEach(function(node){node.disabled=lock;});
  }
  function message(text,tone) { result('push-status',text,tone); }
  function changed(e) {
    if (e.target.name === 'channel') {
      var previous = drafts[activeChannel] = {}, next = drafts[channel()] || {};
      ['push-url','push-token','push-headers','push-clear-token','push-clear-headers'].forEach(function(id){
        var input = el(id), prop = input.type === 'checkbox' ? 'checked' : 'value';
        previous[id] = input[prop];
        input[prop] = next[id] || (prop === 'checked' ? false : '');
      });
      activeChannel = channel();
    }
    dirty = channelHasEdits();
    message(dirty ? t('有未保存的更改','Unsaved changes') : '');
    sync();
  }
  form.addEventListener('input',changed);
  el('default-body').onclick=function(){
    template.value=JSON.stringify(defaults,null,2);
    template.dispatchEvent(new Event('input',{bubbles:true}));
  };
  function objectField(node) {
    if (!node.value.trim()) return null;
    try {
      var value=JSON.parse(node.value);
      if (!value || Array.isArray(value) || typeof value !== 'object' || !Object.keys(value).length) throw new Error();
      return value;
    } catch (_) {
      node.closest('details').open=true;
      node.focus();
      throw new Error(t('请填写非空 JSON 对象，或留空保留原值。','Enter a non-empty JSON object or leave blank to keep.'));
    }
  }
  form.onsubmit=function(event){
    event.preventDefault();
    if (!ready || busy) return;
    var custom=channel()==='custom', url=el('push-url').value.trim();
    var events=Array.from(form.querySelectorAll('[name=event]:checked'),function(box){return box.value;});
    var enabled=el('push-enabled').checked;
    if ((!url && !(saved.configured && saved.provider===channel())) || !el('push-url').checkValidity()) {
      el('push-url').focus(); return message(t('请填写有效的接口地址。','Enter a valid endpoint.'),'error');
    }
    if (enabled && !events.length) return message(t('请至少选择一个推送事件。','Select at least one alert.'),'error');
    var headers,body;
    try {
      headers=objectField(el('push-headers')) || {};
      body=custom ? objectField(template) : null;
    } catch(error) {return message(error.message,'error');}
    var clear=[];
    if (!custom && el('push-clear-token').checked) clear.push('token');
    if (el('push-clear-headers').checked) clear.push('headers');
    if ((clear.includes('headers') && Object.keys(headers).length) || (clear.includes('token') && el('push-token').value)) {
      return message(t('请勿同时填写和清除同一项。','Choose either replacement or removal.'),'error');
    }
    busy=true;
    lockForm(true);
    updateTest();
    message(t('正在保存…','Saving…'));
    api.configured('push.save',{body:{
      provider:channel(),url:url,method:custom ? el('push-method').value : 'GET',
      token:custom ? '' : el('push-token').value,headers:headers,clear:clear,template:body,events:events,enabled:enabled
    }}).then(function(data){
      apply(data); message(t('配置已保存。','Settings saved.'),'success');
    }).catch(function(err){message(errorText(err),'error');})
      .finally(function(){busy=false;lockForm(false);updateTest();});
  };
  el('test-event').onchange=updateTest;
  el('test-form').onsubmit=function(e){
    e.preventDefault();
    if (busy || dirty || !saved.configured) return;
    var qq=qqInput.value.trim();
    if (saved.uses_qq === false && !window.confirm(t('测试 QQ 不会生效，仍向已保存的 Webhook 发送？','Test QQ will be ignored. Send to the saved webhook anyway?'))) return;
    if (!/^[0-9]{5,15}$/.test(qq)) return result('test-result',t('请输入有效的测试 QQ 号。','Enter a valid test QQ number.'),'error');
    busy=true;lockForm(true);
    el('push-test').disabled=qqInput.disabled=el('test-event').disabled=true;
    result('test-result',t('正在发送…','Sending…'));
    api.configured('push.test',{body:{qq:qq,event:el('test-event').value}})
      .then(function(){result('test-result',t('接口已接受请求，请在 QQ 确认收件。','Request accepted. Check QQ for delivery.'),'success');})
      .catch(function(err){result('test-result',errorText(err),'error');})
      .finally(function(){busy=false;lockForm(false);el('push-test').disabled=qqInput.disabled=el('test-event').disabled=false;});
  };
  var refreshButton=el('push-deliveries-refresh');
  refreshButton.onclick=function(){
    refreshButton.disabled=true;
    refreshDeliveries().catch(function(err){el('push-deliveries').textContent=errorText(err);})
      .finally(function(){refreshButton.disabled=false;});
  };
  var source=el('push-alas-source'), field=el('push-alas-field'), saveAlas=el('push-alas-save');
  function syncAlas(){
    field.parentElement.hidden=!source.value;
    alasDirty=source.value!==savedAlasName || field.value.trim()!==savedAlasField;
    saveAlas.disabled=source.disabled || !alasDirty;
  }
  function changeAlas(){
    syncAlas();
    result('alas-result',alasDirty?t('ALAS 模板尚未保存','Unsaved ALAS template'):'');
  }
  source.onchange=field.oninput=changeAlas;
  source.disabled=field.disabled=saveAlas.disabled=true;
  syncAlas();
  Promise.all([api.configured('push.alasTemplate'),api.configured('push.alasConfigs')]).then(function(values){
    var current=values[0].config_name || '';
    var names=(values[1].configs || []).slice();
    if (current && !names.includes(current)) names.unshift(current);
    names.forEach(function(name){source.add(new Option(name,name));});
    source.value=current;
    field.value=savedAlasField=values[0].recipient_field || 'data.user_id';
    savedAlasName=current;
    source.disabled=field.disabled=saveAlas.disabled=false;
    syncAlas();
    if (!names.length) result('alas-result',t('暂无配置，请先在 ALAS 管理中添加。','Add a profile in ALAS first.'));
  }).catch(function(err){result('alas-result',errorText(err),'error');});
  el('push-alas-form').onsubmit=function(e){
    e.preventDefault();
    if (saveAlas.disabled) return;
    source.disabled=field.disabled=saveAlas.disabled=true;
    api.configured('push.alasTemplate.save',{body:{config_name:source.value,recipient_field:field.value.trim()}})
      .then(function(){
      savedAlasName=source.value;
      savedAlasField=field.value.trim();
      result('alas-result',t('ALAS 模板已保存。','ALAS template saved.'),'success');})
      .catch(function(err){result('alas-result',errorText(err),'error');})
      .finally(function(){source.disabled=field.disabled=false;syncAlas();});
  };
  lockForm(true);
  api.configured('push.config').then(function(data){apply(data);lockForm(false);message('');})
    .catch(function(err){message(errorText(err),'error');});
  refreshButton.click();
  if (window.lucide) window.lucide.createIcons();
})();
