/* The console and single device share one ALAS overview, not one poll per tile. */
(function (global) {
  'use strict';

  const labels = {running:'运行中', stopped:'已停止', idle:'空闲', waiting:'等待中',
    error:'异常', disconnected:'连接中断', disabled:'已禁用', unknown:'未检查', starting:'启动中', stopping:'停止中'};

  function create({tr, open, removed, username}) {
    const panel = document.getElementById('mg-alas');
    const list = document.getElementById('mg-alas-list');
    const count = document.getElementById('mg-alas-count');
    const summary = document.getElementById('mg-alas-summary');
    const linked = document.getElementById('view-linked');
    let active = false, timer = null, pending = null, generation = 0, lastAttempt = 0;
    // null: hidden; empty string: admin overview; otherwise a single public device ID.
    let scope = null, selected = '', names = new Set();
    const order = global.ScrcpyGateMirrorOrder.create({host:list, tr, scope:() => {
      const user = username();
      return user && scope !== null ? JSON.stringify([user, 'alas', scope]) : '';
    }});

    function select(name) {
      selected = name;
      for (const row of list.children) {
        if (name && row.dataset.orderId === name) row.firstElementChild.setAttribute('aria-current', 'true');
        else row.firstElementChild.removeAttribute('aria-current');
      }
    }

    function clear() {
      names.clear();
      linked.hidden = true;
      list.replaceChildren();
      order.sync();
      count.textContent = '';
      notice('');
      if (selected) removed();
    }

    function allowed(name, device) {
      return scope !== null && device === scope && names.has(name);
    }

    list.addEventListener('click', event => {
      const button = event.target.closest('button.mg-alas-item');
      if (button && list.contains(button)) open(button.parentElement.dataset.orderId, scope);
    });

    function notice(text, compact = false) {
      summary.textContent = text;
      summary.hidden = !text;
      summary.classList.toggle('is-visually-hidden', compact);
    }

    function span(parent, name, text) {
      const el = document.createElement('span');
      el.className = 'mg-alas-' + name;
      el.textContent = text;
      parent.append(el);
      return el;
    }

    function card(item, holder) {
      const state = Object.hasOwn(labels, item.status) ? item.status : 'unknown';
      const checked = Number(item.checked_at);
      const time = checked > 0 ? new Date(checked * 1000).toLocaleTimeString() : '—';
      const stale = state !== 'disabled' && state !== 'unknown' && !(checked >= Date.now() / 1000 - 90);
      const failed = !stale && state !== 'disabled' && (item.ok === false || !!item.error || state === 'error');
      const task = !failed && !stale && ['running', 'starting', 'stopping', 'waiting'].includes(state) && item.task;
      const label = tr(failed ? (state === 'error' ? labels.error : '检查失败') : stale ? '未知' : labels[state]);
      let row = holder.firstElementChild;
      if (!row) {
        row = document.createElement('button');
        row.type = 'button';
        row.className = 'mg-alas-item';
        const icon = document.createElement('i');
        icon.dataset.lucide = 'bot';
        icon.setAttribute('aria-hidden', 'true');
        span(row, 'icon', '').append(icon);
        for (const field of ['name', 'state', 'task', 'time']) span(row, field, '');
        holder.setAttribute('role', 'listitem');
        holder.append(row);
      }
      holder.dataset.orderId = item.config;
      row.dataset.tone = failed ? 'error' : stale ? 'pending' : state === 'running' ? 'running' :
        ['unknown', 'starting', 'stopping', 'waiting'].includes(state) ? 'pending' : 'muted';
      row.querySelector('.mg-alas-name').textContent = item.config;
      row.querySelector('.mg-alas-state').textContent = label;
      row.querySelector('.mg-alas-task').textContent = task || tr('无任务');
      row.querySelector('.mg-alas-time').textContent = tr('最近检查') + ' ' + time;
      row.title = [item.config, label, task, time, !stale && item.error].filter(Boolean).join(' · ');
      return row;
    }

    function render(data) {
      const items = (data.config_statuses || []).filter(item => item && item.config);
      names = new Set(items.map(item => item.config));
      linked.hidden = !names.size;
      const rows = order.sort(items, item => item.config).map((item, index) => {
        if (!list.children[index]) list.append(document.createElement('div'));
        return card(item, list.children[index]);
      });
      while (list.children.length > items.length) list.lastElementChild.remove();
      order.sync();
      if (selected && !names.has(selected)) removed();
      select(selected);
      const running = rows.filter(row => row.dataset.tone === 'running').length;
      const error = data.error || items.some(item => item.ok === false || item.error);
      count.textContent = String(rows.length);
      if (global.lucide && list.querySelector('i[data-lucide]')) global.lucide.createIcons({root:list});
      notice(error ? tr('部分状态不可用，请重试') : !rows.length ? tr('暂无 ALAS 配置') :
        tr('{0} 个配置 · {1} 个运行中').replace('{0}', rows.length).replace('{1}', running), !!rows.length && !error);
      return !error;
    }

    // Reuse the selected device's existing reads. Unchecked profiles are not assumed stopped.
    function assigned(device, configs, status) {
      if (!device || device !== scope) return;
      panel.hidden = !configs.length;
      render({config_statuses:configs.map(config => config === status?.config ? status : {config})});
    }

    function refresh(force) {
      if (!active || document.hidden) return Promise.resolve(true);
      if (pending) return pending;
      if (force !== true && Date.now() - lastAttempt < 5000) return Promise.resolve(true);
      lastAttempt = Date.now();
      const ticket = generation;
      notice(tr('检查中'), !!list.children.length);
      pending = global.ScrcpyGateApi.configured('alas.grid.status', {cache:false, runtime:force === true}).then(data => {
        if (ticket !== generation) return false;
        if (!data || data.enabled === false || data.settings?.workbench_alas_visible === false) {
          clear();
          panel.hidden = true;
          return false;
        }
        panel.hidden = false;
        return render(data);
      }).catch(() => {
        if (ticket !== generation) return false;
        clear();
        notice(tr('状态获取失败，请重试'));
        return false;
      }).finally(() => { if (ticket === generation) pending = null; });
      return pending;
    }

    function sync(device, pageHidden) {
      if (scope !== device) {
        scope = device;
        panel.hidden = device !== '';
        clear();
      }
      const next = device === '' && !pageHidden && !document.hidden;
      if (next === active) return;
      generation++;
      active = next;
      pending = null;
      clearInterval(timer);
      if (active) {
        refresh(true);
        timer = setInterval(refresh, 30000);
      }
    }
    function link() {
      const name = selected || list.firstElementChild?.dataset.orderId;
      if (name && allowed(name, scope)) open(name, scope, true);
    }
    return {sync, refresh, assigned, select, allowed, link};
  }
  global.ScrcpyGateMirrorInstances = {create};
})(window);
