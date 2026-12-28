(function () {
  'use strict';

  function create({ app, workspace, handle, changed }) {
    let axis, min, max, size, drag = null, manual = {};
    const active = () => app.matches('.is-linked:not(.is-fullscreen)');
    const clamp = value => Math.min(max, Math.max(min, Math.round(value)));

    function autoWidth(width, height, grid) {
      if (!grid) return width * 0.46;
      const tiles = workspace.querySelectorAll('#mg-grid .mg-tile');
      if (!tiles.length) return width * 0.32;
      // A single column of streams needs sum(width / aspect) plus controls and gaps.
      let ratio = 0;
      for (const tile of tiles) {
        const aspect = Number(getComputedStyle(tile).getPropertyValue('--mg-stage-aspect'));
        ratio += 1 / (Number.isFinite(aspect) && aspect > 0 ? aspect : 16 / 9);
      }
      const available = height - 78 * tiles.length - 10 * (tiles.length - 1);
      return Math.min(width * (tiles.length === 1 ? 0.43 : 0.31), available / ratio);
    }

    function paint(value, flipped = false) {
      const next = clamp(value);
      if (next === size && !flipped) return;
      if (next !== size) workspace.style.setProperty('--linked-size', next + 'px');
      size = next;
      handle.setAttribute('aria-valuenow', size);
      handle.setAttribute('aria-valuetext', size + ' px');
      if (changed) changed();
    }

    function release() {
      if (!drag) return;
      const id = drag.id;
      drag = null;
      if (handle.hasPointerCapture(id)) handle.releasePointerCapture(id);
    }

    function refresh() {
      if (!active()) return release();
      const css = getComputedStyle(workspace);
      const w = workspace.clientWidth - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight);
      const h = workspace.clientHeight - parseFloat(css.paddingTop) - parseFloat(css.paddingBottom);
      if (w <= 0 || h <= 0) return release();
      const stacked = w < 720, grid = app.classList.contains('is-grid');
      const nextAxis = stacked ? 'clientY' : 'clientX';
      const flipped = nextAxis !== axis;
      if (flipped) {
        release();
        axis = nextAxis;
        workspace.classList.toggle('is-stacked', stacked);
        handle.setAttribute('aria-orientation', stacked ? 'horizontal' : 'vertical');
      }
      const low = stacked ? 200 : grid ? 260 : 320;
      const high = Math.max(low, Math.floor(stacked ? h - 20 - 200 : w - 20 - Math.min(520, w * 0.5)));
      if (low !== min) handle.setAttribute('aria-valuemin', min = low);
      if (high !== max) handle.setAttribute('aria-valuemax', max = high);
      const desired = drag ? size : manual[axis];
      paint(desired ?? (stacked ? (h - 20) / 2 : autoWidth(w, h, grid)), flipped);
    }

    function reset() { release(); manual = {}; refresh(); }
    function cancel() { if (drag) { release(); refresh(); } }

    handle.addEventListener('pointerdown', event => {
      if (drag || !active() || !event.isPrimary || event.button !== 0) return;
      refresh();
      try { handle.setPointerCapture(event.pointerId); } catch (_) { return; }
      event.preventDefault();
      handle.focus({ preventScroll: true });
      drag = { id: event.pointerId, origin: event[axis], start: size };
    });
    function move(event) {
      if (!drag || drag.id !== event.pointerId) return;
      if (!active() || event.type === 'pointercancel' || event.type === 'lostpointercapture') return cancel();
      const value = clamp(drag.start + event[axis] - drag.origin);
      if (event.type === 'pointerup') {
        if (value !== drag.start) manual[axis] = value;
        release();
      }
      paint(value);
    }
    for (const type of ['pointermove', 'pointerup', 'pointercancel', 'lostpointercapture']) {
      handle.addEventListener(type, move);
    }
    handle.addEventListener('keydown', event => {
      if (event.key === 'Escape' && drag) {
        event.preventDefault();
        event.stopPropagation();
        return cancel();
      }
      if (drag || !active() || event.ctrlKey || event.metaKey || event.altKey) return;
      const stacked = axis === 'clientY';
      let next;
      switch (event.key) {
        case stacked ? 'ArrowUp' : 'ArrowLeft': next = size - 8; break;
        case stacked ? 'ArrowDown' : 'ArrowRight': next = size + 8; break;
        case 'Home': next = min; break;
        case 'End': next = max; break;
        default: return;
      }
      event.preventDefault();
      event.stopPropagation();
      manual[axis] = clamp(next);
      paint(manual[axis]);
    });
    handle.addEventListener('dblclick', reset);
    handle.addEventListener('blur', cancel);
    window.addEventListener('blur', cancel);
    new ResizeObserver(() => requestAnimationFrame(refresh)).observe(workspace);
    refresh();
    return { refresh, reset };
  }

  window.ScrcpyGateLinkedLayout = { create };
})();
