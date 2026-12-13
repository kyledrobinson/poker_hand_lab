'use strict';
// HandGrid: the 13x13 starting-hand grid (pairs on the diagonal, suited above it, offsuit below, A top-left),
// plus the range notation parser/formatter that poker_lab/ranges.py implements (checked against the same
// test vectors, tests/range_vectors.json).
//
//   const grid = new HandGrid(container, { mode: 'view' | 'select', onChange(range), onPick(name), label(name, value) });
//   grid.setValues({ AKs: 1, 72o: 0.4 })   // view mode: fill each cell 0..1 (cells not named are 0)
//   grid.getRange()                         // { AKs: 1, ... } the classes with weight > 0
//   grid.setRange({ ... })                  // same as setValues, and refreshes the text box in select mode
//   HandGrid.parseRange(text) / HandGrid.formatRange(range)
(function () {
  const RANKS = 'AKQJT98765432';
  const INDEX = {};
  for (let i = 0; i < RANKS.length; i++) INDEX[RANKS[i]] = i;
  const CLASSES = [];
  for (let i = 0; i < 13; i++) for (let j = 0; j < 13; j++) CLASSES.push(i === j ? RANKS[i] + RANKS[i] : i < j ? RANKS[i] + RANKS[j] + 's' : RANKS[j] + RANKS[i] + 'o');
  const CLASS_SET = new Set(CLASSES);
  const combosOf = n => (n[0] === n[1] ? 6 : n[2] === 's' ? 4 : 12);
  const HAND = /^([AKQJT98765432])([AKQJT98765432])([so]?)$/;
  const WEIGHT = /^(\d+(?:\.\d+)?|\.\d+)(%?)$/;

  const make = (hi, lo, suit) => {
    if (hi === lo) return hi + hi;
    if (INDEX[hi] > INDEX[lo]) { const t = hi; hi = lo; lo = t; }
    return hi + lo + suit;
  };
  function hand(text) {
    const m = HAND.exec(text);
    if (!m) throw new Error(`"${text}" is not a hand. Use forms like AA, AKs, KQo or AK.`);
    const [, hi, lo, suit] = m;
    if (hi === lo && suit) throw new Error(`"${text}" is not a hand: a pair has no suited or offsuit form.`);
    if (hi !== lo && INDEX[hi] > INDEX[lo]) throw new Error(`"${text}": write the higher card first (AKs, not KAs).`);
    return [hi, lo, suit];
  }
  const kinds = suit => (suit ? [suit] : ['s', 'o']);
  function expandOne(text) {
    const [hi, lo, suit] = hand(text);
    return hi === lo ? [hi + hi] : kinds(suit).map(s => make(hi, lo, s));
  }
  function plus(text) {
    const [hi, lo, suit] = hand(text.slice(0, -1));
    const out = [];
    if (hi === lo) {
      for (let i = INDEX[hi]; i >= 0; i--) out.push(RANKS[i] + RANKS[i]);
      return out;
    }
    for (let k = INDEX[lo]; k > INDEX[hi]; k--) for (const s of kinds(suit)) out.push(make(hi, RANKS[k], s));
    return out;
  }
  function dash(text) {
    const [left, right] = text.split('-');
    const a = hand(left), b = hand(right);
    if (a[2] !== b[2]) throw new Error(`"${text}": both ends of a range must be the same kind (both suited, both offsuit, or both pairs).`);
    const suits = kinds(a[2]);
    const out = [];
    if (a[0] === a[1] && b[0] === b[1]) {
      const [lo, hi] = [INDEX[a[0]], INDEX[b[0]]].sort((x, y) => x - y);
      for (let i = lo; i <= hi; i++) out.push(RANKS[i] + RANKS[i]);
      return out;
    }
    if (a[0] === a[1] || b[0] === b[1]) throw new Error(`"${text}": cannot mix a pair and a non-pair.`);
    if (a[0] === b[0]) {
      const [lo, hi] = [INDEX[a[1]], INDEX[b[1]]].sort((x, y) => x - y);
      for (let k = lo; k <= hi; k++) for (const s of suits) out.push(make(a[0], RANKS[k], s));
      return out;
    }
    const gapA = INDEX[a[1]] - INDEX[a[0]], gapB = INDEX[b[1]] - INDEX[b[0]];
    if (gapA !== gapB) throw new Error(`"${text}": the two ends must share the high card (A5s-A2s) or have the same gap (T9s-65s).`);
    const [lo, hi] = [INDEX[a[0]], INDEX[b[0]]].sort((x, y) => x - y);
    for (let k = lo; k <= hi; k++) for (const s of suits) out.push(make(RANKS[k], RANKS[k + gapA], s));
    return out;
  }
  function weightOf(text) {
    const m = WEIGHT.exec(text);
    if (!m) throw new Error(`"${text}" is not a weight. Use a number from 0 to 1, or a percentage such as 50%.`);
    const value = parseFloat(m[1]) / (m[2] ? 100 : 1);
    if (!(value >= 0 && value <= 1)) throw new Error(`Weight "${text}" must be between 0 and 1 (or 0% and 100%).`);
    return value;
  }
  function parseRange(text) {
    if (typeof text !== 'string') throw new Error('The range must be text.');
    if (text.length > 4000) throw new Error('That range text is too long.');
    const out = {};
    for (const token of text.replace(/\s*:\s*/g, ':').trim().split(/[,;\s]+/)) {
      if (!token) continue;
      const colon = token.indexOf(':');
      const body = colon < 0 ? token : token.slice(0, colon);
      const weight = colon < 0 ? 1 : weightOf(token.slice(colon + 1));
      let names;
      if (body.endsWith('+')) names = plus(body);
      else if (body.includes('-')) {
        if (body.split('-').length !== 2) throw new Error(`"${token}" has too many dashes.`);
        names = dash(body);
      } else names = expandOne(body);
      for (const name of names) { if (weight > 0) out[name] = weight; else delete out[name]; }
    }
    return out;
  }
  function runs(list) {
    const out = [];
    for (const i of list) {
      if (out.length && i === out[out.length - 1][out[out.length - 1].length - 1] + 1) out[out.length - 1].push(i);
      else out.push([i]);
    }
    return out;
  }
  const num = w => String(Number(w.toFixed(4)));
  function formatRange(range) {
    const rng = {};
    for (const [name, w] of Object.entries(range)) {
      if (!CLASS_SET.has(name)) throw new Error(`"${name}" is not a hand class.`);
      if (!(w >= 0 && w <= 1)) throw new Error(`Weight for ${name} must be between 0 and 1.`);
      const r = Number(Number(w).toFixed(4));
      if (r > 0) rng[name] = r;
    }
    const tokens = [];
    const weights = [...new Set(Object.values(rng))].sort((x, y) => y - x);
    for (const w of weights) {
      const names = Object.keys(rng).filter(n => rng[n] === w);
      const suffix = w >= 1 ? '' : ':' + num(w);
      const pairs = names.filter(n => n[0] === n[1]).map(n => INDEX[n[0]]).sort((x, y) => x - y);
      for (const run of runs(pairs)) {
        const top = RANKS[run[0]].repeat(2), bottom = RANKS[run[run.length - 1]].repeat(2);
        tokens.push((run.length === 1 ? top : run[0] === 0 ? bottom + '+' : top + '-' + bottom) + suffix);
      }
      for (const kind of ['s', 'o']) {
        for (let hi = 0; hi < 13; hi++) {
          const kick = names.filter(n => n[0] === RANKS[hi] && n[0] !== n[1] && n[2] === kind).map(n => INDEX[n[1]]).sort((x, y) => x - y);
          for (const run of runs(kick)) {
            const top = RANKS[hi] + RANKS[run[0]] + kind, bottom = RANKS[hi] + RANKS[run[run.length - 1]] + kind;
            tokens.push((run.length === 1 ? bottom : run[0] === hi + 1 ? bottom + '+' : top + '-' + bottom) + suffix);
          }
        }
      }
    }
    return tokens.join(', ');
  }
  const comboCount = range => Object.entries(range).reduce((n, [name, w]) => n + w * combosOf(name), 0);

  const cellWords = name => `${name.slice(0, 2)}${name.length === 3 ? (name[2] === 's' ? ' suited' : ' offsuit') : ' pair'}`;
  const percent = v => `${Math.round(v * 100)}%`;
  const mk = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  };

  class HandGrid {
    constructor(container, options = {}) {
      this.mode = options.mode === 'select' ? 'select' : 'view';
      this.onChange = options.onChange || null;
      this.onPick = options.onPick || null;
      this.labelFn = options.label || ((name, v) => `${cellWords(name)}: ${percent(v)}`);
      this.paintCell = options.paintCell || null;     // optional: (name, value, cell) after a cell is drawn, for extra layers
      this.values = {};
      this.cells = {};
      this.brush = 1;
      this.stroke = null;
      this.root = container;
      container.replaceChildren();
      container.classList.add('hg');
      const grid = mk('div', 'hg-grid');
      grid.setAttribute('role', 'group');
      grid.setAttribute('aria-label', 'Starting hands: pairs on the diagonal, suited hands above it, offsuit below');
      this.grid = grid;
      for (const name of CLASSES) {
        const cell = mk('button', 'hg-cell ' + (name[0] === name[1] ? 'pair' : name[2] === 's' ? 'suited' : 'offsuit'));
        cell.type = 'button';
        cell.dataset.hand = name;
        cell.tabIndex = name === 'AA' ? 0 : -1;
        cell.append(mk('span', 'hg-name', name));
        this.cells[name] = cell;
        grid.append(cell);
      }
      container.append(grid);
      grid.addEventListener('click', e => {
        const c = e.target.closest('.hg-cell');
        if (!c) return;
        if (this.pointerDone) { this.pointerDone = false; return; }   // the mouse press already toggled this cell
        this.activate(c.dataset.hand);
      });
      grid.addEventListener('keydown', e => this.keys(e));
      grid.addEventListener('focusin', e => {
        const c = e.target.closest('.hg-cell');
        if (c) for (const other of Object.values(this.cells)) other.tabIndex = other === c ? 0 : -1;
      });
      if (this.mode === 'select') this.buildSelect(container);
      this.setValues({});
    }

    buildSelect(container) {
      this.root.classList.add('hg-select');
      const bar = mk('div', 'hg-bar');
      const text = mk('label', 'hg-text');
      text.append('Range ');
      const input = mk('input');
      input.type = 'text';
      input.autocomplete = 'off';
      input.spellcheck = false;
      input.placeholder = '77+, ATs+, KQo';
      this.input = input;
      text.append(input);
      const weight = mk('label', 'hg-weight');
      weight.append('Weight ');
      const w = mk('input');
      w.type = 'number'; w.min = '0.05'; w.max = '1'; w.step = '0.05'; w.value = '1';
      this.weightInput = w;
      weight.append(w);
      const clear = mk('button', 'secondary hg-clear', 'Clear');
      clear.type = 'button';
      this.status = mk('p', 'fine hg-status');
      this.status.setAttribute('role', 'status');
      bar.append(text, weight, clear);
      container.append(bar, this.status);
      w.addEventListener('input', () => { const v = parseFloat(w.value); this.brush = v > 0 && v <= 1 ? v : 1; });
      clear.addEventListener('click', () => { this.assign(() => 0); this.changed(); });
      input.addEventListener('change', () => this.commitText());
      input.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); this.commitText(); } });
      this.grid.addEventListener('pointerdown', e => {
        const c = e.target.closest('.hg-cell');
        if (!c || e.button !== 0 || e.pointerType === 'touch') return;
        const name = c.dataset.hand;
        const value = (this.values[name] || 0) > 0 ? 0 : this.brush;
        this.stroke = { value, moved: false };
        this.pointerDone = true;
        this.paint(name, value);
        if (this.onPick) this.onPick(name);
        e.preventDefault();
        c.focus();
      });
      this.grid.addEventListener('pointerover', e => {
        const c = e.target.closest('.hg-cell');
        if (!c || !this.stroke) return;
        this.stroke.moved = true;
        this.paint(c.dataset.hand, this.stroke.value);
      });
      const end = () => {
        if (!this.stroke) return;
        this.stroke = null;
        setTimeout(() => { this.pointerDone = false; }, 0);
        this.changed();
      };
      window.addEventListener('pointerup', end);
      window.addEventListener('pointercancel', end);
    }

    // a click or the keyboard on a cell
    activate(name) {
      if (this.onPick) this.onPick(name);
      if (this.mode === 'select') {
        this.paint(name, (this.values[name] || 0) > 0 ? 0 : this.brush);
        this.changed();
      }
    }
    keys(e) {
      const cell = e.target.closest('.hg-cell');
      if (!cell) return;
      const at = CLASSES.indexOf(cell.dataset.hand);
      const move = { ArrowRight: 1, ArrowLeft: -1, ArrowDown: 13, ArrowUp: -13 }[e.key];
      if (move === undefined) return;
      const edge = (e.key === 'ArrowRight' && at % 13 === 12) || (e.key === 'ArrowLeft' && at % 13 === 0);
      const next = CLASSES[at + move];
      if (next && !edge) this.cells[next].focus();
      e.preventDefault();
    }
    paint(name, value) {
      this.values[name] = value;
      this.draw(name);
    }
    assign(fn) {
      for (const name of CLASSES) this.values[name] = fn(name);
      this.drawAll();
    }
    changed() {
      this.syncText();
      if (this.onChange) this.onChange(this.getRange());
    }
    syncText() {
      if (!this.input) return;
      const range = this.getRange();
      this.input.value = formatRange(range);
      this.input.removeAttribute('aria-invalid');
      const n = Object.keys(range).length, c = comboCount(range);
      this.status.textContent = n ? `${n} hand${n === 1 ? '' : 's'}, ${Math.round(c * 10) / 10} of 1326 combinations (${(c / 13.26).toFixed(1)}%)` : 'No hands selected.';
      this.status.classList.remove('error');
    }
    commitText() {
      try {
        const range = parseRange(this.input.value);
        this.setRange(range);
        this.changed();
      } catch (e) {
        this.input.setAttribute('aria-invalid', 'true');
        this.status.textContent = e.message;
        this.status.classList.add('error');
      }
    }
    draw(name) {
      const v = this.values[name] || 0, cell = this.cells[name];
      cell.style.setProperty('--f', String(v));
      cell.classList.toggle('on', v > 0);
      cell.classList.toggle('full', v >= 0.995);
      cell.setAttribute('aria-label', this.labelFn(name, v));
      cell.title = this.labelFn(name, v);
      if (this.mode === 'select') cell.setAttribute('aria-pressed', String(v > 0));
      if (this.paintCell) this.paintCell(name, v, cell);
    }
    drawAll() { for (const name of CLASSES) this.draw(name); }
    setValues(map) {
      for (const name of CLASSES) this.values[name] = Math.min(1, Math.max(0, Number(map && map[name]) || 0));
      this.drawAll();
    }
    setRange(map) {
      this.setValues(map);
      this.syncText();
    }
    getRange() {
      const out = {};
      for (const name of CLASSES) if (this.values[name] > 0) out[name] = this.values[name];
      return out;
    }
    select(name) {
      for (const [n, c] of Object.entries(this.cells)) c.classList.toggle('picked', n === name);
    }
  }
  HandGrid.parseRange = parseRange;
  HandGrid.formatRange = formatRange;
  HandGrid.comboCount = comboCount;
  HandGrid.CLASSES = CLASSES;
  window.HandGrid = HandGrid;
})();
