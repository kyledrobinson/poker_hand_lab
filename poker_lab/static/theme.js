'use strict';
/* Per-game table themes plus the shared canvas painting helpers used by table.js and ring.js
   (table base, felt decoration, chips, card backs). Loads before both. */
(function () {
  // ---------- colour maths ----------
  const hex2rgb = h => { const n = parseInt(h.slice(1), 16); return [n >> 16, (n >> 8) & 255, n & 255]; };
  const rgb2hex = c => '#' + c.map(v => Math.round(Math.max(0, Math.min(255, v))).toString(16).padStart(2, '0')).join('');
  const mixc = (a, b, k) => a.map((v, i) => v + (b[i] - v) * k);
  const lin = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
  const lum = c => 0.2126 * lin(c[0]) + 0.7152 * lin(c[1]) + 0.0722 * lin(c[2]);
  const contrast = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
  const BLACK = [8, 6, 16], WHITE = [255, 255, 255], INK = [27, 19, 48];
  // mix toward black until the luminance is at most maxL
  function darkenTo(c, maxL) {
    let k = 0, out = c;
    while (lum(out) > maxL && k < 1) { k += 0.03; out = mixc(c, BLACK, k); }
    return out;
  }
  const desat = (c, k) => { const g = lum(c) * 255; return mixc(c, [g, g, g], k); };

  // ---------- game palettes ----------
  // flow = the four pigments the page field and the table felt are painted with.
  const PALETTES = [
    ['default', 'Iridescent cloud', '#EAF4FC #1E50A2 #F09199 #895B8A'],
    ['nlhe', 'Iridescent cloud', '#EAF4FC #1E50A2 #F09199 #895B8A'],
    ['sd', 'Casino green', '#EAF7EC #1F7A4D #E6C65B #0B3B2C'],
    ['plo', 'Lagoon', '#E6FBFF #0E6BA8 #2EC4B6 #0B2545'],
    ['plo5', 'Orchid', '#F6E9FF #5B3FA8 #D16BA5 #2B1B5A'],
    ['plo6', 'Solar flare', '#FFF1D6 #F25C54 #F7B267 #6A0572'],
    ['cour', 'Orchid', '#F6E9FF #5B3FA8 #D16BA5 #2B1B5A'],
    ['cour8', 'Plum lagoon', '#F1EAFF #5B3FA8 #2EC4B6 #1E1B4B'],
    ['plo8', 'Electric tide', '#E8FBFF #2563EB #22D3EE #1E1B4B'],
    ['bigo', 'Sunset', '#FFE8D6 #F4845F #F9C74F #5A189A'],
    ['lhe', 'Harbor blue', '#E8F1FB #2B5FAE #F0B45C #14264A'],
    ['lo8', 'Glacier', '#E7F7FA #1F7F9A #F28F6B #12304A'],
    ['td27', 'Pewter lime', '#F0F5E6 #4F7A2E #D8B24F #1F2F17'],
    ['dramaha', 'Rose gold', '#FDECEF #B76E79 #E8B4A0 #5D2E46'],
    ['pine', 'Golden hour', '#FFF4DB #C98A1B #F2C14E #3B2A14'],
    ['cpine', 'Citrus', '#F2FBE3 #6F9A1E #E9C46A #2E3B12'],
    ['lpine', 'Sage', '#EDF6EE #4C8C6A #D9C27B #1F3B2D'],
    // the limit (f) and pot-limit (p) versions of the three Pineapple games keep their game's colours
    ['fpine', 'Golden hour', '#FFF4DB #C98A1B #F2C14E #3B2A14'],
    ['fcpine', 'Citrus', '#F2FBE3 #6F9A1E #E9C46A #2E3B12'],
    ['flpine', 'Sage', '#EDF6EE #4C8C6A #D9C27B #1F3B2D'],
    ['ppine', 'Golden hour', '#FFF4DB #C98A1B #F2C14E #3B2A14'],
    ['pcpine', 'Citrus', '#F2FBE3 #6F9A1E #E9C46A #2E3B12'],
    ['plpine', 'Sage', '#EDF6EE #4C8C6A #D9C27B #1F3B2D'],
    ['stud', 'Casino green', '#EAF7EC #1F7A4D #E6C65B #0B3B2C'],
    ['stud8', 'Twin harbor', '#E9F5FB #1E6FA8 #F2B35E #0D2B45'],
    ['razz', 'Smoked amber', '#FFF3DD #C2692A #E9B872 #4A1F12'],
    ['badugi', 'Plum smoke', '#F4EAF7 #7B3F98 #E58FB4 #2A1245'],
    ['badacey', 'Teal ember', '#E6FAF6 #0F8B8D #F29E4C #0F3D3E'],
    ['badeucy', 'Cobalt rose', '#ECF1FF #3A56C7 #F2748C #1B1F4D'],
    ['kuhn', 'Mint ice', '#EFFFF8 #1B9A7A #7BDFC0 #114B5F'],
    ['leduc', 'Midnight bloom', '#E9E6FF #3D348B #B388EB #191D32'],
    ['concept', 'Open table', '#EEF3F6 #2F6F8F #E0B25C #3C4A5E'],
  ];
  // Table fields derived from the pigments: felt from the two deepest, darkened so ivory cards and
  // white labels stay readable; rail a desaturated dark; accent the warm or light pigment that
  // passes 4.5:1 with #1B1330 on it.
  function derive(key, name, flowHex) {
    const flow = flowHex.split(' ');
    const [c1, c2, c3, c4] = flow.map(hex2rgb);
    const felt2 = darkenTo(mixc(c4, BLACK, 0.2), 0.035);
    const felt1 = darkenTo(mixc(c2, c4, 0.4), 0.07);
    const rail2 = desat(darkenTo(mixc(c4, BLACK, 0.4), 0.014), 0.55);
    const rail1 = mixc(rail2, [205, 205, 222], 0.13);
    const accent = [c3, c1].find(c => contrast(c, INK) >= 4.5) || c1;
    const back1 = darkenTo(mixc(c2, c4, 0.25), 0.05);
    const blobs = [darkenTo(mixc(c2, BLACK, 0.1), 0.125), darkenTo(mixc(c4, BLACK, 0.1), 0.045), darkenTo(mixc(c3, c4, 0.45), 0.105), darkenTo(mixc(c2, c4, 0.5), 0.02)];
    return Object.freeze({
      key, name, flow: Object.freeze(flow),
      felt1: rgb2hex(felt1), felt2: rgb2hex(felt2), rail1: rgb2hex(rail1), rail2: rgb2hex(rail2),
      accent: rgb2hex(accent), accent2: rgb2hex(mixc(accent, WHITE, 0.5)),
      back1: rgb2hex(back1), back2: rgb2hex(mixc(back1, BLACK, 0.45)),
      blobs: Object.freeze(blobs.map(rgb2hex)),
    });
  }
  const THEMES = {};
  for (const [key, name, flow] of PALETTES) THEMES[key] = derive(key, name, flow);
  window.GAME_THEMES = THEMES;
  window.gameTheme = key => THEMES[key] || THEMES.nlhe;

  // ---------- day and night ----------
  const root = document.documentElement;
  let mode = 'day';
  try { if (localStorage.getItem('phl-theme') === 'night') mode = 'night'; } catch (e) { /* storage unavailable */ }
  const meta = document.querySelector('meta[name="color-scheme"]');
  const applyMode = () => { root.dataset.theme = mode; if (meta) meta.content = mode === 'night' ? 'dark' : 'light'; };
  applyMode();
  let paletteKey = 'default';

  // --game tints the selected game pill and focus rings: a deepened pigment in day mode, the
  // bright accent at night. --game-ink is whichever of white or the night ink reads on it.
  function gameVars() {
    const theme = THEMES[paletteKey] || THEMES.default, f = theme.flow.map(hex2rgb);
    let fill, ink, second;
    if (mode === 'night') {
      fill = hex2rgb(theme.accent);
      for (let k = 0; contrast(fill, hex2rgb('#100E1F')) < 4.5 && k < 1; k += 0.05) fill = mixc(fill, WHITE, 0.05);
      ink = '#100E1F'; second = f[0];
    } else {
      fill = f[1];
      for (let k = 0; contrast(fill, WHITE) < 4.5 && k < 1; k += 0.03) fill = mixc(fill, BLACK, 0.06);
      ink = '#FFFFFF'; second = f[2];
    }
    root.style.setProperty('--game', rgb2hex(fill));
    root.style.setProperty('--game-ink', ink);
    root.style.setProperty('--game2', rgb2hex(second));
  }

  // ---------- the flow field ----------
  const REDUCED = window.matchMedia('(prefers-reduced-motion: reduce)');
  const NIGHT_BG = hex2rgb('#100E1F'), DAY_BG = hex2rgb('#EAF4FC');
  // pigment index, radius (fraction of the long side), centre, drift amplitude, period (s), phase,
  // strength by day and by night. Different periods keep the field from ever repeating visibly.
  const BLOBS = [
    { c: 1, r: 0.60, x: 0.16, y: 0.22, ax: 0.20, ay: 0.16, p: 73, ph: 0.0, day: 0.38, night: 0.62 },
    { c: 2, r: 0.52, x: 0.84, y: 0.26, ax: 0.16, ay: 0.20, p: 58, ph: 1.7, day: 0.80, night: 0.46 },
    { c: 3, r: 0.58, x: 0.58, y: 0.90, ax: 0.24, ay: 0.10, p: 89, ph: 3.1, day: 0.40, night: 0.60 },
    { c: 0, r: 0.46, x: 0.50, y: 0.46, ax: 0.30, ay: 0.22, p: 41, ph: 4.4, day: 0.95, night: 0.16 },
    { c: 1, r: 0.40, x: 0.92, y: 0.86, ax: 0.14, ay: 0.14, p: 67, ph: 2.3, day: 0.26, night: 0.50 },
  ];
  const flow = {
    canvas: null, g: null, w: 0, h: 0, raf: 0, last: 0, t0: performance.now(),
    cur: THEMES.default.flow.map(hex2rgb), night: mode === 'night' ? 1 : 0,
    from: null, to: null, fromNight: 0, toNight: 0, start: 0,
  };
  const DURATION = 1200;
  const smooth = t => t * t * (3 - 2 * t);

  function sizeFlow() {
    const c = flow.canvas;
    if (!c) return;
    const cssW = c.clientWidth || window.innerWidth, cssH = c.clientHeight || window.innerHeight;
    const w = Math.max(24, Math.min(320, Math.round(cssW / 6))), h = Math.max(24, Math.round(w * cssH / cssW));
    if (w !== flow.w || h !== flow.h) { c.width = flow.w = w; c.height = flow.h = h; }
    paintFlow(performance.now());
  }

  // Advance the cross-fade; returns true while it is still moving.
  function advance(now) {
    if (!flow.to) return false;
    const t = Math.min(1, (now - flow.start) / DURATION), k = smooth(t);
    flow.cur = flow.from.map((c, i) => mixc(c, flow.to[i], k));
    flow.night = flow.fromNight + (flow.toNight - flow.fromNight) * k;
    if (t >= 1) { flow.cur = flow.to; flow.night = flow.toNight; flow.to = null; }
    return true;
  }

  function paintFlow(now) {
    const g = flow.g;
    if (!g) return;
    advance(now);
    const w = flow.w, h = flow.h, n = flow.night, long = Math.max(w, h);
    const time = REDUCED.matches ? 0 : (now - flow.t0) / 1000;
    const wash = mixc(flow.cur[0], NIGHT_BG, n);
    g.globalCompositeOperation = 'source-over';
    g.fillStyle = rgb2hex(wash); g.fillRect(0, 0, w, h);
    for (const b of BLOBS) {
      const p = flow.cur[b.c];
      const dayCol = mixc(wash, p, b.day);
      const nightCol = mixc(NIGHT_BG, mixc(p, BLACK, 0.25), b.night);
      const col = mixc(dayCol, nightCol, n);
      const a = 2 * Math.PI * time / b.p + b.ph;
      const cx = (b.x + b.ax * Math.sin(a)) * w, cy = (b.y + b.ay * Math.cos(a * 0.8 + b.ph)) * h, R = b.r * long;
      const grad = g.createRadialGradient(cx, cy, 0, cx, cy, R);
      const rgb = col.map(Math.round).join(',');
      grad.addColorStop(0, `rgba(${rgb},.95)`);
      grad.addColorStop(0.35, `rgba(${rgb},.62)`);
      grad.addColorStop(0.7, `rgba(${rgb},.16)`);
      grad.addColorStop(1, `rgba(${rgb},0)`);
      g.fillStyle = grad; g.fillRect(0, 0, w, h);
    }
  }

  // 30 fps at most, paused while the tab is hidden; one static frame under reduced motion.
  function loop(now) {
    flow.raf = 0;
    if (document.hidden || REDUCED.matches) return;
    if (now - flow.last >= 33) { flow.last = now; paintFlow(now); }
    flow.raf = requestAnimationFrame(loop);
  }
  function runFlow() {
    if (!flow.raf && !document.hidden && !REDUCED.matches && flow.g) flow.raf = requestAnimationFrame(loop);
  }
  function retarget() {
    const theme = THEMES[paletteKey] || THEMES.default;
    flow.from = flow.cur; flow.fromNight = flow.night;
    flow.to = theme.flow.map(hex2rgb); flow.toNight = mode === 'night' ? 1 : 0;
    flow.start = performance.now();
    if (REDUCED.matches) { flow.start = 0; paintFlow(performance.now()); } else runFlow();
  }

  window.setFlowPalette = key => {
    const next = THEMES[key] ? key : 'default';
    if (next === paletteKey && !flow.to) return;
    paletteKey = next;
    gameVars();
    retarget();
  };

  function setMode(next, remember) {
    mode = next;
    applyMode();
    if (remember) { try { localStorage.setItem('phl-theme', mode); } catch (e) { /* ignore */ } }
    gameVars();
    syncToggle();
    retarget();
  }
  function syncToggle() {
    const button = document.getElementById('theme-toggle');
    if (!button) return;
    button.setAttribute('aria-label', mode === 'night' ? 'Switch to day mode' : 'Switch to night mode');
    const icon = button.querySelector('span');
    if (icon) icon.textContent = mode === 'night' ? '☀' : '☾';
  }

  function initFlow() {
    flow.canvas = document.getElementById('flow');
    if (flow.canvas) {
      flow.g = flow.canvas.getContext('2d');
      flow.night = mode === 'night' ? 1 : 0;
      sizeFlow();
      window.addEventListener('resize', sizeFlow);
      document.addEventListener('visibilitychange', () => { if (!document.hidden) runFlow(); });
      REDUCED.addEventListener('change', () => { paintFlow(performance.now()); runFlow(); });
      runFlow();
    }
    const button = document.getElementById('theme-toggle');
    if (button) button.addEventListener('click', () => setMode(mode === 'night' ? 'day' : 'night', true));
    syncToggle();
    gameVars();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initFlow); else initFlow();

  // ---------- helpers ----------
  const IVORY = '#f3f0e8';
  // mix a #rrggbb colour toward white (f > 0) or black (f < 0)
  function shade(hex, f) {
    const n = parseInt(hex.slice(1), 16), t = f < 0 ? 0 : 255, k = Math.abs(f);
    const mix = c => Math.round(c + (t - c) * k);
    return `rgb(${mix(n >> 16)},${mix((n >> 8) & 255)},${mix(n & 255)})`;
  }
  function rr(g, x, y, w, h, r) { g.beginPath(); g.roundRect(x, y, w, h, Math.max(0, Math.min(r, w / 2, h / 2))); }

  // Rail outer rectangle: hugs the canvas with room below for the drop shadow.
  function geom(w, h, maxR, bottom) {
    const x = 10, y = 6, gw = w - 20, gh = h - y - bottom, t = 18;
    return { x, y, w: gw, h: gh, r: Math.min(gw / 2, gh / 2, maxR), t,
      fx: x + t, fy: y + t, fw: gw - 2 * t, fh: gh - 2 * t, fr: Math.max(10, Math.min(gw / 2, gh / 2, maxR) - t) };
  }

  // Static layer under the felt flow: shadow, dark frosted rail with a fine light edge, felt base.
  function paintUnder(g, theme, G, dpr) {
    const s = dpr || 1;
    g.save();
    rr(g, G.x, G.y, G.w, G.h, G.r);
    g.shadowColor = 'rgba(8,6,20,.38)'; g.shadowBlur = 12 * s; g.shadowOffsetY = 5 * s;
    g.fillStyle = theme.rail2; g.fill();
    g.restore();
    const rail = g.createLinearGradient(0, G.y, 0, G.y + G.h);
    rail.addColorStop(0, theme.rail1); rail.addColorStop(1, theme.rail2);
    rr(g, G.x, G.y, G.w, G.h, G.r); g.fillStyle = rail; g.fill();
    const sheen = g.createLinearGradient(0, G.y, 0, G.y + G.h * 0.55);
    sheen.addColorStop(0, 'rgba(255,255,255,.12)'); sheen.addColorStop(1, 'rgba(255,255,255,0)');
    g.fillStyle = sheen; g.fill();
    // fine light edge on the outside of the rail
    const edge = g.createLinearGradient(0, G.y, 0, G.y + G.h);
    edge.addColorStop(0, 'rgba(255,255,255,.55)'); edge.addColorStop(0.5, 'rgba(255,255,255,.14)'); edge.addColorStop(1, 'rgba(255,255,255,.22)');
    rr(g, G.x + 0.5, G.y + 0.5, G.w - 1, G.h - 1, G.r - 0.5); g.lineWidth = 1; g.strokeStyle = edge; g.stroke();
    // lip where the rail meets the felt: light along the upper edge, dark along the lower edge
    const lip = g.createLinearGradient(0, G.fy, 0, G.fy + G.fh);
    lip.addColorStop(0, 'rgba(255,255,255,.30)'); lip.addColorStop(0.4, 'rgba(255,255,255,.04)');
    lip.addColorStop(0.65, 'rgba(0,0,0,.22)'); lip.addColorStop(1, 'rgba(0,0,0,.6)');
    rr(g, G.fx - 1, G.fy - 1, G.fw + 2, G.fh + 2, G.fr + 1); g.lineWidth = 2; g.strokeStyle = lip; g.stroke();
    // felt base: radial gradient, centre slightly above the middle
    rr(g, G.fx, G.fy, G.fw, G.fh, G.fr);
    g.save();
    g.translate(G.fx + G.fw / 2, G.fy + G.fh * 0.47);
    g.scale(1, G.fh / G.fw);
    const felt = g.createRadialGradient(0, 0, 0, 0, 0, G.fw * 0.6);
    felt.addColorStop(0, theme.felt1); felt.addColorStop(1, theme.felt2);
    g.fillStyle = felt; g.fill();
    g.restore();
  }

  // Static layer over the felt flow: inner shadow along the top edge of the felt.
  function paintOver(g, theme, G, dpr) {
    const s = dpr || 1;
    g.save();
    rr(g, G.fx, G.fy, G.fw, G.fh, G.fr); g.clip();
    g.beginPath();
    g.rect(G.fx - 80, G.fy - 80, G.fw + 160, G.fh + 160);
    g.roundRect(G.fx, G.fy, G.fw, G.fh, G.fr);
    g.shadowColor = 'rgba(0,0,0,.6)'; g.shadowBlur = 26 * s; g.shadowOffsetY = 10 * s;
    g.fillStyle = '#000'; g.fill('evenodd');
    g.restore();
  }

  // Felt blobs: centre, drift, radius (fraction of felt width), period in seconds, phase.
  const FELT = [
    { x: 0.22, y: 0.38, ax: 0.16, ay: 0.20, r: 0.46, p: 47, ph: 0.0, a: 0.95 },
    { x: 0.78, y: 0.30, ax: 0.14, ay: 0.22, r: 0.42, p: 61, ph: 2.1, a: 0.85 },
    { x: 0.55, y: 0.82, ax: 0.22, ay: 0.12, r: 0.40, p: 83, ph: 4.0, a: 0.80 },
    { x: 0.45, y: 0.50, ax: 0.26, ay: 0.20, r: 0.30, p: 39, ph: 5.2, a: 0.55 },
  ];
  // Slow soft blobs in the game's deeper pigments, clipped to the felt: liquid colour under glass.
  function feltFlow(g, theme, G) {
    const t = REDUCED.matches ? 0 : performance.now() / 1000;
    g.save();
    rr(g, G.fx, G.fy, G.fw, G.fh, G.fr); g.clip();
    FELT.forEach((b, i) => {
      const a = 2 * Math.PI * t / b.p + b.ph;
      const cx = G.fx + G.fw * (b.x + b.ax * Math.sin(a)), cy = G.fy + G.fh * (b.y + b.ay * Math.cos(a * 0.8 + b.ph));
      const rgb = hexRgb(theme.blobs[i % theme.blobs.length]);
      g.save();
      g.translate(cx, cy);
      g.scale(1, Math.max(0.35, G.fh / G.fw) * 1.5);
      const R = b.r * G.fw;
      const grad = g.createRadialGradient(0, 0, 0, 0, 0, R);
      grad.addColorStop(0, `rgba(${rgb},${b.a})`); grad.addColorStop(0.5, `rgba(${rgb},${b.a * 0.45})`); grad.addColorStop(1, `rgba(${rgb},0)`);
      g.fillStyle = grad; g.fillRect(-R, -R, 2 * R, 2 * R);
      g.restore();
    });
    g.restore();
  }
  const hexRgb = hex => { const n = parseInt(hex.slice(1), 16); return `${n >> 16},${(n >> 8) & 255},${n & 255}`; };

  // Cached static layers; callers pass themselves as owner.
  function layers(owner, w, h, dpr, theme, G) {
    const key = [w, h, dpr, theme.key].join('|');
    if (!owner._base || owner._base.key !== key) {
      const make = fn => {
        const canvas = document.createElement('canvas');
        canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
        const g = canvas.getContext('2d');
        g.setTransform(dpr, 0, 0, dpr, 0, 0);
        fn(g, theme, G, dpr);
        return canvas;
      };
      owner._base = { key, under: make(paintUnder), over: make(paintOver) };
    }
    return owner._base;
  }

  // Rail, felt, flowing colour, inner shadow: in that order.
  function stage(g, owner, w, h, dpr, theme, G) {
    const l = layers(owner, w, h, dpr, theme, G);
    if (!l.under.width || !l.under.height) return;      // a felt with no size yet (hidden, or mid-resize): drawing a zero-size layer throws
    g.drawImage(l.under, 0, 0, w, h);
    feltFlow(g, theme, G);
    g.drawImage(l.over, 0, 0, w, h);
  }

  // The felt flows at 15 fps while its canvas is on screen and the page is visible. Static under
  // reduced motion. One shared timer for every table.
  const watched = new Set();
  let timer = 0, lastTick = 0;
  function tick(now) {
    timer = 0;
    if (document.hidden || REDUCED.matches) return;
    let any = false;
    for (const owner of watched) if (owner.onScreen) any = true;
    if (!any) return;
    if (now - lastTick >= 66) { lastTick = now; for (const owner of watched) if (owner.onScreen) owner.draw(); }
    timer = requestAnimationFrame(tick);
  }
  function wake() { if (!timer && !document.hidden && !REDUCED.matches) timer = requestAnimationFrame(tick); }
  document.addEventListener('visibilitychange', wake);
  REDUCED.addEventListener('change', () => { for (const owner of watched) if (owner.onScreen) owner.draw(); wake(); });
  function watch(owner) {
    watched.add(owner);
    owner.onScreen = false;
    new IntersectionObserver(entries => {
      owner.onScreen = entries[entries.length - 1].isIntersecting;
      if (owner.onScreen) { owner.draw(); wake(); }
    }).observe(owner.canvas);
  }

  // Betting line and watermark (the layers that move a little in parallax).
  function decor(g, theme, G, wmY) {
    const cx = G.fx + G.fw / 2, cy = G.fy + G.fh / 2;
    rr(g, cx - G.fw * 0.36, cy - G.fh * 0.36, G.fw * 0.72, G.fh * 0.72, G.fr * 0.72);
    g.lineWidth = 1; g.strokeStyle = 'rgba(255,255,255,.06)'; g.stroke();
    if (G.w >= 420 && wmY !== undefined && 'letterSpacing' in g) {
      g.save();
      g.font = '400 22px "Bodoni MT", Didot, "Bodoni 72", "Playfair Display", Constantia, "Iowan Old Style", Georgia, serif';
      g.textAlign = 'center'; g.textBaseline = 'middle';
      g.fillStyle = 'rgba(255,255,255,.10)';
      g.fillText(theme.name, cx, wmY);
      g.restore();
    }
  }

  // Short cylinder: ellipse top, darker side band, three dashes on the face.
  function chip(g, x, y, color, rx, ry, side) {
    rx = rx || 11; ry = ry || 6; side = side === undefined ? 4 : side;
    const dark = shade(color, -0.5);
    g.beginPath();
    g.ellipse(x, y + side, rx, ry, 0, 0, Math.PI);
    g.lineTo(x - rx, y);
    g.ellipse(x, y, rx, ry, 0, Math.PI, Math.PI * 2);
    g.closePath();
    const body = g.createLinearGradient(x - rx, 0, x + rx, 0);
    body.addColorStop(0, shade(color, -0.35)); body.addColorStop(0.5, shade(color, -0.55)); body.addColorStop(1, shade(color, -0.7));
    g.fillStyle = body; g.fill();
    g.lineWidth = 1; g.strokeStyle = 'rgba(0,0,0,.55)'; g.stroke();
    g.beginPath(); g.ellipse(x, y, rx, ry, 0, 0, Math.PI * 2);
    const top = g.createLinearGradient(x - rx, y - ry, x + rx, y + ry);
    top.addColorStop(0, shade(color, 0.3)); top.addColorStop(1, color);
    g.fillStyle = top; g.fill();
    g.lineWidth = 1; g.strokeStyle = dark; g.stroke();
    g.lineWidth = Math.max(1.4, rx * 0.17); g.strokeStyle = 'rgba(255,255,255,.85)'; g.lineCap = 'round';
    for (let i = 0; i < 3; i += 1) {
      const a = -Math.PI / 2 + i * (Math.PI * 2 / 3) + 0.5;
      g.beginPath();
      g.moveTo(x + Math.cos(a) * rx * 0.58, y + Math.sin(a) * ry * 0.58);
      g.lineTo(x + Math.cos(a) * rx * 0.88, y + Math.sin(a) * ry * 0.88);
      g.stroke();
    }
    g.lineCap = 'butt';
  }

  // Card back centred on the origin: diagonal pattern in back1/back2, thin ivory inner border.
  function cardBack(g, cw, ch, rad, theme) {
    rr(g, -cw / 2, -ch / 2, cw, ch, rad);
    g.fillStyle = theme.back1; g.fill();
    g.save(); g.clip();
    g.strokeStyle = theme.back2; g.lineWidth = Math.max(2, ch * 0.045);
    const step = Math.max(5, ch * 0.095);
    for (let i = -ch; i < ch * 2; i += step) {
      g.beginPath(); g.moveTo(-cw / 2 + i, -ch / 2); g.lineTo(-cw / 2 + i - ch, ch / 2); g.stroke();
    }
    const shine = g.createLinearGradient(-cw / 2, -ch / 2, cw / 2, ch / 2);
    shine.addColorStop(0, 'rgba(255,255,255,.12)'); shine.addColorStop(0.5, 'rgba(255,255,255,0)'); shine.addColorStop(1, 'rgba(0,0,0,.18)');
    g.fillStyle = shine; g.fillRect(-cw / 2, -ch / 2, cw, ch);
    g.restore();
    const ins = Math.max(2, cw * 0.09);
    g.save();
    g.globalAlpha *= 0.85;
    g.lineWidth = Math.max(1, cw * 0.028); g.strokeStyle = IVORY;
    rr(g, -cw / 2 + ins, -ch / 2 + ins, cw - 2 * ins, ch - 2 * ins, Math.max(2, rad - ins * 0.6));
    g.stroke();
    g.restore();
  }

  // Translucent dark pill behind canvas text so it reads on any felt colour.
  function pill(g, x, y, w, h, alpha) {
    rr(g, x, y, w, h, h / 2);
    g.fillStyle = `rgba(14,12,22,${alpha === undefined ? 0.55 : alpha})`; g.fill();
  }

  window.TableArt = { IVORY, shade, rr, geom, stage, watch, decor, chip, cardBack, pill };
})();
