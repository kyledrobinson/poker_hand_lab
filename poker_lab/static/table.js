'use strict';
/* Canvas 2D poker table for heads-up PokerKit variants: 1 to 6 hole cards, a five-card
   board, blinds, bets, draws and split pots. No libraries. Paints its own rail and felt in
   the colours of the selected game (see theme.js). Follows the system "reduce motion"
   setting by jumping straight to end states. */
(function () {
  const REDUCED = window.matchMedia('(prefers-reduced-motion: reduce)');
  const COARSE = window.matchMedia('(pointer: coarse)');
  // text/muted are a little lighter than the page palette: they sit on felt and on dark pills.
  const C = { text: '#eeeaf7', muted: '#cbc4e0', accent: '#e8c66b', card: '#f3f0e8', ink: '#1b1330',
              red: '#ff9a9a', gold: '#f6e7b0' };
  const SERIF = '"Bodoni MT", Didot, "Bodoni 72", "Playfair Display", Constantia, "Iowan Old Style", Georgia, serif';
  const SUIT = { s: ['♠', '#1b1330'], h: ['♥', '#b3372c'], d: ['♦', '#2a5fa8'], c: ['♣', '#2c7a3d'] };
  const ease = {
    out: t => 1 - Math.pow(1 - t, 3),
    inOut: t => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2),
    back: t => 1 + 2.70158 * Math.pow(t - 1, 3) + 1.70158 * Math.pow(t - 1, 2),
    settle: t => 1 + 1.1 * Math.pow(t - 1, 3) + 0.3 * Math.pow(t - 1, 2),   // travelling cards overshoot a little
    linear: t => t,
  };
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const clamp01 = v => clamp(v, 0, 1);

  // The look of a card face, shared by the table's cards and the small card canvases of the open-face board (PokerTable.paintCard): the paper gradient,
  // then the corner index and the big suit, drawn about the origin of a card cw wide and ch tall.
  function faceGradient(g, ch) {
    const grad = g.createLinearGradient(0, -ch / 2, 0, ch / 2);
    grad.addColorStop(0, '#faf8f2'); grad.addColorStop(1, '#ebe6da');
    return grad;
  }
  function paintIndex(g, face, cw, ch) {
    const [symbol, color] = SUIT[face[1]] || ['', C.ink];
    const rank = face[0] === 'T' ? '10' : face[0];
    // Corner index first: it stays readable when cards are fanned tightly (5- and 6-card games).
    const ix = -cw / 2 + ch * 0.125;
    g.fillStyle = color; g.textAlign = 'center';
    g.font = `700 ${Math.round(ch * 0.2)}px Georgia, serif`;
    g.fillText(rank, ix, -ch / 2 + ch * 0.14);
    g.font = `${Math.round(ch * 0.19)}px Georgia, serif`;
    g.fillText(symbol, ix, -ch / 2 + ch * 0.33);
    g.font = `${Math.round(ch * 0.4)}px Georgia, serif`;
    g.fillText(symbol, cw * 0.1, ch * 0.16);
  }

  class PokerTable {
    constructor(canvas) {
      this.canvas = canvas;
      this.ctx = canvas.getContext('2d');
      this.frame = null;
      this.onCard = null;
      this.theme = window.gameTheme('nlhe');
      this.par = { x: 0, y: 0 };      // parallax shift now / target, -1..1
      this.parT = { x: 0, y: 0 };
      this.hoverCard = null;
      this.onLayout = null;           // called with where the two name pills are, when that changed (the seat buttons follow it)
      this.selected = null;           // 'opp' or 'you': the seat whose panel is open
      this.lastSeats = '';
      this.dpr = 1;
      C.accent = this.theme.accent; C.gold = this.theme.accent2;
      this.reset({ holeCount: 1 });
      new ResizeObserver(() => this.resize()).observe(canvas);
      canvas.addEventListener('click', e => this.click(e));
      canvas.addEventListener('pointermove', e => this.pointer(e));
      canvas.addEventListener('pointerleave', () => this.pointer(null));
      this.resize();
      TableArt.watch(this);
    }

    setTheme(theme) {
      this.theme = theme || window.gameTheme('nlhe');
      C.accent = this.theme.accent; C.gold = this.theme.accent2;
      this.draw();
    }

    // Parallax and hover: fine pointers only, never under reduced motion.
    pointer(event) {
      if (!event || REDUCED.matches || COARSE.matches) {
        this.parT = { x: 0, y: 0 }; this.hoverCard = null; this.kick();
        return;
      }
      const box = this.canvas.getBoundingClientRect();
      const x = event.clientX - box.left, y = event.clientY - box.top;
      this.parT = { x: -clamp((x - box.width / 2) / (box.width / 2), -1, 1), y: -clamp((y - box.height / 2) / (box.height / 2), -1, 1) };
      this.hoverCard = this.live ? this.hitYou(x, y) : null;
      this.kick();
    }

    reset(config) {
      this.config = config;
      this._m = null;
      this.tweens = [];
      this.hole = { you: [], opp: [] };
      this.board = [];
      this.chips = [];
      this.particles = [];
      this.say = {};
      this.banner = null;
      this.live = false;
      this.hoverCard = null;
      this.picking = false;
      this.n = { pot: 0, betYou: 0, betOpp: 0, stackYou: 0, stackOpp: 0 };
      this.kick();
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

    // ---------- animation engine ----------
    kick() { if (this.frame === null) this.frame = requestAnimationFrame(t => this.step(t)); }
    get still() { return REDUCED.matches; }
    wait(ms) { return new Promise(done => setTimeout(done, this.still ? 0 : ms)); }
    tween(target, to, ms, fn) {
      return new Promise(done => {
        if (this.still || ms <= 0) { Object.assign(target, to); this.kick(); done(); return; }
        const from = {};
        for (const key of Object.keys(to)) from[key] = target[key];
        this.tweens.push({ target, from, to, ms, fn: fn || ease.out, start: null, done });
        this.kick();
      });
    }
    step(now) {
      this.frame = null;
      const dt = Math.min(now - (this.last || now), 50);
      this.last = now;
      this.time = now;
      this.tweens = this.tweens.filter(tw => {
        if (tw.start === null) tw.start = now;
        const t = Math.min((now - tw.start) / tw.ms, 1);
        for (const key of Object.keys(tw.to)) tw.target[key] = tw.from[key] + (tw.to[key] - tw.from[key]) * tw.fn(t);
        if (t === 1) tw.done();
        return t < 1;
      });
      this.particles = this.particles.filter(p => {
        p.life -= dt; p.vy += 0.0009 * dt;
        p.x += p.vx * dt; p.y += p.vy * dt; p.spin += p.vs * dt;
        return p.life > 0;
      });
      let moving = false;
      const kp = 1 - Math.exp(-dt / 110);
      for (const axis of ['x', 'y']) {
        const gap = this.parT[axis] - this.par[axis];
        if (Math.abs(gap) > 0.003) { this.par[axis] += gap * kp; moving = true; } else this.par[axis] = this.parT[axis];
      }
      const kh = 1 - Math.exp(-dt / 70);
      for (const card of this.hole.you) {
        const gap = (card === this.hoverCard ? 1 : 0) - card.hov;
        if (Math.abs(gap) > 0.01) { card.hov += gap * kh; moving = true; } else card.hov += gap;
      }
      // selected discards pulse, so keep frames coming while any is lifted
      if (!this.still && this.hole.you.some(card => card.lift > 0.05)) moving = true;
      this.draw();
      if (this.tweens.length || this.particles.length || moving) this.kick(); else this.last = 0;
    }

    // Tell the seat buttons where the two name pills are (only when that changed).
    notifySeats(seats) {
      if (!this.onLayout) return;
      const key = JSON.stringify(seats) + this.w + this.h;
      if (key === this.lastSeats) return;
      this.lastSeats = key;
      this.onLayout(seats);
    }

    // ---------- geometry (computed every frame, so resizing is free) ----------
    // Everything is laid out in pixels from the canvas size, top to bottom: opponent name, opponent
    // cards, a gap (pot, opponent callout, result banner), board, a gap (your callout), your cards,
    // your name. Card size is whatever the height leaves; spare height goes into the two gaps.
    // Below 560px tall the names move onto the rail (and the pot becomes one line) so the cards stay readable.
    metrics() {
      const w = this.w, h = this.h;
      const c = this._m;
      if (c && c.w === w && c.h === h) return c;
      const small = h < 400, tiny = h < 340, plate = h < 560;
      const nameH = plate ? 0 : 22;
      const sz = { call: tiny ? 12 : plate || w < 420 ? 15 : 17, pot: plate ? 30 : 40, bottom: small ? 10 : 20 };
      sz.callH = sz.call + 10;
      const feltTop = 24, feltBottom = h - sz.bottom - 18;
      const y0 = feltTop + 4, y1 = feltBottom - 4;
      const top = y0 + (nameH ? nameH + 3 : 0), bot = y1 - (nameH ? nameH + 3 : 0);
      const narrow = w < 400;                         // a phone: the pot and the opponent's callout cannot share a row, so the gap holds two
      let gapA = narrow ? sz.pot + sz.callH + 12 : sz.pot + 6, gapB = sz.callH + 8;
      const room = bot - top - gapA - gapB;
      let ch = clamp(room / 2.9, 36, 118), bs = 1;
      for (let i = 0; i < 3; i += 1) {
        bs = Math.min(1, (w - 28) / (5 * ch * 0.71 + 24));
        if (this.config.noBoard) bs = 0.45;           // stud and draw games have no board: that band holds the pot and the callouts
        ch = clamp(room / (1.9 + bs), 36, 118);
      }
      const cw = ch * 0.71;
      const extra = Math.max(0, room - ch * (1.9 + bs));
      gapA += extra * 0.5; gapB += extra * 0.5;
      const oppTop = top, oppBottom = oppTop + ch * 0.9;
      const boardTop = oppBottom + gapA, boardBottom = boardTop + ch * bs;
      const youTop = boardBottom + gapB;
      const Y = {
        oppName: plate ? 15 : y0 + nameH / 2, opp: oppTop + ch * 0.45,
        oppLine: narrow ? oppBottom + gapA - sz.callH / 2 - 3 : oppBottom + gapA / 2, pot: narrow ? oppBottom + sz.pot / 2 + 3 : oppBottom + gapA / 2,
        board: boardTop + ch * bs / 2, youLine: boardBottom + gapB / 2,
        you: youTop + ch / 2, youName: plate ? feltBottom + 9 : y1 - nameH / 2,
      };
      this._m = { w, h, cw, ch, boardScale: bs, small, tiny, plate, sz, gapB, bottom: sz.bottom, y: key => Y[key] };
      return this._m;
    }
    place(slot) {
      const m = this.metrics();
      if (slot.kind === 'deck') return { x: Math.min(m.w * 0.93, m.w - 50), y: m.y('pot'), s: 0.8, rot: 0.4 };
      if (slot.kind === 'muck') return { x: Math.max(m.w * 0.07, 50), y: m.y('pot'), s: 0.7, rot: -0.5 };
      if (slot.kind === 'board') {
        const s = m.boardScale, gap = (m.cw + 6) * s;
        const count = this.config.boardCount || 5;
        return { x: m.w / 2 + (slot.i - (count - 1) / 2) * gap, y: m.y('board'), s, rot: 0 };
      }
      const s = slot.side === 'opp' ? 0.9 : 1;
      const n = slot.n, room = Math.min(m.w * (n > 5 ? 0.86 : 0.66), n > 5 ? 600 : 430);
      const gap = n > 1 ? Math.min(m.cw * s * 0.8, (room - m.cw * s) / (n - 1)) : 0;
      // a stud hand's face-down cards sit a little lower than its face-up ones, so the two kinds read apart
      const drop = slot.down ? m.ch * 0.07 : 0;
      return { x: m.w / 2 + (slot.i - (n - 1) / 2) * gap, y: m.y(slot.side) + drop, s, rot: 0 };
    }
    anchor(name) {
      const m = this.metrics(), side = name.endsWith('You') ? 'you' : 'opp';
      if (name === 'pot') return { x: m.w / 2 - Math.min(230, m.w * 0.3), y: m.y('pot') };
      if (name.startsWith('bet')) return { x: m.w / 2 + Math.min(150, m.w * 0.3), y: m.y(side + 'Line') };
      return { x: m.w / 2, y: m.y(side) };
    }

    // ---------- scene steps ----------
    newCard(face) {
      return { from: { kind: 'deck' }, to: { kind: 'deck' }, move: 1, flip: 0, face, alpha: 1, lift: 0, glow: null, dim: 0, hov: 0, pulse: 1 };
    }
    send(card, slot, ms) {
      card.from = card.to; card.to = slot; card.move = 0;
      return this.tween(card, { move: 1 }, ms || 300, ease.settle);
    }
    relayout(side) {
      // Kept cards close up to the left of the full hand's slots, so the replacement cards dealHole() sends to the next slots land
      // beside them. Laying the kept cards out as a hand of their own size put a replacement on top of a kept card after a draw.
      // Pineapple (config.noRefill): nothing is dealt back, so the kept cards are laid out as the hand they now are.
      const cards = this.hole[side], n = this.config.noRefill ? cards.length : Math.max(this.config.holeCount || 0, cards.length);
      return Promise.all(cards.map((card, i) => this.send(card, { kind: 'hole', side, i, n, down: card.down }, 220)));
    }

    // `up` is only given in stud: true for a face-up card, false for a face-down one (yours show on your side, marked).
    async dealHole(side, face, up) {
      const card = this.newCard(face);
      card.side = side; card.up = up;
      card.down = up === false;
      this.hole[side].push(card);
      const total = this.config.holeCount;
      const i = this.hole[side].length - 1;
      await this.send(card, { kind: 'hole', side, i, n: Math.max(total, this.hole[side].length), down: card.down }, 260);
      if (side === 'you' || (up === true && face)) await this.tween(card, { flip: 1 }, 220, ease.inOut);
    }

    async dealBoard(face) {
      const card = this.newCard(face);
      this.board.push(card);
      await this.send(card, { kind: 'board', i: this.board.length - 1 }, 300);
      await this.tween(card, { flip: 1 }, 260, ease.inOut);
    }

    async chip(from, to) {
      const chip = { from, to, move: 0 };
      this.chips.push(chip);
      await this.tween(chip, { move: 1 }, 300, ease.inOut);
      this.chips.splice(this.chips.indexOf(chip), 1);
    }

    callout(side, text, tone) {
      const line = { text, alpha: 0, scale: 0.55, rise: 10, tone: tone || C.accent };
      this.say[side] = line;
      return this.tween(line, { alpha: 1, scale: 1, rise: 0 }, 280, ease.back);
    }

    async putIn(side, amount, text, tone) {
      const key = side === 'you' ? 'You' : 'Opp';
      const pop = text ? this.callout(side, text, tone) : Promise.resolve();
      if (amount > 0) {
        this.tween(this.n, { ['stack' + key]: this.n['stack' + key] - amount }, 260);
        await this.chip('stack' + key, 'bet' + key);
        this.tween(this.n, { ['bet' + key]: this.n['bet' + key] + amount }, 200);
      }
      await pop;
    }

    async collect() {
      const moves = [];
      for (const key of ['You', 'Opp']) {
        if (this.n['bet' + key] > 0.5) moves.push(this.chip('bet' + key, 'pot'));
      }
      if (!moves.length) return;
      const total = this.n.pot + this.n.betYou + this.n.betOpp;
      await Promise.all(moves);
      this.n.betYou = 0; this.n.betOpp = 0;
      await this.tween(this.n, { pot: total }, 220);
      for (const line of Object.values(this.say)) this.tween(line, { alpha: 0 }, 200);
    }

    async fold(side) {
      await this.callout(side, side === 'you' ? 'You fold' : 'Opponent folds', C.red);
      await Promise.all(this.hole[side].map(card => this.tween(card, { dim: 0.6 }, 300)));
    }

    async drawCards(side, discardFaces, count) {
      const cards = this.hole[side];
      const out = side === 'you' ? cards.filter(c => discardFaces.includes(c.face)) : cards.slice(cards.length - count);
      await this.callout(side, count ? `${side === 'you' ? 'You draw' : 'Opponent draws'} ${count}` : `${side === 'you' ? 'You stand' : 'Opponent stands'} pat`, C.text);
      await Promise.all(out.map((card, i) => this.wait(i * 60).then(() => Promise.all([
        this.send(card, { kind: 'muck' }, 280), this.tween(card, { alpha: 0, flip: 0, lift: 0 }, 280)]))));
      this.hole[side] = cards.filter(c => !out.includes(c));
      if (out.length) await this.relayout(side);
    }

    setPicking(on, selected) {
      this.picking = on;
      if (on) for (const line of Object.values(this.say)) this.tween(line, { alpha: 0 }, 160);   // lifted cards need the gap
      for (const card of this.hole.you) this.tween(card, { lift: on && selected.includes(card.face) ? 1 : 0 }, 140);
      this.canvas.classList.toggle('picking', on);
      this.kick();
    }

    async reveal(faces) {
      const cards = this.hole.opp;
      faces.forEach((face, i) => { if (cards[i]) cards[i].face = face; });
      await Promise.all(cards.map((card, i) => card.flip >= 1 ? Promise.resolve() : this.wait(i * 70).then(() => this.tween(card, { flip: 1 }, 320, ease.inOut))));
    }

    highlight(faces, color) {
      for (const card of [...this.hole.you, ...this.hole.opp, ...this.board]) {
        if (!faces.includes(card.face)) continue;
        const fresh = !card.glow;
        card.glow = card.glow && card.glow !== color ? 'both' : color;
        if (fresh) { card.pulse = 0; this.tween(card, { pulse: 1 }, 450, ease.linear); }   // one short scale pulse
      }
      this.kick();
    }

    async result(payoff, stacks) {
      await this.collect();
      const side = payoff > 0 ? 'You' : payoff < 0 ? 'Opp' : null;
      if (side) {
        await Promise.all([0, 1, 2].map(i => this.wait(i * 70).then(() => this.chip('pot', 'stack' + side))));
      }
      for (const line of Object.values(this.say)) this.tween(line, { alpha: 0 }, 200);
      this.tween(this.n, { pot: 0, stackYou: stacks.you, stackOpp: stacks.opp }, 300);
      const amount = Math.abs(payoff);
      const title = payoff > 0 ? 'You win' : payoff < 0 ? 'You lose' : 'Split pot';
      this.banner = {
        tone: payoff > 0 ? 'win' : payoff < 0 ? 'lose' : 'even', subAlpha: 0,
        sub: payoff === 0 ? 'chips returned' : `${payoff > 0 ? '+' : '−'}${amount} chip${amount === 1 ? '' : 's'}`,
        letters: [...title].map(ch => ({ ch, alpha: 0, drop: -20, scale: 1.5 })),
      };
      const letters = this.banner.letters.map((letter, i) =>
        this.wait(i * 45).then(() => this.tween(letter, { alpha: 1, drop: 0, scale: 1 }, 340, ease.back)));
      if (payoff > 0 && !this.still) this.burst();
      await Promise.all(letters);
      await this.tween(this.banner, { subAlpha: 1 }, 240);
    }

    burst() {
      const x = this.w / 2, y = this.metrics().y('pot');
      for (let i = 0; i < 60; i += 1) {
        const angle = Math.random() * Math.PI * 2, speed = 0.08 + Math.random() * 0.34;
        this.particles.push({ x, y, vx: Math.cos(angle) * speed, vy: Math.sin(angle) * speed - 0.2,
          size: 3 + Math.random() * 5, spin: Math.random() * 6, vs: (Math.random() - 0.5) * 0.02,
          life: 900 + Math.random() * 700, color: [C.accent, C.gold, C.card][i % 3] });
      }
      this.kick();
    }

    click(event) {
      if (!this.picking || !this.onCard) return;
      const box = this.canvas.getBoundingClientRect();
      const card = this.hitYou(event.clientX - box.left, event.clientY - box.top);
      if (card) this.onCard(card.face);
    }

    // Your hole card under (x, y), allowing for the current parallax shift and any selected lift.
    hitYou(x, y) {
      const m = this.metrics();
      for (const card of [...this.hole.you].reverse()) {
        if (card.alpha < 0.5) continue;
        const p = this.place(card.to);
        const cx = p.x + this.par.x * 7, cy = p.y + this.par.y * 7 - card.lift * 16;
        if (Math.abs(x - cx) <= m.cw * p.s / 2 && Math.abs(y - cy) <= m.ch * p.s / 2 + 8) return card;
      }
      return null;
    }

    // ---------- drawing ----------
    layer(depth, fn) {
      const g = this.ctx;
      g.save();
      g.translate(this.par.x * depth, this.par.y * depth);
      fn();
      g.restore();
    }

    draw() {
      const g = this.ctx, m = this.metrics(), th = this.theme;
      if (!m.w) return;
      const G = TableArt.geom(m.w, m.h, 240, m.bottom);
      g.clearRect(0, 0, m.w, m.h);
      g.textBaseline = 'middle';
      TableArt.stage(g, this, m.w, m.h, this.dpr, th, G);
      // The theme name sits at the middle of an empty table; during a hand it stays only where a
      // gap clear of every card can hold it (never when the felt is short).
      const wmY = !this.live ? G.fy + G.fh / 2 : (!m.plate && m.gapB >= 34 ? m.y('youLine') : undefined);
      this.layer(2, () => TableArt.decor(g, th, G, wmY));
      if (!this.live) return;

      // pot and its chips (board depth); the banner takes this place at the end of a hand
      this.layer(4, () => {
        if (this.banner) return;
        const a = this.anchor('pot'), value = Math.round(this.n.pot), ph = m.sz.pot;
        const count = Math.min(m.plate ? 4 : 6, value > 0 ? 1 + Math.floor(Math.log2(value + 1)) : 0);
        for (let i = 0; i < count; i += 1) this.chipAt(a.x, a.y + 8 - i * 4);
        g.textAlign = 'left';
        if (m.plate) {
          g.font = '10px system-ui, sans-serif';
          const lw = g.measureText('Pot').width;
          g.font = '600 14px system-ui, sans-serif';
          const vw = g.measureText(String(value)).width;
          TableArt.pill(g, a.x + 14, a.y - ph / 2, lw + vw + 26, ph, 0.5);
          g.fillStyle = C.muted; g.font = '10px system-ui, sans-serif';
          g.fillText('Pot', a.x + 22, a.y + 0.5);
          g.fillStyle = C.text; g.font = '600 14px system-ui, sans-serif';
          g.fillText(String(value), a.x + 28 + lw, a.y + 0.5);
          return;
        }
        g.font = '11px system-ui, sans-serif';
        const lw = g.measureText('Pot').width;
        g.font = '600 20px system-ui, sans-serif';
        const vw = g.measureText(String(value)).width;
        TableArt.pill(g, a.x + 14, a.y - 20, Math.max(lw, vw) + 18, 40, 0.5);
        g.fillStyle = C.muted; g.font = '11px system-ui, sans-serif';
        g.fillText('Pot', a.x + 23, a.y - 9);
        g.fillStyle = C.text; g.font = '600 20px system-ui, sans-serif';
        g.fillText(String(value), a.x + 23, a.y + 9);
      });

      // board
      this.layer(4, () => { for (const card of this.board) this.cardAt(card, m); });

      // seats: names, dealer button, bets, callouts, hole cards
      const seats = {};
      this.layer(7, () => {
        for (const side of ['opp', 'you']) {
          const key = side === 'you' ? 'You' : 'Opp', y = m.y(side + 'Name');
          const label = `${side === 'you' ? 'You' : (this.oppLabel || 'Opponent')}  ·  ${Math.round(this.n['stack' + key])}`;
          g.font = `600 ${m.plate ? 11 : 12}px system-ui, sans-serif`;
          g.textAlign = 'center';
          const lw = g.measureText(label).width, nh = m.plate ? 16 : 22;
          TableArt.pill(g, m.w / 2 - lw / 2 - 12, y - nh / 2, lw + 24, nh, 0.5);
          seats[side] = { x: m.w / 2 - lw / 2 - 12, y: y - nh / 2, w: lw + 24, h: nh, text: label };
          if (this.selected === side) {
            TableArt.rr(g, m.w / 2 - lw / 2 - 15, y - nh / 2 - 3, lw + 30, nh + 6, nh / 2 + 3);
            g.lineWidth = 2.5; g.strokeStyle = C.gold; g.setLineDash([5, 3]); g.stroke(); g.setLineDash([]);
          }
          g.fillStyle = C.text;
          g.fillText(label, m.w / 2, y + 0.5);
          if (this.config.button === side) {
            const x = m.w / 2 + lw / 2 + 24;
            g.beginPath(); g.arc(x, y, m.plate ? 8 : 9, 0, Math.PI * 2); g.fillStyle = C.card; g.fill();
            g.fillStyle = C.ink; g.font = '700 10px system-ui, sans-serif'; g.fillText('D', x, y + 0.5);
          }
        }
        for (const side of ['opp', 'you']) {
          const key = side === 'you' ? 'You' : 'Opp', bet = Math.round(this.n['bet' + key]);
          if (bet > 0) {
            const a = this.anchor('bet' + key);
            this.chipAt(a.x, a.y);
            g.font = '600 15px system-ui, sans-serif';
            const bw = g.measureText(String(bet)).width;
            TableArt.pill(g, a.x + 14, a.y - 12, bw + 16, 24, 0.5);
            g.textAlign = 'left'; g.fillStyle = C.text;
            g.fillText(String(bet), a.x + 22, a.y + 1);
          }
          const line = this.say[side];
          if (line && line.alpha > 0.01) {
            g.save();
            g.translate(m.w / 2, m.y(side + 'Line') + line.rise);
            g.scale(line.scale, line.scale);
            g.globalAlpha = clamp01(line.alpha);
            g.textAlign = 'center';
            const size = m.sz.call;
            g.font = `600 ${size}px system-ui, sans-serif`;
            const tw = g.measureText(line.text).width;
            TableArt.pill(g, -tw / 2 - 14, -m.sz.callH / 2, tw + 28, m.sz.callH, 0.55);
            g.fillStyle = line.tone;
            g.fillText(line.text, 0, 0.5);
            g.restore();
          }
        }
        for (const card of [...this.hole.opp, ...this.hole.you]) this.cardAt(card, m);
      });
      this.notifySeats(seats);

      // chips in flight
      this.layer(9, () => {
        for (const chip of this.chips) {
          const a = this.anchor(chip.from), b = this.anchor(chip.to);
          const arc = this.still ? 0 : -Math.sin(Math.PI * chip.move) * 10;
          this.chipAt(a.x + (b.x - a.x) * chip.move, a.y + (b.y - a.y) * chip.move + arc);
        }
      });

      this.layer(4, () => {
        if (this.banner) this.drawBanner(m.w / 2, m.y('pot'), m);
        for (const p of this.particles) {
          g.save();
          g.globalAlpha = clamp01(p.life / 500);
          g.translate(p.x, p.y); g.rotate(p.spin);
          g.fillStyle = p.color;
          g.fillRect(-p.size / 2, -p.size / 2, p.size, p.size * 0.6);
          g.restore();
        }
      });
    }

    // One compact line in the gap between the opponent's cards and the board: "You win  +99 chips".
    drawBanner(x, y, m) {
      const g = this.ctx, b = this.banner;
      const size = m.tiny ? 20 : m.plate ? 24 : this.w < 420 ? 26 : 30;
      const subSize = m.tiny ? 12 : 14;
      g.font = `400 ${size}px ${SERIF}`;
      const gap = size * 0.06;
      const widths = b.letters.map(l => g.measureText(l.ch).width + gap);
      const titleW = widths.reduce((a, c) => a + c, 0);
      g.font = `600 ${subSize}px system-ui, sans-serif`;
      const subW = g.measureText(b.sub).width, sep = 14;
      const total = titleW + sep + subW;
      const ph = m.sz.pot;
      const seen = Math.max(...b.letters.map(l => clamp01(l.alpha)));
      g.save();
      g.globalAlpha = seen;
      TableArt.pill(g, x - total / 2 - 18, y - ph / 2, total + 36, ph, 0.55);
      g.restore();
      const stops = b.tone === 'win' ? [[0, C.accent], [0.5, '#ffffff'], [1, C.gold]]
        : b.tone === 'lose' ? [[0, C.red], [1, '#d9c2bd']] : [[0, C.text], [1, C.muted]];
      let cursor = x - total / 2;
      b.letters.forEach((letter, i) => {
        g.save();
        g.globalAlpha = clamp01(letter.alpha);
        g.translate(cursor + widths[i] / 2, y - size * 0.06 + letter.drop);
        g.scale(letter.scale, letter.scale);
        const left = (x - total / 2 - (cursor + widths[i] / 2)) / letter.scale;
        const fill = g.createLinearGradient(left, 0, left + titleW / letter.scale, 0);
        stops.forEach(([at, color]) => fill.addColorStop(at, color));
        g.fillStyle = fill;
        g.shadowColor = 'rgba(0,0,0,.5)'; g.shadowBlur = 12 * this.dpr;
        g.font = `400 ${size}px ${SERIF}`;
        g.textAlign = 'center';
        g.fillText(letter.ch, 0, 0);
        g.restore();
        cursor += widths[i];
      });
      g.globalAlpha = b.subAlpha;
      g.textAlign = 'left';
      g.font = `600 ${subSize}px system-ui, sans-serif`;
      g.fillStyle = C.text;
      g.fillText(b.sub, x - total / 2 + titleW + sep, y + 0.5);
      g.globalAlpha = 1;
    }

    chipAt(x, y) { TableArt.chip(this.ctx, x, y, C.accent, 11, 6, 4); }

    cardAt(card, m) {
      const g = this.ctx, dpr = this.dpr, th = this.theme;
      const a = this.place(card.from), b = this.place(card.to), t = card.move;
      const flying = t < 1 && !this.still;
      // shallow arc, a little scale-up and a few degrees of tilt while travelling
      const dist = Math.hypot(b.x - a.x, b.y - a.y), swing = flying ? Math.sin(Math.PI * clamp01(t)) : 0;
      const hop = -Math.min(18, dist * 0.2) * swing;
      const x = a.x + (b.x - a.x) * t, y = a.y + (b.y - a.y) * t + hop - card.lift * 16 - card.hov * 8;
      const pulse = 1 + 0.08 * Math.sin(Math.PI * clamp01(card.pulse));
      const s = (a.s + (b.s - a.s) * t) * (1 + 0.08 * swing) * pulse;
      const rot = a.rot + (b.rot - a.rot) * t + swing * 0.09 * (b.x >= a.x ? 1 : -1);
      const cw = m.cw * s, ch = m.ch * s, rad = 7 * s;
      const turn = Math.abs(Math.cos(Math.PI * card.flip));
      const face = card.flip > 0.5 && card.face;
      const lifted = card.lift > 0.05, hoverMix = card.hov;
      g.save();
      g.globalAlpha = card.alpha;
      g.translate(x, y); g.rotate(rot); g.scale(Math.max(turn, 0.02), 1);
      g.shadowColor = `rgba(0,0,0,${0.38 + 0.2 * hoverMix})`;
      g.shadowBlur = (14 + 10 * hoverMix) * dpr; g.shadowOffsetY = (5 + 4 * hoverMix) * dpr;
      TableArt.rr(g, -cw / 2, -ch / 2, cw, ch, rad);
      if (face) g.fillStyle = faceGradient(g, ch);
      else g.fillStyle = th.back1;
      g.fill();
      g.shadowColor = 'transparent'; g.shadowBlur = 0; g.shadowOffsetY = 0;
      if (face) {
        paintIndex(g, card.face, cw, ch);
      } else {
        TableArt.cardBack(g, cw, ch, rad, th);
      }
      // lighter top edge
      g.beginPath(); g.moveTo(-cw / 2 + rad, -ch / 2 + 0.5); g.lineTo(cw / 2 - rad, -ch / 2 + 0.5);
      g.lineWidth = 1; g.strokeStyle = 'rgba(255,255,255,.7)'; g.stroke();
      // flip: thickness edge while edge-on, one light sweep in the last third
      if (card.flip > 0 && card.flip < 1) {
        if (turn < 0.4) {
          const side = card.flip < 0.5 ? 1 : -1, w = 2 / Math.max(turn, 0.1);
          g.fillStyle = face ? '#b9b3a4' : th.back2;
          g.fillRect(side > 0 ? cw / 2 - w : -cw / 2, -ch / 2 + rad * 0.5, w, ch - rad);
        }
        if (face && card.flip > 0.66) {
          const p = (card.flip - 0.66) / 0.34;
          g.save();
          TableArt.rr(g, -cw / 2, -ch / 2, cw, ch, rad); g.clip();
          const cx = -cw * 0.9 + p * cw * 1.8;
          const sweep = g.createLinearGradient(cx - cw * 0.3, -ch * 0.3, cx + cw * 0.3, ch * 0.3);
          sweep.addColorStop(0, 'rgba(255,255,255,0)'); sweep.addColorStop(0.5, 'rgba(255,255,255,.55)'); sweep.addColorStop(1, 'rgba(255,255,255,0)');
          g.fillStyle = sweep; g.fillRect(-cw / 2, -ch / 2, cw, ch);
          g.restore();
        }
      }
      if (card.down && face && card.side === 'you') {
        // your own face-down stud card: shown to you, but marked so it is never mistaken for an up card
        g.save();
        TableArt.rr(g, -cw / 2, -ch / 2, cw, ch, rad); g.clip();
        g.globalAlpha = card.alpha * 0.16; g.fillStyle = '#1b1330';
        g.fillRect(-cw / 2, -ch / 2, cw, ch);
        g.globalAlpha = card.alpha;
        g.fillStyle = th.back1; g.fillRect(-cw / 2, ch / 2 - ch * 0.16, cw, ch * 0.16);
        g.fillStyle = '#f3f0e8'; g.font = `700 ${Math.max(8, Math.round(ch * 0.1))}px system-ui, sans-serif`;
        g.textAlign = 'center'; g.fillText('DOWN', 0, ch / 2 - ch * 0.08);
        g.restore();
      }
      if (card.dim > 0) {
        g.globalAlpha = card.alpha * card.dim; g.fillStyle = '#0e0c16';
        TableArt.rr(g, -cw / 2, -ch / 2, cw, ch, rad); g.fill();
        g.globalAlpha = card.alpha;
      }
      if (lifted) {
        // selected for discard: slow accent pulse (1.6s) and a check badge
        const wave = this.still ? 0.8 : 0.65 + 0.35 * Math.sin(((this.time || 0) / 1600) * Math.PI * 2);
        g.globalAlpha = card.alpha * card.lift;
        g.lineWidth = 3; g.strokeStyle = C.accent;
        g.shadowColor = C.accent; g.shadowBlur = (6 + 14 * wave) * dpr;
        TableArt.rr(g, -cw / 2, -ch / 2, cw, ch, rad); g.stroke();
        g.shadowColor = 'transparent'; g.shadowBlur = 0;
        const bx = cw / 2 - 4, by = -ch / 2 + 4;
        g.beginPath(); g.arc(bx, by, 10, 0, Math.PI * 2);
        g.fillStyle = C.accent; g.fill();
        g.lineWidth = 1.5; g.strokeStyle = C.ink; g.stroke();
        g.beginPath(); g.moveTo(bx - 4.5, by + 0.5); g.lineTo(bx - 1, by + 4); g.lineTo(bx + 5, by - 3.5);
        g.lineWidth = 2.2; g.lineCap = 'round'; g.lineJoin = 'round'; g.strokeStyle = C.ink; g.stroke();
        g.lineCap = 'butt';
        g.globalAlpha = card.alpha;
      }
      if (card.glow) {
        g.globalAlpha = 1; g.lineWidth = 3.5;
        g.strokeStyle = card.glow === 'both' ? '#ffffff' : card.glow;
        g.shadowColor = g.strokeStyle; g.shadowBlur = 12 * dpr;
        TableArt.rr(g, -cw / 2, -ch / 2, cw, ch, rad); g.stroke();
      }
      g.restore();
    }
  }

  /* A card on a canvas of its own (the open-face board, ofc.js): `face` is 'As' style, or null for the back of a card in the colours of `theme`
     (window.gameTheme(key)). Same paper, index and suits as the table's cards; the canvas is cw x ch = 0.71 : 1 whatever size it is shown at. */
  PokerTable.paintCard = function (canvas, face, theme) {
    const w = 106, h = 150, g = canvas.getContext('2d');
    canvas.width = w; canvas.height = h;
    const rad = h * 0.06, th = theme || window.gameTheme('nlhe');
    g.save();
    g.translate(w / 2, h / 2);
    window.TableArt.rr(g, -w / 2 + 1, -h / 2 + 1, w - 2, h - 2, rad);
    if (face) {
      g.fillStyle = faceGradient(g, h);
      g.fill();
      paintIndex(g, face, w, h);
      g.beginPath(); g.moveTo(-w / 2 + rad, -h / 2 + 1.5); g.lineTo(w / 2 - rad, -h / 2 + 1.5);
      g.lineWidth = 1; g.strokeStyle = 'rgba(255,255,255,.7)'; g.stroke();
      window.TableArt.rr(g, -w / 2 + 1, -h / 2 + 1, w - 2, h - 2, rad);
      g.lineWidth = 1.5; g.strokeStyle = 'rgba(40,30,70,.28)'; g.stroke();
    } else {
      window.TableArt.cardBack(g, w - 2, h - 2, rad, th);
    }
    g.restore();
  };
  PokerTable.COLORS = C;
  window.PokerTable = PokerTable;
})();
