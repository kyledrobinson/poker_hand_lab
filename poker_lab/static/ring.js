'use strict';
/* Canvas 2D ring table for hand replays: 2 to 9 seats around an oval, board, pot, bets,
   last action, equity and winners. It draws one "frame" (a snapshot from the server) and
   animates the change from the previous frame. Follows the reduce-motion setting. */
(function () {
  const REDUCED = window.matchMedia('(prefers-reduced-motion: reduce)');
  const COARSE = window.matchMedia('(pointer: coarse)');
  const C = { text: '#eeeaf7', muted: '#a49dbb', card: '#f3f0e8', ink: '#1b1330', red: '#ff9a9a',
              gold: '#e8c66b', line: '#322c47', tagBg: '#2a2540' };
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const SUIT = { s: ['♠', '#1b1330'], h: ['♥', '#b3372c'], d: ['♦', '#2a5fa8'], c: ['♣', '#2c7a3d'] };
  const fmt = n => Math.round(n).toLocaleString('en-US');

  class RingTable {
    constructor(canvas) {
      this.canvas = canvas;
      this.ctx = canvas.getContext('2d');
      this.frame = null;      // target snapshot
      this.shown = null;      // animated numbers
      this.flips = {};        // card key -> 0..1
      this.raf = null;
      this.par = { x: 0, y: 0 };
      this.parT = { x: 0, y: 0 };
      this.dpr = 1;
      this.play = null;       // the Play tab sets {hero, size, out}: fixed seats, the person at the bottom
      this.turnName = null;   // the Play tab sets the name of the player to act
      this.m = null;
      this.betBoxes = [];     // the bet marks drawn last time (canvas pixels), for tests
      this.lay = null;        // where everything was drawn, in canvas pixels (see layout())
      this.selected = null;   // the table seat the seat panel is open for (drawn with a highlight)
      this.labels = {};       // table seat -> label that replaces the frame's (the seat panel renames a bot to "Custom")
      this.picking = false;   // a draw round: your cards can be clicked to throw them away
      this.picked = [];
      this.clk = null;        // chess-clock tables: {base: {name: {ms, snap, low, active}}, t0, anim} (see setClocks)
      this.onCard = null;
      this.onLayout = null;   // called with the layout after every draw, when it changed (the seat buttons follow it)
      this.listeners = [];    // further callers of the same, added with listen()
      this.lastLay = '';
      canvas.addEventListener('pointermove', e => this.pointer(e));
      canvas.addEventListener('pointerleave', () => this.pointer(null));
      canvas.addEventListener('click', e => this.click(e));
      new ResizeObserver(() => this.resize()).observe(canvas);
      this.resize();
      TableArt.watch(this);
    }

    // Parallax: fine pointers only, never under reduced motion.
    pointer(event) {
      if (!event || REDUCED.matches || COARSE.matches) { this.parT = { x: 0, y: 0 }; this.kick(); return; }
      const box = this.canvas.getBoundingClientRect();
      this.parT = { x: -clamp((event.clientX - box.left - box.width / 2) / (box.width / 2), -1, 1),
                    y: -clamp((event.clientY - box.top - box.height / 2) / (box.height / 2), -1, 1) };
      this.kick();
    }

    // ---- a draw round: your cards can be clicked (or tapped) to throw them away ----
    setPicking(on, selected) {
      this.picking = Boolean(on);
      this.picked = on ? selected : [];
      this.canvas.classList.toggle('picking', this.picking);
      this.draw();
    }
    heroCards() {
      return this.lay ? this.lay.seats.filter(s => s.mine).flatMap(s => s.cards.filter(c => c.face)) : [];
    }
    cardAt(event) {
      const box = this.canvas.getBoundingClientRect(), x = event.clientX - box.left, y = event.clientY - box.top;
      const hit = this.heroCards().filter(c => x >= c.x && x <= c.x + c.w && y >= c.y - (this.picked.includes(c.face) ? 8 : 0) && y <= c.y + c.h);
      return hit.length ? hit[hit.length - 1] : null;
    }
    click(event) {
      if (!this.picking || !this.onCard) return;
      const card = this.cardAt(event);
      if (card) this.onCard(card.face);
    }

    // ---- chess clocks: what each seat's clock shows. `base` is by player name; the active one ticks down from t0 on the page's clock
    // (the server owns the real time: a countdown is only a picture of it); `anim` makes one seat's clock run from `from` to `to`.
    setClocks(base, anim) {
      this.clk = base ? { base, t0: performance.now(), anim: anim ? { ...anim, t0: performance.now() } : null, paused: false } : null;
      this.draw();
    }
    clockOf(name) {
      const c = this.clk && this.clk.base[name];
      if (!c) return null;
      const now = performance.now();
      let ms = c.ms;
      if (this.clk.anim && this.clk.anim.name === name) {
        const a = this.clk.anim;
        ms = a.from + (a.to - a.from) * clamp((now - a.t0) / a.dur, 0, 1);
      } else if (c.active && !this.clk.paused) {
        ms = Math.max(0, c.ms - (now - this.clk.t0));
      }
      return { ms: Math.round(ms), snap: c.snap, low: c.low || (!c.snap && c.lowMs !== undefined && ms < c.lowMs), active: Boolean(c.active),
        running: Boolean(c.active) && !this.clk.paused, text: this.clockText(ms, c) };
    }
    clockText(ms, c) {
      const t = Math.max(0, Math.round(ms));
      const body = t < 10000 ? `${Math.floor(t / 1000)}.${Math.floor((t % 1000) / 100)}` : `${Math.floor(t / 60000)}:${String(Math.floor(t / 1000) % 60).padStart(2, '0')}`;
      return c && c.snap && t <= 0 ? 'SNAP' : body;
    }
    clocksMoving() {
      if (!this.clk) return false;
      if (this.clk.anim && performance.now() - this.clk.anim.t0 < this.clk.anim.dur) return true;
      return !this.clk.paused && Object.values(this.clk.base).some(c => c.active);
    }

    layer(depth, fn) {
      const g = this.ctx;
      g.save(); g.translate(this.par.x * depth, this.par.y * depth); fn(); g.restore();
    }

    resize() {
      const box = this.canvas.getBoundingClientRect();
      if (!box.width) return;
      const dpr = window.devicePixelRatio || 1;
      this.dpr = dpr;
      this.w = box.width; this.h = box.height;
      this.canvas.width = Math.round(box.width * dpr);
      this.canvas.height = Math.round(box.height * dpr);
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.draw();
    }

    clear() { this.frame = null; this.shown = null; this.flips = {}; this.turnName = null; this.clk = null; this.draw(); }

    show(frame, instant) {
      const fresh = !this.shown || this.shown.seats.length !== frame.players.length;
      this.frame = frame;
      if (fresh) this.flips = {};
      if (fresh || instant || REDUCED.matches) {
        this.shown = { pot: frame.pot, seats: frame.players.map(p => ({ stack: p.stack, bet: p.bet, dim: p.folded ? (p.revealed ? 0.3 : 1) : 0 })) };
        for (const key of this.cardKeys(frame)) this.flips[key] = 1;
      } else {
        for (const key of Object.keys(this.flips)) if (!this.cardKeys(frame).includes(key)) delete this.flips[key];
      }
      this.kick();
    }

    cardKeys(frame) {
      const keys = frame.board.map((c, i) => `b${i}:${c}`);
      frame.players.forEach((p, i) => (p.cards || []).forEach((c, j) => keys.push(`p${i}.${j}:${c}`)));
      return keys;
    }

    kick() { if (this.raf === null) this.raf = requestAnimationFrame(t => this.step(t)); }
    step(now) {
      this.raf = null;
      const dt = Math.min(now - (this.last || now), 50);
      this.last = now;
      let moving = false;
      const kp = 1 - Math.exp(-dt / 110);
      for (const axis of ['x', 'y']) {
        const gap = this.parT[axis] - this.par[axis];
        if (Math.abs(gap) > 0.003) { this.par[axis] += gap * kp; moving = true; } else this.par[axis] = this.parT[axis];
      }
      if (this.frame && this.shown) {
        const k = 1 - Math.exp(-dt / 85);
        const ease = (object, key, target) => {
          const gap = target - object[key];
          if (Math.abs(gap) < 0.5 && key !== 'dim' || Math.abs(gap) < 0.01) { object[key] = target; return; }
          object[key] += gap * k; moving = true;
        };
        ease(this.shown, 'pot', this.frame.pot);
        this.frame.players.forEach((p, i) => {
          ease(this.shown.seats[i], 'stack', p.stack);
          ease(this.shown.seats[i], 'bet', p.bet);
          ease(this.shown.seats[i], 'dim', p.folded ? (p.revealed ? 0.3 : 1) : 0);
        });
        for (const key of this.cardKeys(this.frame)) {
          const value = this.flips[key] === undefined ? 0 : this.flips[key];
          if (value < 1) { this.flips[key] = Math.min(1, value + dt / 300); moving = true; }
        }
      }
      this.draw();
      if (moving) this.kick(); else this.last = 0;
    }

    // Layout numbers. Replays keep their fixed sizes. On the Play tab (`this.play` is set) everything comes from the
    // canvas: the seats sit on an ellipse whose height is what is left after the seat blocks (cards, plate, tag),
    // so a table of 3 to 9 fits a short window.
    metrics() {
      const w = this.w, h = this.h, small = w < 520;
      if (!this.play) {
        const plateW = small ? 92 : 124, ph = small ? 36 : 42, cw = small ? 22 : 30, bw = small ? 34 : 50;
        return { plateW, ph, cw, chh: cw / 0.71, hcw: cw, hchh: cw / 0.71, tuck: 6, bw, bh: bw / 0.71, gap: bw + (small ? 4 : 7),
          potFont: small ? 17 : 21, nameFont: small ? 10 : 11, stackFont: small ? 12 : 14, tagFont: 9, betFont: small ? 11 : 13,
          bubbleFont: small ? 11 : 12, cy: this.centreY(), rx: Math.min(w / 2 - plateW / 2 - 20, 410),
          ry: h * (small ? 0.36 : 0.335), potPill: 40, potUp: 46, bet: 0.6 };
      }
      const u = clamp(Math.min(h / 440, w / 720), 0.6, 1.1), n = this.play.size;
      const plateW = Math.round(clamp(124 * u, 80, 128) * (n > 6 ? 0.94 : 1)), ph = Math.round(clamp(38 * u, 32, 44));
      const cw = Math.round(clamp(25 * u, 16, 28)), hcw = Math.round(clamp(44 * u, 28, 50));      // your own cards: large enough to read at a glance on a small table
      const chh = cw / 0.71, tuck = Math.round(ph * 0.2), bw = Math.round(clamp(46 * u, 28, 54));
      const top = ph / 2 + chh - tuck + 8, bottom = ph / 2 + 24;
      const ry = Math.max(30, (h - 14 - top - bottom) / 2);
      return { plateW, ph, cw, chh, hcw, hchh: hcw / 0.71, tuck, bw, bh: bw / 0.71, gap: bw + Math.round(5 * u),
        potFont: Math.round(clamp(21 * u, 15, 22)), nameFont: clamp(Math.round(11 * u), 9, 11), stackFont: clamp(Math.round(14 * u), 11, 14),
        tagFont: 9, betFont: clamp(Math.round(13 * u), 10, 13), bubbleFont: clamp(Math.round(12 * u), 10, 12), cy: top + ry,
        rx: Math.min(w / 2 - plateW / 2 - 12, 520), ry, potPill: Math.round(clamp(40 * u, 32, 40)), potUp: Math.round(clamp(46 * u, 38, 46)),
        bet: 0.58 };
    }

    // Where a seat sits. `seat` is the table seat (Play tab: the hero is always at the bottom); replays pass nothing.
    seatPoint(i, n, scale, seat) {
      const m = this.m;
      if (this.play) {
        const size = this.play.size, rel = (((seat === undefined ? i : seat) - (this.play.hero || 0)) % size + size) % size;
        const angle = Math.PI / 2 + (rel * 2 * Math.PI) / size;
        return { x: this.w / 2 + Math.cos(angle) * m.rx * scale, y: m.cy + Math.sin(angle) * m.ry * scale, plateW: m.plateW };
      }
      const angle = Math.PI / 2 + (i * 2 * Math.PI) / n;
      return { x: this.w / 2 + Math.cos(angle) * m.rx * scale, y: m.cy + Math.sin(angle) * m.ry * scale, plateW: m.plateW };
    }
    centreY() { return this.h * 0.5 + (this.w < 520 ? 8 : 6); }

    // Where every seat's cards, plate and tag go. Cards are one fan above the plate: wide enough for the seat (a seat never uses
    // more than its plate plus a margin unless it is yours), the face-up cards of a stud hand larger than the face-down ones, and
    // when the cards must overlap each one keeps a left strip with its rank and suit in the corner, so no rank is ever covered by
    // the card next to it. A seat whose cards would touch another seat's cards, plate or tag, or the board, shrinks until it does not.
    layoutSeats(frame, m) {
      const n = frame.players.length, play = this.play;
      const seats = frame.players.map((p, i) => {
        const at = this.seatPoint(i, n, 1, p.seat), mine = Boolean(play) && (p.seat === undefined ? i : p.seat) === play.hero;
        const stud = Array.isArray(p.up) && p.up.includes(true), count = p.count;
        const label = (this.labels[p.seat === undefined ? i : p.seat] || p.label || p.name);
        const tag = p.position, tw = Math.max(26, tag.length * 6.4 + 10);
        const plate = { x: at.x - at.plateW / 2, y: at.y - m.ph / 2, w: at.plateW, h: m.ph };
        const tagBox = { x: at.x - at.plateW / 2 - 4, y: at.y + m.ph / 2 - 7, w: tw + (p.bring_in ? 25 : 0) + ((p.draws && p.draws.length) || frame.equity ? 44 : 0), h: 15 };
        return { i, seat: p.seat === undefined ? i : p.seat, stack: p.stack, name: p.name, label, mine, stud, count, at, plate, tag: tagBox, scale: 1, dx: 0, cards: [], box: null, pid: p };
      });
      const fan = L => {
        const p = L.pid, mine = L.mine, count = L.count;
        // an opponent's shown hand of four or more cards (showdown): larger as far as the room above the plate allows, sitting clear of the plate, one fan
        const shownBig = !mine && !L.stud && count >= 4 && Array.isArray(p.cards) && p.cards.some(k => k && k !== '??');
        const cw0 = shownBig ? Math.max(m.cw, Math.min(m.cw * 1.6, (L.at.y - m.ph / 2 - 3) * 0.71)) * L.scale : (mine ? m.hcw : m.cw) * L.scale;
        if (!count) { L.cards = []; L.box = { x: L.at.x, y: L.at.y - m.ph / 2, w: 0, h: 0 }; return true; }
        const sizes = Array.from({ length: count }, (_, j) => (L.stud && p.up[j] === false ? cw0 * (mine ? 0.9 : 0.8) : cw0));
        const width = mine ? Math.min(this.w - 12, Math.max(count * (cw0 + 4), 150)) : L.at.plateW + (count > 2 && this.w >= 520 ? 36 : shownBig ? 20 : 0);
        const last = sizes[count - 1], widest = Math.max(...sizes, 1);
        const natural = sizes.reduce((a, b) => a + b + 3, -3);
        let step = count > 1 ? (natural <= width ? null : (width - last) / (count - 1)) : null;
        const strip = Math.max(mine ? 14 : 10, widest * 0.42);
        let index = 0;
        if (step !== null) { step = Math.max(step, 4); index = step < widest * 0.88 ? Math.round(step) : 0; }
        // left edges
        const lefts = [];
        let x = 0;
        for (let j = 0; j < count; j += 1) { lefts.push(x); x += step === null ? sizes[j] + 3 : step; }
        const total = lefts[count - 1] + last;
        const ok = step === null || step >= strip - 0.01;
        const chh = size => size / 0.71;
        L.cards = sizes.map((cw, j) => {
          const down = L.stud && p.up[j] === false, ch = chh(cw);
          const left = L.at.x - total / 2 + lefts[j] + L.dx;
          const known = p.cards ? p.cards[j] : null, face = known && known !== '??' ? known : null;
          const top = L.at.y - m.ph / 2 - ch + (L.mine ? -2 : shownBig ? -1 : m.tuck) + (down ? 3 : 0)        // your own cards sit clear of the name plate; others tuck behind theirs - (L.mine && this.picking && face && this.picked.includes(face) ? 8 : 0);
          return { x: left, y: top, w: cw, h: ch, j, down, face, index: index && j < count - 1 ? index : (cw < 34 ? Math.round(cw * 0.58) : 0) };
        });
        const xs = L.cards.map(c => c.x), ys = L.cards.map(c => c.y);
        L.box = { x: Math.min(...xs), y: Math.min(...ys), w: Math.max(...L.cards.map(c => c.x + c.w)) - Math.min(...xs), h: L.at.y - m.ph / 2 - Math.min(...ys) + m.tuck };
        return ok;
      };
      const hit = (a, b, pad = 1) => a.x < b.x + b.w + pad && b.x < a.x + a.w + pad && a.y < b.y + b.h + pad && b.y < a.y + a.h + pad;
      const centre = this.boardBox(frame, m);
      const clash = L => seats.some(o => o !== L && (hit(L.box, o.box) || hit(L.box, o.plate) || hit(L.box, o.tag))) || centre.some(c => hit(L.box, c))
        || L.box.x < 0 || L.box.x + L.box.w > this.w;
      for (const L of seats) fan(L);
      const slide = L => {                                       // try the fan a little to either side of its plate before shrinking it
        for (const dx of [0, -12, 12, -24, 24, -36, 36]) { L.dx = dx; if (fan(L) && !clash(L)) return true; }
        L.dx = 0; fan(L);
        return false;
      };
      for (let pass = 0; pass < 12; pass += 1) {                 // shrink the seats whose cards would touch something, a step at a time
        let moved = false;
        for (const L of seats) {
          if (L.count && L.scale > 0.55 && (clash(L) || !fan(L)) && !slide(L)) { L.scale = Math.max(0.55, L.scale * 0.92); fan(L); moved = true; }
        }
        if (!moved) break;
      }
      return { seats, board: centre };
    }

    // Narrow tables: move a bet mark (its centre b, text width bwid) off the pot pill and the board, sideways first, then up or down,
    // and keep it on the canvas and off the bets already placed.
    clearOfPot(b, bwid, boxes) {
      const w = this.w, h = this.h, hit = (a, o, pad) => a.x < o.x + o.w + pad && o.x < a.x + a.w + pad && a.y < o.y + o.h + pad && o.y < a.y + a.h + pad;
      const mark = () => ({ x: b.x - 30, y: b.y - 12, w: bwid + 38, h: 24 });
      const bad = () => { const k = mark(); return boxes.some(o => hit(k, o, 3)) || this.betBoxes.some(o => hit(k, o, 2)) || k.x < 2 || k.x + k.w > w - 2 || k.y < 2 || k.y + k.h > h - 2; };
      if (!bad()) return;
      const x0 = b.x, y0 = b.y, side = x0 >= w / 2 ? 1 : -1;
      for (const dy of [0, -26, 26, -52, 52]) for (const s of [side, -side]) {
        b.x = x0; b.y = y0 + dy;
        for (let k = 0; k < 4; k += 1) {                          // slide past whatever is in the way
          const m = mark(), o = boxes.find(q => hit(m, q, 3));
          if (!o) break;
          b.x = s > 0 ? o.x + o.w + 3 + 30 : o.x - 3 - (bwid + 8);
        }
        if (!bad()) return;
      }
      b.x = x0; b.y = y0;
    }

    // The pot pill, and the board cards that are on the table now.
    boardBox(frame, m) {
      const w = this.w, n = frame.board.length, boxes = [];
      const pot = { x: w / 2 - 50, y: m.cy - m.bh / 2 - m.potUp, w: 100, h: m.potPill };
      boxes.push(pot);
      if (n) boxes.push({ x: w / 2 - 2 * m.gap - m.bw / 2, y: m.cy - m.bh / 2, w: (n - 1) * m.gap + m.bw, h: m.bh });
      return boxes;
    }

    // The layout the last draw used (canvas pixels): for the seat buttons and for tests. Every card, plate and tag rectangle.
    layout() {
      const lay = this.lay;
      if (!lay) return null;
      const r = o => ({ x: Math.round(o.x * 10) / 10, y: Math.round(o.y * 10) / 10, w: Math.round(o.w * 10) / 10, h: Math.round(o.h * 10) / 10 });
      return { width: this.w, height: this.h, board: lay.board.map(r), bets: this.betBoxes.map(r),
        seats: lay.seats.map(s => ({ seat: s.seat, name: s.name, label: s.label, stack: s.stack, mine: s.mine, plate: r(s.plate), tag: r(s.tag), box: r(s.box), clock: s.clock || null,
          cards: s.cards.map(c => ({ ...r(c), face: c.face, down: c.down })) })) };
    }

    draw() {
      const g = this.ctx, w = this.w, h = this.h;
      if (!w) return;
      const theme = window.gameTheme(this.canvas.dataset.game);
      const G = TableArt.geom(w, h, 420, 20);
      g.clearRect(0, 0, w, h);
      g.textBaseline = 'middle';
      TableArt.stage(g, this, w, h, this.dpr, theme, G);
      const frame = this.frame, shown = this.shown;
      const m = this.m = this.metrics(), n = frame ? frame.players.length : 0;
      const { bw, bh, gap, cy: by } = m;
      this.layer(2, () => TableArt.decor(g, theme, G, by + bh / 2 + 26));
      if (!frame || !shown) { this.lay = null; this.notify(); return; }
      this.theme = theme;
      const lay = this.lay = this.layoutSeats(frame, m);
      this.betBoxes = [];
      const winners = frame.result ? frame.result.winners : [];
      const winCards = new Set();
      if (frame.result) {
        for (const hand of frame.result.hands) {
          if (winners.includes(hand.name)) hand.hands.forEach(made => made && made.cards.forEach(c => winCards.add(c)));
        }
      }

      // board and pot
      this.layer(4, () => {
        frame.board.forEach((face, i) => this.card(w / 2 + (i - 2) * gap, by, bw, bh, face, this.flips[`b${i}:${face}`] || 0, 0, winCards.has(face)));
        g.textAlign = 'center';
        const label = frame.result ? 'Pot awarded' : frame.street ? `${frame.street} · pot` : 'Pot';
        g.font = '11px system-ui, sans-serif';
        const lw = g.measureText(label).width;
        g.font = `600 ${m.potFont}px system-ui, sans-serif`;
        const vw = g.measureText(fmt(shown.pot)).width, top = by - bh / 2, ph = m.potPill;
        TableArt.pill(g, w / 2 - Math.max(lw, vw) / 2 - 14, top - m.potUp, Math.max(lw, vw) + 28, ph, 0.5);
        g.fillStyle = frame.result ? theme.accent2 : C.text;
        g.font = '11px system-ui, sans-serif';
        g.fillText(label, w / 2, top - m.potUp + ph * 0.325);
        g.fillStyle = C.text; g.font = `600 ${m.potFont}px system-ui, sans-serif`;
        g.fillText(fmt(shown.pot), w / 2, top - m.potUp + ph * 0.75);
      });

      const equity = {};
      if (frame.equity) frame.equity.shares.forEach(e => { equity[e.name] = e.share; });
      const play = this.play, payoffs = frame.result ? frame.result.payoffs : {};

      this.layer(7, () => {
        if (play) this.emptySeats(g, theme, m, play);
        frame.players.forEach((p, i) => {
        const at = this.seatPoint(i, n, 1, p.seat), s = shown.seats[i];
        const pw = at.plateW, ph = m.ph, alpha = 1 - s.dim * 0.62;
        const won = winners.includes(p.name), acting = frame.actor === i;
        const mine = Boolean(play) && (p.seat === undefined ? i : p.seat) === play.hero, turn = Boolean(play) && this.turnName === p.name;
        // hole cards above the plate (the person's own are bigger); see layoutSeats
        const L = lay.seats[i];
        const chh = L.cards.length ? Math.max(...L.cards.map(c => c.h)) : m.chh;
        g.globalAlpha = alpha;
        for (const c of L.cards) {
          const lift = mine && this.picking && c.face && this.picked.includes(c.face);
          this.card(c.x + c.w / 2, c.y + c.h / 2, c.w, c.h, c.face, c.face ? (this.flips[`p${i}.${c.j}:${c.face}`] || 0) : 0, 0, (c.face && winCards.has(c.face)) || lift, c.down, c.index);
        }
        // plate: vertical gradient, 1px border; accent glow when it just acted or is to act, gold glow for winners
        g.save();
        TableArt.rr(g, at.x - pw / 2, at.y - ph / 2, pw, ph, 8);
        if (won || acting || turn) { g.shadowColor = won ? C.gold : theme.accent; g.shadowBlur = 16 * this.dpr; }
        const plate = g.createLinearGradient(0, at.y - ph / 2, 0, at.y + ph / 2);
        plate.addColorStop(0, '#221e31'); plate.addColorStop(1, '#15121f');
        g.fillStyle = plate; g.fill();
        g.restore();
        TableArt.rr(g, at.x - pw / 2, at.y - ph / 2, pw, ph, 8);
        g.lineWidth = won || acting || turn || mine ? 2 : 1; g.strokeStyle = won ? C.gold : acting || turn ? theme.accent : mine ? C.muted : C.line; g.stroke();
        if (this.selected !== null && this.selected === L.seat) {              // the seat the seat panel is open for
          TableArt.rr(g, at.x - pw / 2 - 3, at.y - ph / 2 - 3, pw + 6, ph + 6, 10);
          g.lineWidth = 2.5; g.strokeStyle = C.gold; g.setLineDash([5, 3]); g.stroke(); g.setLineDash([]);
        }
        g.textAlign = 'center';
        g.fillStyle = mine ? C.text : C.muted; g.font = `${m.nameFont}px system-ui, sans-serif`;
        let fullName = L.label, name = fullName;
        while (g.measureText(name).width > pw - 12 && name.length > 3) name = name.slice(0, -2);
        g.fillText(name === fullName ? name : name + '…', at.x, at.y - ph / 4 + 1);
        g.fillStyle = p.allin ? C.gold : C.text; g.font = `600 ${m.stackFont}px system-ui, sans-serif`;
        g.fillText(p.allin && s.stack < 0.5 ? 'ALL IN' : fmt(s.stack), at.x, at.y + ph / 4);
        g.globalAlpha = 1;
        // position tag
        const tag = p.position, tw = Math.max(26, tag.length * 6.4 + 10);
        g.beginPath(); g.roundRect(at.x - pw / 2 - 4, at.y + ph / 2 - 7, tw, 15, 7);
        g.fillStyle = /BTN/.test(tag) ? C.card : C.tagBg; g.fill();
        g.lineWidth = 1; g.strokeStyle = C.line; g.stroke();
        g.fillStyle = /BTN/.test(tag) ? C.ink : theme.accent; g.font = `700 ${m.tagFont}px system-ui, sans-serif`;
        g.fillText(tag, at.x - pw / 2 - 4 + tw / 2, at.y + ph / 2 + 1);
        // the seat's chess clock: bottom right of the plate. Colour AND a text cue: "!" when low, "SNAP" in snap time.
        let shift = 0;
        const clk = this.clk ? this.clockOf(p.name) : null;
        if (clk) {
          g.font = '700 10px system-ui, sans-serif';
          const label = (clk.snap ? 'SNAP ' : clk.low ? '! ' : '') + (clk.snap && clk.ms <= 0 ? '0.0' : clk.text);
          const cw = Math.max(40, g.measureText(label).width + 12);
          shift = cw + 6;
          g.save();
          g.globalAlpha = alpha;
          g.beginPath(); g.roundRect(at.x + pw / 2 - cw + 4, at.y + ph / 2 - 7, cw, 15, 7);
          g.fillStyle = clk.snap ? C.gold : clk.low ? C.red : clk.active ? theme.accent : C.tagBg;
          if (clk.running && !REDUCED.matches) g.globalAlpha = alpha * (0.8 + 0.2 * Math.sin(performance.now() / 260));
          g.fill();
          g.globalAlpha = alpha;
          g.lineWidth = clk.active ? 2 : 1; g.strokeStyle = clk.active ? C.text : C.line; g.stroke();
          g.restore();
          g.fillStyle = clk.snap || clk.low || clk.active ? C.ink : C.text;
          g.textAlign = 'center';
          g.fillText(label, at.x + pw / 2 - cw / 2 + 4, at.y + ph / 2 + 1);
          L.clock = { label, ms: clk.ms, snap: clk.snap, low: clk.low, active: clk.active };
        } else L.clock = null;
        // bring-in marker (stud) and the cards replaced in each draw (draw games)
        if (p.bring_in) {
          g.beginPath(); g.roundRect(at.x - pw / 2 - 4 + Math.max(26, tag.length * 6.4 + 10) + 3, at.y + ph / 2 - 7, 22, 15, 7);
          g.fillStyle = C.gold; g.fill();
          g.fillStyle = C.ink; g.font = '700 9px system-ui, sans-serif';
          g.fillText('BI', at.x - pw / 2 - 4 + Math.max(26, tag.length * 6.4 + 10) + 14, at.y + ph / 2 + 1);
        }
        if (p.draws && p.draws.length && equity[p.name] === undefined) {
          g.font = '700 9px system-ui, sans-serif';
          const text = p.draws.map(n => (n === 0 ? 'pat' : String(n))).join('·'), dw = Math.max(34, g.measureText('d ' + text).width + 12);
          g.beginPath(); g.roundRect(at.x + pw / 2 - dw + 4 - shift, at.y + ph / 2 - 7, dw, 15, 7);
          g.fillStyle = theme.accent; g.fill();
          g.fillStyle = C.ink;
          g.fillText('d ' + text, at.x + pw / 2 - dw / 2 + 4 - shift, at.y + ph / 2 + 1);
        }
        // equity badge
        if (equity[p.name] !== undefined) {
          const text = `${(equity[p.name] * 100).toFixed(0)}%`;
          const eqDy = w < 520 ? 5 : 0;                             // a narrow table: the badge sits a little lower, so it does not cover the stack figure above it
          g.beginPath(); g.roundRect(at.x + pw / 2 - 36 - shift, at.y + ph / 2 - 7 + eqDy, 40, 15, 7);
          g.fillStyle = theme.accent; g.fill();
          g.fillStyle = C.ink; g.font = '700 10px system-ui, sans-serif';
          g.fillText(text, at.x + pw / 2 - 16 - shift, at.y + ph / 2 + 1 + eqDy);
        }
        // what the seat won (Play tab)
        if (play && payoffs[p.name] > 0) {
          const text = '+' + fmt(payoffs[p.name]);
          g.font = `700 ${m.betFont}px system-ui, sans-serif`;
          const bwid = g.measureText(text).width + 16;
          g.beginPath(); g.roundRect(at.x - bwid / 2 + 8, at.y + ph / 2 + 3, bwid, 17, 8);
          g.fillStyle = C.gold; g.fill();
          g.fillStyle = C.ink; g.fillText(text, at.x + 8, at.y + ph / 2 + 12);
        }
        // bet toward the centre
        if (s.bet > 0.5) {
          const b = this.seatPoint(i, n, m.bet, p.seat);
          g.font = `600 ${m.betFont}px system-ui, sans-serif`;
          const bwid = g.measureText(fmt(s.bet)).width;
          // never over that seat's own cards (the seat at the bottom holds its cards toward the centre): sit beside them instead
          const mark = { x: b.x - 30, y: b.y - 12, w: bwid + 46, h: 24 };
          if (L.cards.length && mark.x < L.box.x + L.box.w && L.box.x < mark.x + mark.w && mark.y < L.box.y + L.box.h && L.box.y < mark.y + mark.h) {
            b.x = L.box.x - bwid - 22; b.y = L.box.y + Math.min(L.box.h, chh) / 2;
            if (b.x < 34) b.x = L.box.x + L.box.w + 36;
          }
          if (w < 600) this.clearOfPot(b, bwid, lay.board);      // a narrow table: a bet chip never sits on the pot label or the board
          this.betBoxes.push({ x: b.x - 30, y: b.y - 12, w: bwid + 38, h: 24 });
          TableArt.pill(g, b.x - 2 - 6, b.y - 11, bwid + 16, 22, 0.5);
          TableArt.chip(g, b.x - 20, b.y - 1, theme.accent, 9, 5, 3);
          g.textAlign = 'left'; g.fillStyle = C.text;
          g.fillText(fmt(s.bet), b.x + 2, b.y + 0.5);
        }
        // last action bubble: above the cards, or under the plate for seats near the top edge
        if (acting) {
          const text = frame.note.replace(p.name + ' ', '').replace(/^·\s*/, '');
          g.font = `600 ${m.bubbleFont}px system-ui, sans-serif`;
          const bwid = g.measureText(text).width + 16, below = Boolean(play) && at.y < m.cy - m.ry * 0.5;
          const byy = below ? at.y + ph / 2 + 16 : at.y - ph / 2 - chh - 6;
          const bx = Math.max(4, Math.min(w - bwid - 4, at.x - bwid / 2));
          g.save();
          g.shadowColor = 'rgba(0,0,0,.4)'; g.shadowBlur = 8 * this.dpr; g.shadowOffsetY = 2 * this.dpr;
          g.beginPath(); g.roundRect(bx, byy - 11, bwid, 22, 11);
          g.fillStyle = p.folded ? C.red : theme.accent; g.fill();
          g.restore();
          g.fillStyle = C.ink; g.textAlign = 'center';
          g.fillText(text, bx + bwid / 2, byy + 0.5);
        }
        });
      });
      this.notify();
    }

    listen(fn) { this.listeners.push(fn); this.lastListen = ''; this.draw(); }

    // Tell the seat buttons where the seats are now (only when something moved or was renamed).
    notify() {
      if (!this.onLayout && !this.listeners.length) return;
      const lay = this.layout(), key = lay ? JSON.stringify(lay.seats.map(s => [s.seat, s.label, s.plate])) + this.w + this.h : '';
      if (this.onLayout && key !== this.lastLay) { this.lastLay = key; this.onLayout(lay); }
      if (this.listeners.length && key !== this.lastListen) {   // more than one page part can follow the seats (players.js)
        this.lastListen = key;
        for (const fn of this.listeners) fn(lay);
      }
    }

    // Play tab: a seat with no chips and no hand this deal is drawn as a quiet empty plate.
    emptySeats(g, theme, m, play) {
      for (const seat of play.out || []) {
        const at = this.seatPoint(0, 0, 1, seat.seat), pw = at.plateW, ph = m.ph;
        g.globalAlpha = 0.5;
        TableArt.rr(g, at.x - pw / 2, at.y - ph / 2, pw, ph, 8);
        g.setLineDash([4, 4]); g.lineWidth = 1; g.strokeStyle = C.muted; g.stroke(); g.setLineDash([]);
        g.textAlign = 'center'; g.fillStyle = C.muted; g.font = `${m.nameFont}px system-ui, sans-serif`;
        let name = seat.label;
        while (g.measureText(name).width > pw - 12 && name.length > 3) name = name.slice(0, -2);
        const note = seat.note === undefined ? 'sitting out' : seat.note;          // a private table's empty chair says "Open seat" and nothing under it
        g.fillText(name === seat.label ? name : name + '…', at.x, note ? at.y - ph / 4 + 1 : at.y + 4);
        if (note) g.fillText(note, at.x, at.y + ph / 4);
        g.globalAlpha = 1;
      }
    }

    card(x, y, cw, ch, face, flip, rot, glow, down, index) {
      const g = this.ctx, theme = this.theme || window.gameTheme(), k = Math.min(1, cw / 46);
      const turn = Math.abs(Math.cos(Math.PI * flip)), up = face && flip > 0.5, rad = Math.max(3, cw * 0.12);
      g.save();
      g.translate(x, y); g.scale(Math.max(turn, 0.03), 1);
      g.shadowColor = 'rgba(0,0,0,.4)'; g.shadowBlur = 14 * k * this.dpr; g.shadowOffsetY = 5 * k * this.dpr;
      TableArt.rr(g, -cw / 2, -ch / 2, cw, ch, rad);
      if (up) {
        const grad = g.createLinearGradient(0, -ch / 2, 0, ch / 2);
        grad.addColorStop(0, '#faf8f2'); grad.addColorStop(1, '#ebe6da');
        g.fillStyle = grad;
      } else g.fillStyle = theme.back1;
      g.fill();
      g.shadowColor = 'transparent'; g.shadowBlur = 0; g.shadowOffsetY = 0;
      if (up) {
        const [symbol, color] = SUIT[face[1]] || ['', C.ink];
        g.fillStyle = color;
        if (index) {          // overlapped in a fan: rank over suit in the left strip, where the next card cannot cover it
          const fs = Math.max(8, Math.min(index * 0.92, ch * 0.3, cw * 0.5)), rank = face[0] === 'T' ? '10' : face[0];
          g.textAlign = 'left';
          g.font = `700 ${Math.round(fs)}px Georgia, serif`;
          g.fillText(rank, -cw / 2 + 2, -ch / 2 + fs * 0.7);
          g.font = `${Math.round(fs)}px Georgia, serif`;
          g.fillText(symbol, -cw / 2 + 2, -ch / 2 + fs * 1.75);
        } else {
          g.textAlign = 'center';
          g.font = `700 ${Math.round(ch * 0.36)}px Georgia, serif`;
          g.fillText(face[0] === 'T' ? '10' : face[0], 0, -ch * 0.2);
          g.font = `${Math.round(ch * 0.36)}px Georgia, serif`;
          g.fillText(symbol, 0, ch * 0.2);
        }
      } else {
        TableArt.cardBack(g, cw, ch, rad, theme);
      }
      if (down && up) {                  // a face-down stud card that is shown here (your own, or any in a replay)
        g.save();
        TableArt.rr(g, -cw / 2, -ch / 2, cw, ch, rad); g.clip();
        g.globalAlpha = 0.16; g.fillStyle = '#1b1330'; g.fillRect(-cw / 2, -ch / 2, cw, ch);
        g.globalAlpha = 1; g.fillStyle = theme.back1; g.fillRect(-cw / 2, ch / 2 - ch * 0.17, cw, ch * 0.17);
        if (cw >= 30) {
          g.fillStyle = '#f3f0e8'; g.font = `700 ${Math.max(7, Math.round(ch * 0.1))}px system-ui, sans-serif`;
          g.textAlign = 'center'; g.fillText('DOWN', 0, ch / 2 - ch * 0.085);
        }
        g.restore();
      }
      g.beginPath(); g.moveTo(-cw / 2 + rad, -ch / 2 + 0.5); g.lineTo(cw / 2 - rad, -ch / 2 + 0.5);
      g.lineWidth = 1; g.strokeStyle = 'rgba(255,255,255,.7)'; g.stroke();
      // flip: thickness edge while edge-on, one light sweep in the last third
      if (flip > 0 && flip < 1) {
        if (turn < 0.4) {
          const w = 2 / Math.max(turn, 0.1);
          g.fillStyle = up ? '#b9b3a4' : theme.back2;
          g.fillRect(flip < 0.5 ? cw / 2 - w : -cw / 2, -ch / 2 + rad * 0.5, w, ch - rad);
        }
        if (up && flip > 0.66) {
          const p = (flip - 0.66) / 0.34, cx = -cw * 0.9 + p * cw * 1.8;
          g.save();
          TableArt.rr(g, -cw / 2, -ch / 2, cw, ch, rad); g.clip();
          const sweep = g.createLinearGradient(cx - cw * 0.3, -ch * 0.3, cx + cw * 0.3, ch * 0.3);
          sweep.addColorStop(0, 'rgba(255,255,255,0)'); sweep.addColorStop(0.5, 'rgba(255,255,255,.55)'); sweep.addColorStop(1, 'rgba(255,255,255,0)');
          g.fillStyle = sweep; g.fillRect(-cw / 2, -ch / 2, cw, ch);
          g.restore();
        }
      }
      if (glow && up) {
        g.lineWidth = 3; g.strokeStyle = C.gold; g.shadowColor = C.gold; g.shadowBlur = 8 * this.dpr;
        TableArt.rr(g, -cw / 2, -ch / 2, cw, ch, rad); g.stroke();
      }
      g.restore();
    }
  }

  window.RingTable = RingTable;
})();
