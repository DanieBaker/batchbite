/* On-screen keyboard for the Pi touch display.
 *
 * Any <input data-kb="text"> or <input data-kb="num"> opens it on focus.
 * Inputs should also carry inputmode="none" so no system keyboard pops up.
 */
(function () {
  const el = document.getElementById('kb');
  const LAYOUTS = {
    lower: [
      ['q', 'w', 'e', 'r', 't', 'y', 'u', 'i', 'o', 'p'],
      ['a', 's', 'd', 'f', 'g', 'h', 'j', 'k', 'l'],
      ['{shift}', 'z', 'x', 'c', 'v', 'b', 'n', 'm', '{bksp}'],
      ['{sym}', ',', '{space}', '.', '{next}', '{done}'],
    ],
    sym: [
      ['1', '2', '3', '4', '5', '6', '7', '8', '9', '0'],
      ['-', '/', ':', ';', '(', ')', '&', '@', '"', "'"],
      ['%', '+', '#', '*', '=', '!', '?', '{bksp}'],
      ['{abc}', ',', '{space}', '.', '{next}', '{done}'],
    ],
    num: [
      ['7', '8', '9', '{bksp}'],
      ['4', '5', '6', '{clear}'],
      ['1', '2', '3', '{next}'],
      ['.', '0', '/', '{done}'],
    ],
  };
  const LABELS = { '{shift}': '⇧', '{bksp}': '⌫', '{sym}': '123', '{abc}': 'ABC', '{space}': ' ',
    '{next}': 'Next', '{done}': 'Done', '{clear}': 'C' };

  let target = null;
  let layout = 'lower';
  let shift = false;

  function render() {
    const rows = LAYOUTS[layout];
    el.className = 'show' + (layout === 'num' ? ' num' : '');
    el.innerHTML = rows.map(r => '<div class="kr">' + r.map(k => {
      let label = LABELS[k] ?? (shift ? k.toUpperCase() : k);
      let cls = '';
      if (k === '{space}') cls = 'space';
      else if (k === '{done}') cls = 'act go wide';
      else if (k.startsWith('{')) cls = 'act' + (['{shift}', '{bksp}', '{next}'].includes(k) ? ' wide' : '');
      if (k === '{shift}' && shift) cls += ' go';
      return `<button type="button" class="${cls}" data-k="${k.replace(/"/g, '&quot;')}">${label}</button>`;
    }).join('') + '</div>').join('');
    requestAnimationFrame(() => {
      document.documentElement.style.setProperty('--kb-h', el.offsetHeight + 'px');
      if (target) target.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    });
  }

  function insert(text) {
    const s = target.selectionStart ?? target.value.length;
    const e = target.selectionEnd ?? target.value.length;
    target.setRangeText(text, s, e, 'end');
    fire();
  }
  function fire() { target.dispatchEvent(new Event('input', { bubbles: true })); }

  function focusNext() {
    const all = [...document.querySelectorAll('input[data-kb], textarea[data-kb]')]
      .filter(i => i.offsetParent !== null && !i.disabled);
    const idx = all.indexOf(target);
    if (idx >= 0 && idx < all.length - 1) all[idx + 1].focus();
    else hide(true);
  }

  function press(k) {
    if (!target) return;
    switch (k) {
      case '{shift}': shift = !shift; render(); return;
      case '{sym}': layout = 'sym'; render(); return;
      case '{abc}': layout = 'lower'; render(); return;
      case '{space}': insert(' '); break;
      case '{bksp}': {
        const s = target.selectionStart, e = target.selectionEnd;
        if (s !== e) target.setRangeText('', s, e, 'end');
        else if (s > 0) target.setRangeText('', s - 1, s, 'end');
        fire();
        break;
      }
      case '{clear}': target.value = ''; fire(); break;
      case '{next}': focusNext(); return;
      case '{done}':
        target.dispatchEvent(new CustomEvent('kbdone', { bubbles: true }));
        hide(true); return;
      default:
        insert(shift ? k.toUpperCase() : k);
        if (shift) { shift = false; render(); }
    }
  }

  function show(input) {
    target = input;
    const want = input.dataset.kb === 'num' ? 'num' : 'lower';
    if (layout === 'num' || want === 'num' || !LAYOUTS[layout]) layout = want;
    shift = want === 'lower' && input.value === '' && input.dataset.cap !== 'off';
    render();
  }

  function hide(blur) {
    if (blur && target) target.blur();
    target = null;
    el.className = '';
    el.innerHTML = '';
    document.documentElement.style.setProperty('--kb-h', '0px');
  }

  // Keep focus in the input while keys are pressed
  el.addEventListener('pointerdown', e => {
    e.preventDefault();
    const b = e.target.closest('button');
    if (b) press(b.dataset.k);
  });
  document.addEventListener('focusin', e => {
    if (e.target.matches('[data-kb]')) show(e.target);
  });
  document.addEventListener('focusout', () => {
    setTimeout(() => {
      const a = document.activeElement;
      if (!a || !a.matches || !a.matches('[data-kb]')) hide(false);
    }, 50);
  });
  window.Keyboard = { hide: () => hide(true) };
})();
