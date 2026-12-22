/* One runtime form per page. Only quality has device overrides and group navigation. */
(function () {
  'use strict';
  var form = document.getElementById('runtime-form');
  if (!form) return;
  var area = form.dataset.runtimeArea;
  var video = area === 'quality';
  var url = '/api/admin/video/runtime';
  var api = window.ScrcpyGateApi;
  var config = null, scope = '', dirty = false, busy = false;
  var group = new URLSearchParams(location.search).get('group') || 'encoder';
  var labels = {
    encoder: ['视频编码', 'Video encoder', '下次投屏生效，设备上限仍受全局和硬件限制。', 'Applies to new streams. Global and hardware limits still apply.'],
    transport: ['传输与连接', 'Transport and connections', '新设置不打断当前投屏。队列软限制须小于容量。', 'Changes leave active streams running. Keep the queue soft limit below capacity.'],
    adb: ['ADB 与设备探测', 'ADB and discovery', '下次检测生效。转屏兼容模式需要重新投屏。', 'Applies on the next check. Restart capture for rotation changes.'],
    sessions: ['会话策略', 'Session policy', '有效期和数量上限用于新登录。已有会话保留原到期时间，续期受最长时限约束。', 'These limits apply to new logins. Existing sessions keep their expiry and absolute renewal limit.'],
    login: ['登录页', 'Login page', '刷新登录页后生效。公告公开可见，请勿填写敏感信息。', 'Reload the login page to see changes. Notices are public. Keep sensitive information out.'],
    logs: ['日志与记录', 'Logs and history', '应用日志设置立即生效。观看记录保留天数在下次清理时生效。', 'Application logging changes immediately. Watch history retention applies on the next cleanup.']
  };
  var icons = {encoder: 'video', transport: 'route', adb: 'smartphone'};
  function $(id) { return document.getElementById('runtime-' + id); }
  function text(zh, en) { return document.documentElement.lang.indexOf('en') === 0 ? en : zh; }
  function turnLabel(value) {
    if (value === 'off') return text('关闭', 'Off');
    if (value === 'tls') return text('仅 TLS 443', 'TLS 443 only');
    return text('自动（UDP 3478 / 443、TLS 443）', 'Auto (UDP 3478 / 443, TLS 443)');
  }
  function display(value) {
    return typeof value === 'boolean' ? (value ? text('开启', 'On') : text('关闭', 'Off')) : String(value);
  }
  function el(tag, className, content) {
    var element = document.createElement(tag);
    if (className) element.className = className;
    if (content !== undefined) element.textContent = content;
    return element;
  }
  if (!video) {
    form.innerHTML = '<fieldset id="runtime-inputs" disabled><div id="runtime-fields"></div></fieldset>' +
      '<div class="runtime-actions"><span role="status" id="runtime-message"></span>' +
      '<button type="button" class="q-btn" id="runtime-refresh">重新加载</button>' +
      '<button type="submit" class="btn-primary" id="runtime-save" disabled>保存设置</button></div>';
  }
  var inputs = $('inputs'), root = $('fields'), message = $('message');
  var refresh = $('refresh'), save = $('save'), devices = $('scope');
  var nav = $('groups'), picker = $('group'), search = $('search');
  var translations = [];
  function setBusy(value) {
    busy = value;
    inputs.disabled = busy || !config;
    if (devices) devices.disabled = busy;
    refresh.disabled = busy;
    save.disabled = busy || !dirty;
  }
  function changed() {
    var count = root.querySelectorAll('.is-changed').length;
    dirty = count > 0;
    save.disabled = busy || !dirty;
    message.textContent = count ? count + text(' 项待保存', ' unsaved') : '';
    if (nav) nav.querySelectorAll('button').forEach(function (button) {
      button.classList.toggle('has-draft', !!$('section-' + button.dataset.group).querySelector('.is-changed'));
    });
    form.dispatchEvent(new Event('runtimedirty'));
  }
  function filter() {
    var query = search.value.trim().toLowerCase(), visible = false;
    var selected = scope ? 'encoder' : group;
    root.querySelectorAll('section').forEach(function (section) {
      var match = false;
      section.querySelectorAll('.runtime-row').forEach(function (row) {
        row.hidden = !!query && !row.dataset.search.includes(query);
        if (!row.hidden) match = true;
      });
      section.hidden = query ? !match : section.dataset.group !== selected;
      if (!section.hidden) visible = true;
    });
    nav.querySelectorAll('button').forEach(function (button) {
      button.setAttribute('aria-pressed', String(!query && button.dataset.group === selected));
    });
    picker.value = query ? '' : selected;
    $('empty').hidden = visible;
  }
  function selectGroup(name) {
    if (!scope) {
      group = name;
      var page = new URL(location.href);
      if (group === 'encoder') page.searchParams.delete('group');
      else page.searchParams.set('group', group);
      history.replaceState(history.state, '', page);
    }
    search.value = '';
    filter();
  }
  function reveal(input) {
    selectGroup(input.closest('.runtime-section').dataset.group);
    input.focus();
  }
  function addGroup(name, count, section) {
    var button = el('button'), icon = el('i'), caption = el('span');
    icon.setAttribute('data-lucide', icons[name]);
    button.type = 'button';
    button.dataset.group = name;
    button.setAttribute('aria-controls', section.id);
    button.append(icon, caption, el('small', '', count));
    button.onclick = function () { selectGroup(name); };
    nav.appendChild(button);
    var option = new Option('', name);
    picker.add(option);
    translations.push(function () { caption.textContent = option.textContent = text(labels[name][0], labels[name][1]); });
  }
  function addField(section, f) {
    var numeric = f.kind === 'float' || f.kind === 'int';
    var freeText = typeof f.rule === 'number';
    var isMaster = f.name === 'SG_RTC_ENABLED';
    var row = el('div', 'runtime-row'), label = el('label'), source = el('small');
    var input = el(f.name === 'login_notice' ? 'textarea' : numeric || freeText || isMaster ? 'input' : 'select', 'q-input');
    var control = input, state;
    var reset = el('button', 'q-btn');
    var has = Object.prototype.hasOwnProperty.call(config.values, f.name);
    var saved = has ? config.values[f.name] : f.default;
    var custom = has;
    row.dataset.search = [labels[f.group][0], labels[f.group][1], f.name, f.zh, f.en].join(' ').toLowerCase();
    input.id = 'runtime-' + f.name;
    label.htmlFor = input.id;
    label.title = f.name;
    if (isMaster) {
      input.type = 'checkbox';
      input.className = 'sg-switch-input';
      input.setAttribute('role', 'switch');
      control = el('div', 'runtime-switch');
      state = el('span');
      state.setAttribute('aria-hidden', 'true');
      control.append(input, state);
    } else if (freeText) {
      input.maxLength = f.rule;
      input.required = f.name === 'site_title';
      if (f.name === 'login_notice') input.rows = 3;
    } else if (numeric) {
      input.type = 'number';
      input.required = true;
      input.min = f.rule[0];
      input.max = f.rule[1];
      input.step = f.kind === 'int' ? '1' : 'any';
    } else {
      (f.rule || [true, false]).forEach(function (v) { input.add(new Option(display(v), String(v))); });
    }
    function describeSource() {
      if (f.name === 'SG_TURN_TRANSPORT') {
        Array.from(input.options).forEach(function (o) { o.textContent = turnLabel(o.value); });
      }
      var sources = {yaml:'YAML', compose:'Compose', env:'ENV', default:text('默认', 'Default'), global:text('全局', 'Global')};
      var fallback = f.default === '' ? text('空', 'Empty') : display(f.default);
      source.textContent = (custom ? text('已覆盖 · ', 'Override · ') : '') + sources[f.source] + ' ' + fallback +
        (numeric ? '  (' + f.rule.join('–') + ')' : '');
      if (isMaster) {
        if (config.ws_only) {
          state.textContent = text('仅 WebSocket', 'WebSocket only');
          source.textContent = text('部署模式已禁用 WebRTC，保留下次切换模式时使用的设置。', 'WebRTC is disabled by deployment. Your saved preference is retained.');
          return;
        }
        state.textContent = display(input.checked);
        source.textContent += ' · ' + (input.checked
          ? text('按设备设置启用，仅支持 Raw v2。', 'Follows device settings in Raw v2 only.')
          : text('新连接使用普通投屏，保留各设备的选择。', 'New connections use standard streaming. Device preferences are kept.'));
        if (input.checked && config.rtc_helpers_available === false) {
          source.textContent += text(' 缺少 WebRTC 组件，将使用普通投屏。', ' WebRTC helpers are missing. Standard streaming will be used.');
        }
      } else if (f.name === 'SG_TURN_TRANSPORT') {
        source.textContent += ' · ' + (config.turn_configured
          ? text('已填写密钥，未验证连通性。仅公网用户可选中转，局域网保持直连。', 'Keys supplied, connectivity unverified. Relay is optional for public viewers. LAN stays direct.')
          : text('未配置密钥。请在服务器 .env 设置 SG_TURN_KEY_ID 和 SG_TURN_KEY_API_TOKEN 并重建容器。', 'Set SG_TURN_KEY_ID and SG_TURN_KEY_API_TOKEN in the server .env and recreate the container.'));
      } else if (f.name === 'SG_RTC_LAN_IP') {
        input.placeholder = '192.168.1.10';
        source.textContent += ' · ' + text('Docker 桥接时填宿主机内网地址，直连可留空。', 'For Docker bridge, enter the host LAN address. Optional on a direct connection.');
      } else if (f.name === 'SG_RTC_PUBLIC_HOST') {
        input.placeholder = 'rtc.example.com';
        source.textContent += ' · ' + text('填直达网关的 IPv4 或域名，不带协议和端口。仅内网使用可留空。', 'Direct IPv4 or DNS name without scheme or port. Leave blank for LAN only.');
      } else if (f.name === 'SG_RTC_PUBLIC_PORT') {
        source.textContent += ' · ' + text('公网端口映射到网关 UDP ', 'Forward this external port to gateway UDP ') + config.rtc_udp_port +
          text('。默认跟随网关监听端口。保存后新连接生效，不修改路由器。', '. Defaults to the gateway port. Applies to new connections. Router settings are unchanged.');
      } else if (f.name === 'SCRCPY_SERVER_VERSION') {
        source.textContent += ' · ' + text('下次启动投屏时生效。WebRTC 固定使用 5.1。', 'Applies to the next capture. WebRTC always uses 5.1.');
      } else if (f.name === 'webrtc' && f.global_enabled === false) {
        source.textContent += ' · ' + text('全局开关已关闭，此选择暂不生效。', 'The master switch is off. This preference is inactive.');
      }
    }
    function equals(value) {
      if (isMaster) return input.checked === value;
      return numeric ? input.value !== '' && Number(input.value) === value : input.value === String(value);
    }
    function setValue(value) {
      if (isMaster) input.checked = value;
      else input.value = String(value);
    }
    function mark(override) {
      custom = override;
      reset.disabled = !custom;
      row.classList.toggle('is-changed', custom !== has || (custom && !equals(saved)));
      input.dataset.custom = custom ? '1' : '0';
      describeSource();
    }
    setValue(saved);
    mark(has);
    if (isMaster && config.ws_only) {
      input.disabled = reset.disabled = true;
      input.hidden = true;
    }
    input.oninput = function () { mark(has || !equals(f.default)); changed(); };
    reset.type = 'button';
    reset.onclick = function () { setValue(f.default); mark(false); changed(); input.focus(); };
    translations.push(function () {
      label.textContent = text(f.zh, f.en);
      label.appendChild(source);
      reset.textContent = text('继承', 'Inherit');
      reset.setAttribute('aria-label', text(f.zh, f.en) + ' · ' + reset.textContent);
      if (f.kind === 'bool' && !isMaster) Array.from(input.options).forEach(function (option) {
        option.textContent = display(option.value === 'true');
      });
      describeSource();
    });
    row.append(label, control, reset);
    section.appendChild(row);
  }
  function diagnostics(pairs) {
    var host = $('diagnostics');
    if (!host) return;
    if (!pairs.length) { host.replaceChildren(); return; }
    var details = el('details', 'panel admin-disclosure runtime-diagnostics');
    var summary = el('summary'), body = el('div'), context = el('p');
    details.open = !!host.querySelector('details[open]');
    translations.push(function () {
      summary.textContent = text('部署诊断 · 只读', 'Deployment diagnostics · Read only');
      context.textContent = window.isSecureContext && window.crypto && window.crypto.subtle
        ? text('当前浏览器支持本机验证', 'Browser verification available')
        : text('当前浏览器无法验证，请使用 HTTPS 或 localhost', 'Verification requires HTTPS or localhost');
    });
    body.appendChild(context);
    pairs.forEach(function (pair) { body.appendChild(el('p', '', pair.join(' · '))); });
    details.append(summary, body);
    host.replaceChildren(details);
  }
  function localize() {
    translations.forEach(function (update) { update(); });
    if (dirty && !busy) changed();
  }
  function render(data, nextScope) {
    // Never pass a full snapshot from an older server to a partial form.
    if (!data || data.area !== area) {
      var error = new Error(text('设置版本不匹配，请更新服务并刷新页面', 'Settings version mismatch. Update the server and reload this page.'));
      error.code = 'RUNTIME_VERSION_MISMATCH';
      throw error;
    }
    scope = nextScope;
    config = data;
    translations = [];
    root.replaceChildren();
    if (video) {
      if (data.devices) {
        devices.replaceChildren(new Option('', ''));
        data.devices.forEach(function (d) { devices.add(new Option(d.name + ' · ' + d.id, d.id)); });
        devices.value = scope;
      }
      nav.replaceChildren();
      picker.replaceChildren(new Option('', ''));
      picker.options[0].disabled = true;
      translations.push(function () {
        devices.options[0].textContent = text('全局设置', 'Global settings');
        picker.options[0].textContent = text('搜索结果', 'Search results');
      });
    }
    Object.keys(labels).forEach(function (name) {
      var fields = data.fields.filter(function (field) { return field.group === name; });
      if (!fields.length) return;
      var section = el('section', video ? 'panel runtime-section' : 'runtime-section');
      section.id = 'runtime-section-' + name;
      section.dataset.group = name;
      var title = el(video ? 'h3' : 'h2'), hint = el('p'), words = labels[name];
      translations.push(function () {
        title.textContent = text(words[0], words[1]);
        hint.textContent = text(words[2], words[3]);
        if (scope) hint.textContent += text(' 全局上限 ', ' Global ceiling ') + data.ceiling + ' Mbps';
      });
      if (video) addGroup(name, fields.length, section);
      section.append(title, hint);
      fields.forEach(function (f) { addField(section, f); });
      root.appendChild(section);
    });
    if (video) {
      var empty = el('div', 'panel');
      empty.id = 'runtime-empty';
      empty.setAttribute('role', 'status');
      translations.push(function () { empty.textContent = text('没有匹配的设置，请更换关键词。', 'No matching settings. Try another name.'); });
      root.appendChild(empty);
      $('nav').hidden = nav.childElementCount < 2;
      if (!scope && !Array.from(nav.children).some(function (b) { return b.dataset.group === group; })) group = 'encoder';
      if (scope) search.value = '';
      filter();
      if (window.lucide) window.lucide.createIcons();
    }
    diagnostics(data.diagnostics || []);
    changed();
    localize();
  }
  function showError(error) {
    if (error.code === 'RUNTIME_VERSION_MISMATCH') {
      message.textContent = error.message;
      return;
    }
    message.textContent = error.detail && error.detail.status === 409
      ? text('配置已更改，请重新加载', 'Settings changed. Reload to continue.')
      : api.errorMessage(error);
  }
  function load(next, preferredGroup) {
    if (busy) return false;
    if (dirty && !window.confirm(text('放弃未保存的修改？', 'Discard unsaved changes?'))) {
      if (devices) devices.value = scope;
      return false;
    }
    setBusy(true);
    message.textContent = text('加载中…', 'Loading…');
    api.request(url, {query: {area: area, device_id: next}, force: true}).then(function (data) {
      render(data, next);
      if (preferredGroup) selectGroup(preferredGroup);
    }).catch(function (error) {
      if (devices) devices.value = scope;
      showError(error);
    }).finally(function () { setBusy(false); });
    return true;
  }
  if (video) {
    devices.onchange = function () { load(this.value); };
    picker.onchange = function () { selectGroup(this.value); };
    search.oninput = filter;
    search.onkeydown = function (event) { if (event.key === 'Enter') event.preventDefault(); };
    form.addEventListener('invalid', function (event) {
      if (event.target === inputs.querySelector('.runtime-row :invalid')) reveal(event.target);
    }, true);
  }
  refresh.onclick = function () { load(scope); };
  form.onsubmit = function (event) {
    event.preventDefault();
    if (!dirty || busy || !config) return;
    var values = {};
    config.fields.forEach(function (f) {
      var input = $(f.name);
      if (input.dataset.custom === '1') {
        if (f.kind === 'bool') values[f.name] = input.type === 'checkbox' ? input.checked : input.value === 'true';
        else values[f.name] = f.kind === 'str' ? input.value : Number(input.value);
      }
    });
    if (video && !scope) {
      var lan = $('SG_RTC_LAN_IP'), address = $('SG_RTC_PUBLIC_HOST');
      function validIPv4(value) {
        var bytes = value.split('.');
        return bytes.length === 4 && bytes.every(function (part) { return /^(0|[1-9][0-9]{0,2})$/.test(part) && Number(part) < 256; }) &&
          Number(bytes[0]) > 0 && Number(bytes[0]) < 224 && bytes[0] !== '127' && !(bytes[0] === '169' && bytes[1] === '254');
      }
      if (lan && lan.value && !validIPv4(lan.value)) {
        message.textContent = text('请填写有效的网关内网 IPv4 地址。', 'Enter a valid gateway LAN IPv4 address.');
        reveal(lan);
        return;
      }
      if (address && address.value && !validIPv4(address.value)) {
        var parts = address.value.split('.');
        if (parts.length < 2 || /^[0-9]+$/.test(parts[parts.length - 1]) ||
            !parts.every(function (s) { return /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i.test(s); })) {
          message.textContent = text('请填写 IPv4 或域名，去掉协议、端口和路径。', 'Enter an IPv4 address or DNS name without a scheme, port or path.');
          reveal(address);
          return;
        }
      }
      var soft = $('VIDEO_QUEUE_SOFT_LIMIT'), capacity = $('VIDEO_QUEUE_MAXSIZE');
      if (Number(soft.value) >= Number(capacity.value)) {
        message.textContent = text('队列软限制必须小于容量', 'Soft limit must be less than capacity');
        reveal(soft);
        return;
      }
    }
    setBusy(true);
    message.textContent = text('保存中…', 'Saving…');
    api.request(url, {method: 'PUT', query: {area: area, device_id: scope},
      body: {values: values, revision: config.revision}}).then(function (data) {
      render(data, scope);
      message.textContent = text('设置已保存', 'Settings saved');
      form.dispatchEvent(new Event('runtimesaved'));
    }).catch(showError).finally(function () { setBusy(false); });
  };
  window.addEventListener('beforeunload', function (event) {
    if (!dirty) return;
    event.preventDefault();
    event.returnValue = '';
  });
  if (window.ScrcpyGateI18n) window.ScrcpyGateI18n.on(localize);
  window.ScrcpyGateRuntimeSettings = {
    openTransport: function () {
      if (!video || busy) return false;
      if (!config || scope) return load('', 'transport');
      selectGroup('transport');
      return true;
    },
    ensureLoaded: function () { if (!config && !busy) load(''); },
    isDirty: function () { return dirty; }
  };
  if (area === 'site') load('');
})();
