'use strict';
/* The compute engine setting (Automatic / Pure Python / NumPy / GPU), shown in "Solve this hand" and as a Solver tab tool with the
   GPU self-test button. Text only (textContent); nothing from the server is ever put in as HTML. */
(function () {
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const DTYPES = [['', 'Default for the engine'], ['float64', 'float64 (exact, the same numbers as pure Python)'], ['float32', 'float32 (faster, a little less precise)'], ['compact', 'Compact (float32 with a 16-bit stored state: about half the state memory; the exploitability stops improving at about 0.01% of the pot)']];
  const FALLBACK_SETTINGS = [['auto', 'Automatic'], ['python', 'Pure Python'], ['numpy', 'NumPy (CPU)'], ['gpu', 'GPU (CuPy)']];

  function installedText(info) {
    const a = info.available || {};
    const bits = [`Python ${a.python || '?'}`, a.numpy ? `NumPy ${a.numpy} installed` : (a.numpy_disabled_by_env ? 'NumPy switched off (PHL_NO_NUMPY)' : 'NumPy not installed')];
    if (a.gpu) bits.push(`GPU: ${a.gpu.name || 'found'}`);
    else bits.push(a.cupy ? `CuPy ${a.cupy} installed, no usable GPU found` : 'CuPy (GPU) not installed');
    if (a.error) bits.push(a.error);
    return bits.join(' · ');
  }
  const selftestText = (info) => (info.selftest && info.selftest.text) || 'GPU self-test: not run.';

  // controls: {engine, dtype} selects plus a status paragraph inside `root`. Returns {values, update}.
  function build(root, onChange) {
    const wrap = mk('div', undefined, 'cmp-box');
    const row = mk('div', undefined, 'form-row');
    const engLabel = mk('label', 'Compute engine ');
    const eng = mk('select'); eng.id = `${root.id}-engine`;
    for (const [v, t] of FALLBACK_SETTINGS) { const o = mk('option', t); o.value = v; eng.append(o); }
    engLabel.append(eng);
    const dtLabel = mk('label', 'Number type ');
    const dt = mk('select'); dt.id = `${root.id}-dtype`;
    for (const [v, t] of DTYPES) { const o = mk('option', t); o.value = v; dt.append(o); }
    dtLabel.append(dt);
    row.append(engLabel, dtLabel);
    const installed = mk('p', '', 'fine'); installed.id = `${root.id}-installed`;
    const test = mk('p', '', 'fine'); test.id = `${root.id}-selftest`;
    const note = mk('p', '', 'fine'); note.id = `${root.id}-note`;
    wrap.append(row, installed, test, note);
    root.replaceChildren(wrap);
    const saved = window.prefs ? window.prefs.get('solve.engine', 'auto') : 'auto';
    const savedType = window.prefs ? window.prefs.get('solve.dtype', '') : '';
    eng.value = FALLBACK_SETTINGS.some(s => s[0] === saved) ? saved : 'auto';
    dt.value = DTYPES.some(s => s[0] === savedType) ? savedType : '';
    const changed = () => {
      if (window.prefs) { window.prefs.set('solve.engine', eng.value); window.prefs.set('solve.dtype', dt.value); }
      if (onChange) onChange();
    };
    eng.addEventListener('change', changed);
    dt.addEventListener('change', changed);
    return {
      eng, dt,
      // What a request carries. In server mode the administrator decides, so nothing is sent.
      values() { return eng.disabled ? {} : { engine: eng.value, ...(dt.value ? { dtype: dt.value } : {}) }; },
      update(info) {
        if (!info) return;
        const fixed = !!info.chosen_by_admin;
        if (Array.isArray(info.settings) && info.settings.length) {
          const keep = eng.value;
          eng.replaceChildren(...info.settings.map(s => { const o = mk('option', s.label); o.value = s.value; return o; }));
          eng.value = info.settings.some(s => s.value === keep) ? keep : 'auto';
        }
        if (fixed) eng.value = info.setting || 'auto';
        eng.disabled = fixed; dt.disabled = fixed;
        installed.textContent = installedText(info);
        test.textContent = selftestText(info);
        note.textContent = fixed ? 'On this site the administrator chooses the engine and the number type; they are not set here.' : '';
      },
    };
  }

  // ---- "Solve this hand": the setting and the plan line
  const Compute = { build, text: { installed: installedText, selftest: selftestText } };
  window.Compute = Compute;

  // ---- the Solver tab tool
  function mountTool() {
    const art = document.getElementById('compute-engine');
    if (!art) return;
    const settingsBox = document.getElementById('ce-settings');
    const run = document.getElementById('ce-run');
    const msg = document.getElementById('ce-msg');
    const log = document.getElementById('ce-log');
    const reportBox = document.getElementById('ce-report');
    const checks = document.getElementById('ce-checks');
    const ctl = build(settingsBox);
    let timer = null;

    async function refresh() {
      try { ctl.update(await api('solve/compute', ctl.values())); } catch (err) { msg.textContent = err.message; }
    }
    ctl.eng.addEventListener('change', refresh);

    function paint(st) {
      const running = st.state === 'running';
      run.disabled = running;
      log.textContent = (st.log || []).join('\n');
      log.hidden = !(st.log || []).length;
      const r = st.report;
      const verdict = r && r.verdict ? (r.verdict.passed ? 'passed' : 'FAILED') : 'no verdict';
      if (running) msg.textContent = `The GPU self-test is running (${Math.round(st.seconds || 0)} s so far). It takes a few minutes.`;
      else if (st.state === 'finished') msg.textContent = st.exit_code === 0 ? 'The self-test finished.' : `The self-test did not pass${r && r.verdict && r.verdict.reason ? `: ${r.verdict.reason}` : ''}. Details below.`;
      else if (r) msg.textContent = `Last self-test: ${verdict}${r.finished ? `, finished ${r.finished}` : ''}.`;
      else msg.textContent = 'The self-test has not been run.';
      reportBox.textContent = r ? (r.error ? `${r.text}\n\n${r.error}` : r.text) : '';
      reportBox.hidden = !r;
      checks.replaceChildren();
      if (r) for (const c of r.checks || []) checks.append(mk('li', `${c.passed ? 'Passed' : 'FAILED'}: ${c.what || c.name}`));
    }
    async function poll() {
      clearTimeout(timer);
      try {
        const st = await api('solve/gpu-status', {});
        paint(st);
        if (st.state === 'running') timer = setTimeout(poll, 2000); else refresh();
      } catch (err) { msg.textContent = err.message; }
    }
    run.addEventListener('click', async () => {
      run.disabled = true; msg.textContent = 'Starting the self-test…';
      try { paint(await api('solve/gpu-check', {})); timer = setTimeout(poll, 1500); } catch (err) { msg.textContent = err.message; run.disabled = false; }
    });
    const onShow = () => { if (!art.hidden) { refresh(); poll(); } else clearTimeout(timer); };
    new MutationObserver(onShow).observe(art, { attributes: true, attributeFilter: ['hidden'] });
    onShow();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mountTool); else mountTool();
})();
