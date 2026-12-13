'use strict';
// The Solver tab shows one tool at a time. The tool is in the address (#solver-tab/river) so it can be linked and
// reloaded, and it is remembered with the other preferences for a bare #solver-tab.
(function () {
  // `group` only decides how the links are laid out (Hold'em / Omaha / your own work); every key keeps its address.
  const TOOLS = [
    { key: 'shove', id: 'pushfold', label: 'Shove or fold', group: "Hold'em" },
    { key: 'river', id: 'river-solver', label: 'River', group: "Hold'em" },
    { key: 'turn', id: 'turn-solver', label: 'Turn and river', group: "Hold'em" },
    { key: 'equity', id: 'range-equity', label: 'Range against range', group: "Hold'em" },
    { key: 'equitydrill', id: 'equity-drill', label: 'Equity drill', group: "Hold'em" },
    { key: 'icm', id: 'icm-calc', label: 'ICM calculator', group: 'Tournaments' },
    { key: 'icm-shove', id: 'icm-shove', label: 'ICM shove or fold', group: 'Tournaments' },
    { key: 'pftrainer', id: 'pf-trainer', label: 'Short-stack trainer', group: 'Tournaments' },
    { key: 'omaha-equity', id: 'omaha-equity', label: 'Omaha equity', group: 'Omaha' },
    { key: 'plo-river', id: 'plo-river', label: 'PLO river', group: 'Omaha' },
    { key: 'omaha-ranges', id: 'omaha-ranges', label: 'Omaha ranges', group: 'Omaha' },
    { key: 'studtrainer', id: 'stud-trainer', label: 'Stud and Razz trainer', group: 'Stud' },
    { key: 'discardtrainer', id: 'discard-trainer', label: 'Pineapple discard', group: 'Pineapple' },
    { key: 'solved', id: 'solved-hands', label: 'Solved hands', group: 'Yours' },
    { key: 'charts', id: 'preflop-charts', label: 'My preflop charts', group: 'Yours' },
    { key: 'compute', id: 'compute-engine', label: 'Compute engine', group: 'Yours' },
    { key: 'drills', id: 'drills', label: 'Drills', group: 'Yours' },
  ];
  const keys = TOOLS.map(t => t.key);
  const fromHash = () => {
    const [tab, sub] = location.hash.slice(1).split('?')[0].split('/');             // #solver-tab/equitydrill?count=10 is a link from Tonight's plan
    return tab === 'solver-tab' && keys.includes(sub) ? sub : null;
  };
  const remembered = () => {
    const saved = window.prefs ? window.prefs.get('solver.tool', 'shove') : 'shove';
    return keys.includes(saved) ? saved : 'shove';
  };
  const current = () => fromHash() || remembered();

  const nav = document.getElementById('solver-nav');
  let box = null, boxGroup = null;
  for (const t of TOOLS) {
    const group = t.group || 'More';
    if (group !== boxGroup) {
      box = document.createElement('div');
      box.className = 'solver-nav-group';
      box.setAttribute('role', 'group');
      box.setAttribute('aria-label', group);
      const label = document.createElement('span');
      label.className = 'solver-nav-label';
      label.textContent = group;
      label.setAttribute('aria-hidden', 'true');
      box.append(label);
      nav.append(box);
      boxGroup = group;
    }
    const a = document.createElement('a');
    a.href = `#solver-tab/${t.key}`;
    a.textContent = t.label;
    a.dataset.tool = t.key;
    box.append(a);
  }

  function sync() {
    if (location.hash.split('/')[0] !== '#solver-tab') return;
    const key = current();
    if (!fromHash()) history.replaceState(null, '', `#solver-tab/${key}`);   // make the address say which tool this is
    if (window.prefs) window.prefs.set('solver.tool', key);
    for (const t of TOOLS) document.getElementById(t.id).hidden = t.key !== key;
    for (const a of nav.querySelectorAll('a')) {
      if (a.dataset.tool === key) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
    }
    window.dispatchEvent(new CustomEvent('solver-tool', { detail: key }));
  }
  function open(key) {
    if (!keys.includes(key)) return;
    if (location.hash === `#solver-tab/${key}`) sync(); else location.hash = `#solver-tab/${key}`;
  }
  // The settings a link carries (#solver-tab/<tool>?name=value&...): read once by the tool they are for, then removed from the address so a reload does not undo later changes.
  function takeParams(key) {
    if (fromHash() !== key) return null;
    const at = location.hash.indexOf('?');
    if (at < 0) return null;
    const params = new URLSearchParams(location.hash.slice(at + 1));
    history.replaceState(null, '', location.hash.slice(0, at));
    return params;
  }
  window.SolverNav = { tools: TOOLS, current, sync, open, takeParams };
  window.addEventListener('hashchange', sync);
})();
