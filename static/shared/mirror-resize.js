(function () {
  'use strict';

  const MIN = 212, DEFAULT = 248, MAX = 480;

  function create({ app, handle, scope }) {
    if (!app || !handle) return;
    const drawer = window.matchMedia('(max-width:767px), (max-height:500px) and (pointer:coarse)');
    let user, preferred = DEFAULT, shown, drag = null;

    function enabled() {
      return !drawer.matches && !app.matches('.sidebar-collapsed, .is-fullscreen') &&
        !document.fullscreenElement && !document.webkitFullscreenElement;
    }

    // A smaller viewport limits the displayed width, not the saved preference.
    function show(width) {
      const max = Math.max(MIN, Math.min(MAX, Math.floor(window.innerWidth * 0.42)));
      const next = Math.max(MIN, Math.min(max, Math.round(width)));
      handle.setAttribute('aria-valuemax', max);
      if (next !== shown) {
        shown = next;
        app.classList.add('sidebar-resizing');
        app.style.setProperty('--sidebar-open-width', shown + 'px');
        handle.setAttribute('aria-valuenow', shown);
        handle.setAttribute('aria-valuetext', shown + ' px');
      }
      if (!drag && app.classList.contains('sidebar-resizing')) {
        // Flush the final step before restoring the grid's collapse transition.
        void app.offsetWidth;
        app.classList.remove('sidebar-resizing');
      }
    }

    function key() { return 'scrcpygate-sidebar-width:' + user; }

    function refresh() {
      cancel();
      const next = scope();
      if (next !== user) {
        user = next;
        preferred = DEFAULT;
        if (user) {
          try {
            const value = Number(localStorage.getItem(key()));
            if (Number.isInteger(value) && value >= MIN && value <= MAX) preferred = value;
          } catch (_) {}
        }
      }
      show(preferred);
    }

    function commit(width) {
      if (user !== scope()) return refresh();
      show(width);
      preferred = shown;
      if (user) {
        try { localStorage.setItem(key(), String(preferred)); } catch (_) {}
      }
    }

    function finish(save) {
      if (!drag) return;
      const { id, start } = drag;
      drag = null;
      if (handle.hasPointerCapture(id)) handle.releasePointerCapture(id);
      if (save && shown !== start && enabled()) commit(shown);
      else show(preferred);
    }

    function cancel() { finish(false); }

    handle.addEventListener('pointerdown', event => {
      if (drag || !enabled() || !event.isPrimary || event.button !== 0) return;
      try { handle.setPointerCapture(event.pointerId); } catch (_) { return; }
      event.preventDefault();
      handle.focus({ preventScroll: true });
      drag = { id: event.pointerId, x: event.clientX, start: shown };
      app.classList.add('sidebar-resizing');
    });
    function onPointer(event) {
      if (!drag || drag.id !== event.pointerId) return;
      if (!enabled() || event.type === 'pointercancel' || event.type === 'lostpointercapture') return cancel();
      show(drag.start + event.clientX - drag.x);
      if (event.type === 'pointerup') finish(true);
    }
    for (const type of ['pointermove', 'pointerup', 'pointercancel', 'lostpointercapture']) {
      handle.addEventListener(type, onPointer);
    }
    handle.addEventListener('dblclick', event => {
      if (enabled() && !drag && event.button === 0) commit(DEFAULT);
    });
    handle.addEventListener('keydown', event => {
      if (drag && event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        return cancel();
      }
      if (drag || !enabled() || event.ctrlKey || event.metaKey || event.altKey) return;
      switch (event.key) {
        case 'ArrowLeft': commit(shown - 8); break;
        case 'ArrowRight': commit(shown + 8); break;
        case 'Home': commit(MIN); break;
        case 'End': commit(MAX); break;
        default: return;
      }
      event.preventDefault();
      event.stopPropagation();
    });

    handle.addEventListener('blur', cancel);
    window.addEventListener('blur', cancel);
    window.addEventListener('pagehide', cancel);
    window.addEventListener('resize', refresh);
    window.addEventListener('scrcpygate:principal-changed', refresh);
    new MutationObserver(() => {
      if (drag && !enabled()) cancel();
    }).observe(app, { attributes: true, attributeFilter: ['class'] });
    handle.setAttribute('aria-valuemin', MIN);
    refresh();
    return { refresh };
  }

  window.ScrcpyGateMirrorResize = { create };
})();
