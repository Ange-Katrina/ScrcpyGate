/* The browser only receives normalized fields from ScrcpyGate. */
(function () {
  'use strict';
  const dialog = {root:document.getElementById('alasNative')};
  const inline = {root:document.getElementById('alas-inline-native')};
  const tr = text => window.ScrcpyGateI18n.t(text);
  let authInvalid = false;

  // Never interpret labels, options, or configuration values as HTML.
  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  // Invalidate pending reads and event handlers before switching devices.
  function close(editor) {
    editor.current = null;
    editor.root?.replaceChildren();
  }

  function closeAll() {
    close(dialog);
    close(inline);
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
    const {editor} = view;
    if (view !== editor.current || view.saving) return;
    const request = ++view.sequence;
    view.saving = !!change;
    view.fields.disabled = view.task.disabled = true;
    view.notice.textContent = tr(change ? '保存中…' : '加载中…');
    const query = {...view.query};
    if (view.task.value) query.task = view.task.value;
    try {
      const page = await window.ScrcpyGateApi.request('/api/alas/config-fields', {
        query, method:change ? 'PUT' : 'GET', body:change, cache:false, coalesce:false, timeout:22000
      });
      if (view !== editor.current || request !== view.sequence) return;
      view.task.replaceChildren(...page.tasks.map(t => new Option(t.label, t.id)));
      view.task.value = page.task;
      const top = change ? view.fields.scrollTop : 0;
      view.fields.replaceChildren(...page.fields.map(field => fieldRow(view, page, field)));
      view.fields.scrollTop = top;
      view.fields.disabled = view.task.disabled = false;
      view.notice.textContent = tr(!page.can_edit ? '只读' : page.status === 'running' ? '运行中，停止后可编辑' :
        change ? '已保存并回读' : '每次保存一项');
    } catch (error) {
      if (view !== editor.current) return;
      const status = error.detail && error.detail.status;
      if (status === 401 || status === 403) {
        close(editor);
        editor.root.textContent = tr('没有访问权限');
        return;
      }
      if (request !== view.sequence) return;
      view.task.disabled = false;
      view.notice.textContent = connectionMessage(error.detail?.payload?.detail) ||
        tr(status === 409 ? '配置已变化或正在运行，请刷新' :
          status === 502 && !change ? 'ALAS 连接失败，请联系管理员' : '操作失败，请刷新后核对配置');
    } finally {
      if (change) view.saving = false;
    }
  }

  // Keep the dialog and inline workbench independently scoped to their own grants.
  function open(editor, config, device) {
    close(editor);
    if (!editor.root || !config || authInvalid) return;
    const view = editor.current = {
      editor, sequence:0,
      query:device ? {config, device_id:device} : {config},
      task:element('select'), fields:element('fieldset'), notice:element('span')
    };
    const toolbar = element('div', null, 'alas-native-bar');
    const refresh = element('button', tr('刷新'));
    refresh.onclick = () => load(view);
    view.notice.setAttribute('role', 'status');
    view.task.setAttribute('aria-label', tr('选择任务'));
    view.task.onchange = () => load(view);
    view.fields.setAttribute('aria-label', tr('ALAS 配置'));
    for (const node of [view.fields,view.task]) node.setAttribute('data-i18n-skip','');
    toolbar.append(view.task, refresh, view.notice);
    editor.root.replaceChildren(toolbar, view.fields);
    load(view);
  }

  window.addEventListener('pagehide', closeAll);
  document.addEventListener?.('scrcpygate:auth-invalid', () => {
    authInvalid = true;
    closeAll();
  });
  window.ScrcpyGateAlas = {
    connectionMessage,
    open:(config, device) => open(dialog, config, device),
    close:() => close(dialog),
    refresh:() => { if (dialog.current) load(dialog.current); },
    openInline:(config, device) => open(inline, config, device),
    closeInline:() => close(inline),
    refreshInline:() => { if (inline.current) load(inline.current); }
  };
})();
