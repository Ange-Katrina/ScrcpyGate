/* The console and single device share one ALAS overview, not one poll per tile. */
(function (global) {
  'use strict';

  const labels = {running:'运行中', stopped:'已停止', idle:'空闲', waiting:'等待中',
    error:'异常', disconnected:'连接中断', disabled:'已禁用', unknown:'未检查', starting:'启动中', stopping:'停止中'};

  function create({tr}) {
    const panel = document.getElementById('mg-alas');
    const list = document.getElementById('mg-alas-list');
    const count = document.getElementById('mg-alas-count');
    const summary = document.getElementById('mg-alas-summary');
    let active = false, timer = null, pending = null, generation = 0, lastAttempt = 0;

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

    function card(item) {
      const state = Object.hasOwn(labels, item.status) ? item.status : 'unknown';
      const checked = Number(item.checked_at);
      const time = checked > 0 ? new Date(checked * 1000).toLocaleTimeString() : '—';
      const stale = state !== 'disabled' && state !== 'unknown' && !(checked >= Date.now() / 1000 - 90);
      const failed = !stale && state !== 'disabled' && (item.ok === false || !!item.error || state === 'error');
      const task = !failed && !stale && ['running', 'starting', 'stopping', 'waiting'].includes(state) && item.task;
      const label = tr(failed ? (state === 'error' ? labels.error : '检查失败') : stale ? '未知' : labels[state]);
      const row = document.createElement('div');
      row.className = 'mg-alas-item';
      row.tabIndex = 0;
      row.setAttribute('role', 'listitem');
      row.dataset.tone = failed ? 'error' : stale ? 'pending' : state === 'running' ? 'running' :
        ['unknown', 'starting', 'stopping', 'waiting'].includes(state) ? 'pending' : 'muted';
      const icon = document.createElement('i');
      icon.dataset.lucide = 'bot';
      icon.setAttribute('aria-hidden', 'true');
      span(row, 'icon', '').append(icon);
      span(row, 'name', item.config);
      span(row, 'state', label);
      span(row, 'task', task || tr('无任务'));
      span(row, 'time', tr('最近检查') + ' ' + time);
      row.title = [item.config, label, task, time, !stale && item.error].filter(Boolean).join(' · ');
      return row;
    }

    function render(data) {
      const items = (data.config_statuses || []).filter(item => item && item.config);
      const rows = items.map(card);
      const running = rows.filter(row => row.dataset.tone === 'running').length;
      const error = data.error || items.some(item => item.ok === false || item.error);
      const focused = list.contains(document.activeElement) && document.activeElement.querySelector('.mg-alas-name')?.textContent;
      list.replaceChildren(...rows);
      count.textContent = String(rows.length);
      if (focused) rows.find(row => row.querySelector('.mg-alas-name').textContent === focused)?.focus({preventScroll:true});
      if (global.lucide) global.lucide.createIcons();
      notice(error ? tr('部分状态不可用，请重试') : !rows.length ? tr('暂无 ALAS 配置') :
        tr('{0} 个配置 · {1} 个运行中').replace('{0}', rows.length).replace('{1}', running), !!rows.length && !error);
      return !error;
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
        return render(data);
      }).catch(() => {
        if (ticket !== generation) return false;
        list.replaceChildren();
        count.textContent = '';
        notice(tr('状态获取失败，请重试'));
        return false;
      }).finally(() => { if (ticket === generation) pending = null; });
      return pending;
    }

    function sync(allowed, pageHidden) {
      panel.hidden = !allowed;
      const next = allowed && !pageHidden && !document.hidden;
      if (!allowed) {
        list.replaceChildren();
        count.textContent = '';
        notice('');
      }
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
    return {sync, refresh};
  }
  global.ScrcpyGateMirrorInstances = {create};
})(window);
