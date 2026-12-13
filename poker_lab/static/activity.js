'use strict';
/* Active time (docs/HUD_SPEC.md, stage A). A second counts only while this page is visible AND there was pointer, key, wheel or touch
   input in the last 60 seconds. Every 15 seconds (and when the tab changes or the page is hidden) the seconds counted since the last beat
   go to /api/activity/beat with the area, the finer tool and the game: nothing typed, no coordinates, no addresses. The server checks the
   names against a fixed list, caps a beat at 20 seconds and will not count more time than has really passed.
   The clock is a function, `Activity.useClock(fn)`, so a check can advance time without waiting. */
(function () {
  const IDLE_MS = 60000, BEAT_MS = 15000, SUSPEND_MS = 5000;
  const AREA_OF = { research: 'learn', play: 'play', hands: 'hands', design: 'design', 'solver-tab': 'solver', library: 'experiments', rules: 'rules', hud: 'hud' };
  const GAME = /^[A-Za-z0-9_.-]{0,40}$/;
  let clock = () => Date.now(), injected = false;
  let lastTick = clock(), lastInput = clock(), lastBeat = clock(), carry = 0;
  let tracking = true, ready = false, failures = 0, pausedUntil = 0, sending = Promise.resolve();
  const pending = new Map();                                // "area|tool|game" -> whole seconds counted and not yet sent

  const shown = id => { const e = document.getElementById(id); return Boolean(e) && !e.closest('[hidden]'); };

  function where() {
    const quiz = window.ReadQuiz ? window.ReadQuiz.studying() : null;      // time with the between-hands card open is practice: study time, under the game of that hand
    if (quiz !== null && quiz !== undefined) return { area: 'hands', tool: 'practice', game: quiz };
    const parts = location.hash.slice(1).split('?')[0].split('/');
    const area = AREA_OF[parts[0]] || 'learn';
    let tool = '', game = '';
    if (parts[0] === 'goals') return { area: 'learn', tool: 'goals', game };
    if (area === 'play') {
      tool = shown('tourney-strip') ? 'tournament' : shown('mix-strip') ? 'mixed' : 'cash';
      if (typeof variantKey === 'string' && GAME.test(variantKey)) game = variantKey;
    } else if (area === 'hands') {
      tool = shown('import-panel') ? 'import' : shown('practice') ? 'practice' : shown('hand-viewer') ? 'replay' : 'review';
    } else if (area === 'design') {
      tool = shown('dz-table') ? 'table' : 'build';
    } else if (area === 'solver') {
      tool = window.SolverNav ? window.SolverNav.current() : '';
      if (tool === 'solved' && shown('sd-node')) tool = 'tree';
      if (tool === 'drills' && shown('dr-run')) {
        const kind = document.getElementById('drills').dataset.kind;
        if (/^[a-z]+$/.test(kind || '')) tool = 'drills-' + kind;
      }
    }
    return { area, tool, game };
  }

  const active = now => document.visibilityState === 'visible' && now - lastInput <= IDLE_MS;
  const touch = () => { lastInput = clock(); };
  for (const name of ['pointerdown', 'pointermove', 'keydown', 'wheel', 'touchstart']) window.addEventListener(name, touch, { passive: true, capture: true });

  function tick() {
    const now = clock();
    let dt = now - lastTick;
    lastTick = now;
    if (dt < 0) dt = 0;
    if (!injected && dt > SUSPEND_MS) dt = 0;                // the computer was asleep, or the timer was frozen: that is not time spent here
    if (tracking && active(now)) {
      carry += dt;
      const whole = Math.floor(carry / 1000);
      if (whole > 0) {
        carry -= whole * 1000;
        const w = where(), key = [w.area, w.tool, w.game].join('|');
        pending.set(key, (pending.get(key) || 0) + whole);
      }
    } else if (!tracking) {
      carry = 0;
    }
    if (now - lastBeat >= BEAT_MS) flush(false);
  }

  function flush(leaving) {
    lastBeat = clock();
    if (!tracking || !pending.size) { pending.clear(); return sending; }
    const batch = [...pending.entries()];
    pending.clear();
    if (clock() < pausedUntil) return sending;                // after repeated failures the seconds are dropped, never re-sent: time cannot pile up
    const send = () => Promise.all(batch.map(([key, seconds]) => {
      const [area, tool, game] = key.split('|');
      return fetch('/api/activity/beat', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ area, tool, game, seconds: Math.min(20, seconds) }), keepalive: Boolean(leaving) })
        .then(r => { if (!r.ok) throw new Error('refused'); failures = 0; return r.json(); })
        .then(out => { if (out && out.tracking === false) tracking = false; })
        .catch(() => { failures += 1; if (failures >= 3) pausedUntil = clock() + 300000; });
    }));
    sending = sending.then(send, send).then(() => { window.dispatchEvent(new Event('activity-beat')); });
    return sending;
  }

  async function status() {
    try {
      const r = await fetch('/api/activity/status', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
      if (!r.ok) return null;
      const out = await r.json();
      tracking = out.tracking !== false;
      ready = true;
      return out;
    } catch (e) { return null; }
  }

  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') { tick(); flush(true); } else { lastTick = clock(); } });
  window.addEventListener('pagehide', () => { tick(); flush(true); });
  window.addEventListener('hashchange', () => { tick(); flush(false); });
  setInterval(() => { if (!injected) tick(); }, 1000);
  status();

  window.Activity = {
    useClock(fn) { clock = fn; injected = true; lastTick = lastInput = lastBeat = clock(); carry = 0; },
    tick, flush: () => { tick(); return flush(false); }, status,
    where,
    pendingSeconds: () => [...pending.values()].reduce((a, b) => a + b, 0),
    isTracking: () => tracking,
    async setTracking(on) {
      const r = await fetch('/api/activity/track', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ on: Boolean(on) }) });
      const out = await r.json();
      if (!r.ok) throw new Error(out.error || 'Could not change the setting');
      tracking = out.tracking !== false;
      if (!tracking) { pending.clear(); carry = 0; }
      return out;
    },
  };
})();
