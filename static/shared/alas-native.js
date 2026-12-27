/* The browser only receives normalized fields and plain text from ScrcpyGate. */
(function () {
  'use strict';
  const root = document.getElementById('alasNative');
  const tr = text => window.ScrcpyGateI18n.t(text);
  let current;

  // Never interpret labels, options, configuration values or logs as HTML.
  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  // Invalidate pending reads, reconnect timers and event handlers before switching devices.
  function close() {
    if (!current) return;
    clearTimeout(current.timer);
    if (current.socket) current.socket.close();
    current = null;
    root.replaceChildren();
  }

  // Every reconnect starts a fresh authorized session. Never retry a write.
  function follow(view) {
    const url = new URL('/api/alas/logs', location.href);
    url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    url.search = new URLSearchParams(view.query);
    const ws = view.socket = new WebSocket(url);
    let first = true;
    ws.onopen = () => {
      if (current === view) view.stream.textContent = tr('实时日志');
    };
    ws.onmessage = event => {
      if (current !== view) return;
      const log = view.log;
      const bottom = first || log.scrollHeight - log.scrollTop - log.clientHeight < 24;
      log.textContent = ((first ? '' : log.textContent) + event.data).slice(-131072);
      if (bottom) log.scrollTop = log.scrollHeight;
      first = false;
      view.delay = 1500;
    };
    ws.onclose = event => {
      if (current !== view) return;
      if (event.code === 1008) {
        close();
        root.textContent = tr('访问权限已变更，请重新打开');
        return;
      }
      if (event.code === 4502) {
        view.socket = null;
        view.stream.textContent = tr('日志已暂停，修正 ALAS 连接后请刷新');
        return;
      }
      view.stream.textContent = tr('日志连接已断开，正在重连…');
      view.timer = setTimeout(() => follow(view), view.delay);
      view.delay = Math.min(view.delay * 2, 30000);
    };
  }

  // Preserve native option types. A select's DOM value is always a string.
  function fieldRow(view, page, field) {
    const row = element('div', null, 'alas-native-row');
    const label = element('label', field.title || field.name);
    label.title = field.name;
    const input = element(field.type === 'select' || field.type === 'textarea' ? field.type : 'input');
    input.name = field.name;
    input.autocomplete = 'off';
    if (field.type === 'select') {
      field.options.forEach((o, i) => input.add(new Option(o.label, String(i), false, o.selected)));
      input.selectedIndex = field.options.findIndex(o => o.value === field.value);
    } else if (field.type === 'checkbox') {
      input.type = 'checkbox';
      input.checked = !!field.value;
    } else {
      input.value = field.value == null ? '' : String(field.value);
    }
    input.disabled = !page.can_edit || page.status === 'running' || !!field.disabled;
    label.append(input);
    row.append(label);
    if (input.disabled) return row;
    const save = element('button', tr('保存'));
    save.disabled = true;
    // Allow one outstanding change so refreshing a revision cannot discard another edit.
    input.oninput = () => {
      const value = field.type === 'select' ? field.options[input.selectedIndex].value :
        field.type === 'checkbox' ? input.checked : input.value;
      save.disabled = String(value) === String(field.value);
      for (const other of view.fields.children) {
        if (other !== row) other.inert = !save.disabled;
      }
      view.task.disabled = !save.disabled;
      save.onclick = () => load(view, {revision:page.revision, changes:{[field.name]:value}});
    };
    row.append(save);
    return row;
  }

  // Only display known gateway states, never the upstream response.
  function connectionMessage(state) {
    switch (state) {
      case 'password_required': return tr('需要 WebUI 密码');
      case 'password_invalid': return tr('WebUI 密码错误');
      case 'protocol_error': return tr('ALAS 协议异常');
      case 'unreachable': return tr('服务不可达');
      default: return '';
    }
  }

  // A successful PUT already contains ALAS's independently read-back values.
  async function load(view, change) {
    view.fields.disabled = view.task.disabled = true;
    view.notice.textContent = tr(change ? '保存中…' : '加载中…');
    const query = {...view.query};
    if (view.task.value) query.task = view.task.value;
    try {
      const page = await window.ScrcpyGateApi.request('/api/alas/config-fields', {
        query, method:change ? 'PUT' : 'GET', body:change, cache:false, coalesce:false, timeout:22000
      });
      if (view !== current) return;
      // A successful read lets a paused stream resume with the updated WebUI credential.
      if (!view.socket) follow(view);
      view.task.replaceChildren(...page.tasks.map(t => new Option(t.label, t.id)));
      view.task.value = page.task;
      const top = change ? view.fields.scrollTop : 0;
      view.fields.replaceChildren(...page.fields.map(field => fieldRow(view, page, field)));
      view.fields.scrollTop = top;
      view.fields.disabled = view.task.disabled = false;
      view.notice.textContent = tr(!page.can_edit ? '只读' : page.status === 'running' ? '运行中，停止后可编辑' :
        change ? '已保存并回读' : '每次保存一项');
    } catch (error) {
      if (view !== current) return;
      const status = error.detail && error.detail.status;
      if (status === 401 || status === 403) {
        close();
        root.textContent = tr('没有访问权限');
        return;
      }
      view.task.disabled = false;
      view.notice.textContent = connectionMessage(error.detail?.payload?.detail) ||
        tr(status === 409 ? '配置已变化或正在运行，请刷新' :
          status === 502 && !change ? 'ALAS 连接失败，请联系管理员' : '操作失败，请刷新后核对配置');
    }
  }

  // The existing management dialog and workbench window share a single scoped view.
  function open(config, device) {
    close();
    const view = current = {
      query:device ? {config, device_id:device} : {config},
      task:element('select'), fields:element('fieldset'), notice:element('span'),
      log:element('pre'), stream:element('strong',tr('实时日志')), delay:1500
    };
    const toolbar = element('div', null, 'alas-native-bar');
    const refresh = element('button', tr('刷新'));
    refresh.onclick = () => load(view);
    view.notice.setAttribute('role', 'status');
    view.task.setAttribute('aria-label', tr('选择任务'));
    view.task.onchange = () => load(view);
    view.fields.setAttribute('aria-label', tr('ALAS 配置'));
    for (const node of [view.fields,view.task,view.log]) node.setAttribute('data-i18n-skip','');
    view.log.tabIndex = 0;
    toolbar.append(view.task, refresh, view.notice);
    root.replaceChildren(toolbar, view.fields, view.stream, view.log);
    load(view);
    follow(view);
  }

  window.addEventListener('pagehide', close);
  window.ScrcpyGateAlas = {open, close, connectionMessage, refresh:() => { if (current) load(current); }};
})();
