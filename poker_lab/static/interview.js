'use strict';
/* Design tab, "Describe your game": one question at a time. Each answer is turned by the server (interview.py) into
   limits on the builder's real fields or into ranking weights for the generator, and the running summary on the right says
   which. The end either fills the builder exactly or asks the generator for games that fit. All text uses textContent. */
(function () {
  const st = { questions: [], step: 0, answers: {}, res: null, built: null, seq: 0, timer: null, loaded: '' };
  const RULE_FIELDS = ['hole_cards', 'use', 'pot', 'betting', 'draw', 'players', 'small_blind', 'big_blind', 'ante', 'stack_bb'];
  const FAMILY_FIELDS = ['family', 'down_start', 'up_start', 'up_streets', 'last_card', 'ranking', 'bring', 'bring_in', 'small_bet', 'big_bet',
    'big_bet_from', 'bet_cap', 'cards', 'draws', 'max_draw'];
  // The questions of the kind of game being described: the answer to the first one decides which of the others are asked.
  const familyNow = () => st.answers.family || 'board';
  const asked = () => st.questions.filter(q => (q.families || ['board', 'stud', 'draw']).includes(familyNow()));
  const end = () => asked().length;
  const REDUCE = window.matchMedia('(prefers-reduced-motion: reduce)');

  function status(text, kind) {
    $('iv-status').className = 'dz-status' + (kind ? ' ' + kind : '');
    $('iv-status').textContent = text;
  }
  function remember() { window.prefs.set('interview.state', { step: st.step, answers: st.answers }); }

  // ---------- one question ----------
  function renderStep() {
    const last = st.step >= end();
    $('iv-end').hidden = !last;
    $('iv-fieldset').hidden = last;
    $('iv-next').hidden = last;
    $('iv-back').disabled = st.step === 0;
    $('iv-bar').max = end();
    $('iv-bar').value = Math.min(st.step, end());
    $('iv-progress').textContent = last ? 'All questions seen' : `Question ${st.step + 1} of ${end()}`;
    if (last) { renderEnd(); return; }
    const q = asked()[st.step];
    $('iv-q').textContent = q.text;
    $('iv-why').textContent = 'Why we ask: ' + q.why;
    const holder = $('iv-choices');
    if (q.kind === 'text') {
      const value = st.answers[q.id] || {};
      const name = el('input'), pitch = el('textarea');
      name.id = 'iv-name'; name.maxLength = 60; name.value = value.name || ''; name.autocomplete = 'off';
      pitch.id = 'iv-pitch'; pitch.maxLength = 400; pitch.rows = 3; pitch.value = value.pitch || '';
      const set = () => { const v = { name: name.value, pitch: pitch.value }; if (v.name.trim() || v.pitch.trim()) st.answers[q.id] = v; else delete st.answers[q.id]; answered(); };
      name.oninput = pitch.oninput = set;
      const a = el('label', 'Name (optional)'), b = el('label', 'One-sentence pitch (optional)');
      a.append(name); b.append(pitch);
      holder.replaceChildren(a, b, el('p', 'Leave both empty for no preference: the name is then made from the rules.', 'fine'));
    } else {
      const multi = q.kind === 'multi';
      const chosen = multi ? (st.answers[q.id] || []) : [st.answers[q.id] || 'none'];
      holder.replaceChildren(...q.choices.filter(c => !(multi && c.id === 'none') && (!c.families || c.families.includes(familyNow()) || c.id === 'none')).map(c => {
        const label = el('label', undefined, 'iv-choice');
        const input = el('input');
        input.type = multi ? 'checkbox' : 'radio';
        input.name = 'iv-' + q.id;
        input.value = c.id;
        input.checked = chosen.includes(c.id);
        input.onchange = () => {
          if (multi) {
            const now = [...holder.querySelectorAll('input:checked')].map(i => i.value);
            if (now.length) st.answers[q.id] = now; else delete st.answers[q.id];
          } else if (c.id === 'none') delete st.answers[q.id]; else st.answers[q.id] = c.id;
          answered();
        };
        const text = el('span');
        text.append(el('strong', c.label), el('small', c.rule));
        label.append(input, text);
        return label;
      }));
    }
    (REDUCE.matches ? $('iv-q') : $('iv-q')).focus({ preventScroll: true });
  }
  function answered() {
    remember();
    clearTimeout(st.timer);
    st.timer = setTimeout(resolve, 150);
  }
  async function resolve() {
    const seq = ++st.seq;
    try {
      const res = await api('interview/resolve', { answers: st.answers, count: Number($('iv-count').value) || 12 });
      if (seq !== st.seq) return;
      st.res = res;
      st.answers = res.answers;
      renderSummary();
      if (st.step >= end()) renderEnd();
    } catch (e) { if (seq === st.seq) status(e.message, 'bad'); }
  }
  function renderSummary() {
    const res = st.res;
    $('iv-summary').replaceChildren(...res.summary.map(row => {
      const li = el('li');
      li.append(el('strong', row.answer), el('span', row.question, 'iv-q'), el('span', '→ ' + row.rule, 'iv-rule'));
      return li;
    }));
    $('iv-empty').hidden = res.summary.length > 0;
    $('iv-conflict').hidden = !res.conflicts.length;
    $('iv-conflict').textContent = res.conflicts.join(' ');
  }

  // ---------- the end ----------
  function renderEnd() {
    const res = st.res;
    if (!res) { resolve(); return; }
    const ok = res.ok && res.concept;
    $('iv-end-text').textContent = ok
      ? `These answers fit “${res.concept.name}”. ${res.defaults.length} field${res.defaults.length === 1 ? ' is' : 's are'} left open by your answers and filled as listed below.`
      : res.conflicts.join(' ') + ' Go back and change one of them.';
    $('iv-defaults').replaceChildren(...(ok ? res.defaults.map(d => el('li', `${d.label}: ${d.value} (${d.reason})`)) : []));
    $('iv-build').disabled = !ok;
    $('iv-generate').disabled = !ok;
    $('iv-generate').textContent = `Show me ${Number($('iv-count').value) || 12} games that fit`;
  }
  $('iv-count').addEventListener('input', () => { renderEnd(); });
  $('iv-build').onclick = async () => {
    const res = st.res;
    if (!res || !res.concept) return;
    status('Filling the builder…');
    try {
      const valid = await window.designForm.apply(res.concept);
      st.built = { concept: res.concept, answers: JSON.parse(JSON.stringify(st.answers)) };
      window.designForm.focusForm();
      status(valid ? `Built “${res.concept.name}” in the form below. It is exactly what your answers say; change anything there, test it, play it or submit it.`
        : 'The form was filled but the builder says it cannot be played; see its message.', valid ? 'good' : 'bad');
    } catch (e) { status(e.message, 'bad'); }
  };
  $('iv-generate').onclick = async () => {
    const res = st.res;
    if (!res || !res.ok) return;
    const count = Number($('iv-count').value);
    if (!(count >= 5 && count <= 40)) { status('How many games must be from 5 to 40.', 'bad'); $('iv-count').focus(); return; }
    status('Asking the generator…');
    try {
      const out = await api('interview/resolve', { answers: st.answers, count });
      await window.generatorForm.runFrom(out, count, st.answers);
      status(`The generator is running with these limits${Object.keys(out.prefs).length ? ' and these ranking weights' : ''}. Progress and results are in “Generate concepts” below.`, 'good');
    } catch (e) { status(e.message, 'bad'); }
  };

  // ---------- navigation ----------
  $('iv-next').onclick = () => { st.step = Math.min(end(), st.step + 1); remember(); renderStep(); if (st.step >= end()) resolve(); };
  $('iv-back').onclick = () => { st.step = Math.max(0, st.step - 1); remember(); renderStep(); };
  function open() {
    $('iv-intro').hidden = true;
    $('iv-flow').hidden = false;
    st.step = Math.min(st.step, end());
    renderStep();
    resolve();
  }
  function leave() {
    $('iv-flow').hidden = true;
    $('iv-intro').hidden = false;
    $('iv-intro-text').textContent = 'You skipped the questions. The form below works on its own; you can come back to them at any time.';
    $('iv-start').textContent = Object.keys(st.answers).length ? 'Continue the questions' : 'Start the questions';
    $('dz-name').focus({ preventScroll: true });
  }
  $('iv-start').onclick = () => { open(); };
  $('iv-skip').onclick = leave;
  $('iv-leave').onclick = leave;

  // Reopen the answers behind a saved concept or an earlier generator run.
  document.addEventListener('interview:load', e => {
    const { answers, name } = e.detail;
    if (!answers || !Object.keys(answers).length) return;
    st.answers = JSON.parse(JSON.stringify(answers));
    st.step = 0;
    st.built = null;
    remember();
    $('iv-intro').hidden = false;
    $('iv-flow').hidden = true;
    $('iv-intro-text').textContent = `The answers behind “${name}” are loaded. Start the questions to look at them and change any.`;
    $('iv-start').textContent = 'Review the answers';
    resolve();
  });

  // The answers behind the builder form, while it still holds what they built.
  const same = (a, b) => RULE_FIELDS.concat(FAMILY_FIELDS).every(f => a[f] === b[f]) && (a.button || 'rotate') === (b.button || 'rotate')
    && (b.button !== 'winner' || (a.streak_wins === b.streak_wins && a.streak_big_blind === b.streak_big_blind));
  window.interviewFlow = {
    answersFor: concept => (st.built && same(st.built.concept, concept) ? st.built.answers : null),
    current: () => JSON.parse(JSON.stringify(st.answers)),
  };

  (async function init() {
    try { st.questions = (await api('interview/questions', {})).questions; } catch (e) { $('iv-intro-text').textContent = e.message; return; }
    const saved = window.prefs.get('interview.state', null);
    if (saved && saved.answers && typeof saved.answers === 'object') { st.answers = saved.answers; st.step = Number(saved.step) || 0; }
    if (Object.keys(st.answers).length) { $('iv-start').textContent = 'Continue the questions'; resolve(); }
  })();
})();
