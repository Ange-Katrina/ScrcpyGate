/* Sidebar presentation only: never rearrange the device or stream models. */
(function (global) {
  'use strict';

  function create(options) {
    var host = options.host;
    var fallback = new Map();
    var scope = '', drag = null, frame = 0;

    function storageKey() {
      var value = options.scope();
      return value ? 'scrcpygate:mirror-order:v1:' + value : '';
    }

    function sort(items, keyFn) {
      var result = items.slice(), key = storageKey();
      if (!key) return result;
      var saved = fallback.get(key);
      if (!saved) {
        try { saved = JSON.parse(global.localStorage.getItem(key)); }
        catch (error) { return result; }
      }
      if (!Array.isArray(saved) || !saved.every(function (id) { return typeof id === 'string'; })) return result;
      var rank = new Map();
      saved.forEach(function (id, index) { rank.set(id, index); });
      function position(item) {
        var id = String(keyFn(item));
        return rank.has(id) ? rank.get(id) : saved.length;
      }
      // Stable sort leaves new entries in the caller's order after known entries.
      return result.sort(function (a, b) { return position(a) - position(b); });
    }

    function items() { return host.querySelectorAll('[data-device-id], [data-order-id]'); }

    function ids() {
      return Array.from(items(), function (item) { return item.dataset.orderId || item.dataset.deviceId || ''; });
    }

    function move(row, index, keyboard) {
      var target = host.children[index], from = Array.prototype.indexOf.call(host.children, row);
      if (!target || from < 0 || target === row || storageKey() !== scope) return;
      host.insertBefore(row, index < from ? target : target.nextSibling);
      if (scope) {
        var order = ids();
        try {
          global.localStorage.setItem(scope, JSON.stringify(order));
          fallback.delete(scope);
        } catch (error) { fallback.set(scope, order); }
      }
      row.lastElementChild.focus({ preventScroll: true });
      if (keyboard) row.scrollIntoView({ block: 'nearest' });
    }

    function clearMarker() {
      if (drag.marker) drag.marker.classList.remove('mirror-order-before', 'mirror-order-after');
    }

    function cancel() {
      if (!drag) return;
      global.cancelAnimationFrame(frame);
      frame = 0;
      clearMarker();
      drag.row.classList.remove('mirror-order-dragging');
      if (host.hasPointerCapture(drag.pointer)) host.releasePointerCapture(drag.pointer);
      drag = null;
    }

    function destination() {
      var rows = host.children;
      for (var i = 0; i < rows.length - 1; i++) {
        if (drag.y < rows[i].getBoundingClientRect().bottom) return i;
      }
      return rows.length - 1;
    }

    function preview() {
      frame = 0;
      var box = host.getBoundingClientRect(), edge = Math.min(32, box.height / 4);
      var before = host.scrollTop;
      if (drag.y < box.top + edge) host.scrollTop -= 7;
      else if (drag.y > box.bottom - edge) host.scrollTop += 7;
      if (host.scrollTop !== before) frame = global.requestAnimationFrame(preview);

      var index = destination(), marker = host.children[index];
      if (marker === drag.marker) return;
      clearMarker();
      drag.marker = marker;
      if (marker && marker !== drag.row) {
        marker.classList.add(index < drag.from ? 'mirror-order-before' : 'mirror-order-after');
      }
    }

    function handle(event) {
      var button = event.target.closest('.mirror-order-handle');
      return button && !button.disabled ? button : null;
    }

    host.addEventListener('keydown', function (event) {
      var button = handle(event);
      if (!button || (event.key !== 'ArrowUp' && event.key !== 'ArrowDown')) return;
      event.preventDefault();
      event.stopPropagation();
      var row = button.parentNode, from = Array.prototype.indexOf.call(host.children, row);
      if (!drag) move(row, from + (event.key === 'ArrowUp' ? -1 : 1), true);
    });

    host.addEventListener('pointerdown', function (event) {
      var button = handle(event);
      if (!button || drag || event.button !== 0 || !event.isPrimary || storageKey() !== scope) return;
      event.preventDefault();
      // Capture on the stable list, not on an anchor or a card that a poll may replace.
      try { host.setPointerCapture(event.pointerId); } catch (_) { return; }
      button.focus({ preventScroll: true });
      drag = {
        pointer: event.pointerId, row: button.parentNode, from: Array.prototype.indexOf.call(host.children, button.parentNode),
        start: event.clientY, order: JSON.stringify(ids()), active: false
      };
    });

    host.addEventListener('pointermove', function (event) {
      if (!drag || drag.pointer !== event.pointerId) return;
      drag.y = event.clientY;
      if (!drag.active && Math.abs(drag.y - drag.start) < 4) return;
      drag.active = true;
      drag.row.classList.add('mirror-order-dragging');
      if (!frame) frame = global.requestAnimationFrame(preview);
    });

    host.addEventListener('pointerup', function (event) {
      if (!drag || drag.pointer !== event.pointerId) return;
      drag.y = event.clientY;
      var row = drag.row, index = drag.active ? destination() : -1;
      cancel();
      if (index >= 0) move(row, index, false);
    });
    function abortPointer(event) {
      if (drag && event.pointerId === drag.pointer) cancel();
    }
    host.addEventListener('pointercancel', abortPointer);
    host.addEventListener('lostpointercapture', abortPointer);
    global.addEventListener('blur', cancel);
    global.addEventListener('keydown', function (event) {
      if (!drag || event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
      cancel();
    }, true);

    function sync() {
      var next = storageKey(), order = ids();
      if (drag && (next !== scope || drag.row.parentNode !== host || drag.order !== JSON.stringify(order))) cancel();
      scope = next;
      var disabled = !scope || order.length < 2 || order.includes('') || new Set(order).size !== order.length;
      var label = options.tr('拖动排序，或使用上下方向键调整顺序');
      items().forEach(function (item) {
        // The native ALAS button is already wrapped. Keep grips outside role=button.
        var row = item;
        if (item.classList.contains('device-card')) {
          if (item.parentNode === host) {
            row = document.createElement('div');
            host.insertBefore(row, item);
            row.appendChild(item);
          } else row = item.parentNode;
        }
        row.classList.add('mirror-order-row');
        var button = row.lastElementChild;
        if (!button || !button.classList.contains('mirror-order-handle')) {
          button = document.createElement('button');
          button.type = 'button';
          button.className = 'mirror-order-handle';
          button.setAttribute('aria-keyshortcuts', 'ArrowUp ArrowDown');
          row.appendChild(button);
        }
        var name = row.querySelector('.dev-name, .mg-alas-name');
        button.disabled = disabled;
        button.title = label;
        button.setAttribute('aria-label', name ? name.textContent + ' · ' + label : label);
      });
    }

    return Object.freeze({ sort: sort, sync: sync });
  }

  global.ScrcpyGateMirrorOrder = Object.freeze({ create: create });
}(window));
