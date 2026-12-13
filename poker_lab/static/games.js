'use strict';
/* Games and rules: the list of every playable game, its rules and facts, and four things to do with it: play it,
   practise it at a full table, watch a sample hand, print the rules. All text is set with textContent. */
(function () {
  const G = { games: [], key: null, token: 0, seeds: {}, loaded: false };
  const GROUPS = ["Hold'em and Omaha", 'Pineapple', 'Stud', 'Draw', 'Research', 'Open-Face', 'Your designs', 'Ruleset drafts'];
  const byKey = key => G.games.find(g => g.key === key) || null;
  const keyFromHash = () => { const part = location.hash.slice(1).split('/')[1]; return part ? decodeURIComponent(part) : null; };

  function renderList() {
    const groups = GROUPS.filter(name => G.games.some(g => g.group === name));
    $('gr-list').replaceChildren(...groups.map(name => {
      const box = el('div', undefined, 'gr-group');
      box.setAttribute('role', 'group');
      box.setAttribute('aria-label', name);
      box.append(el('h3', name), ...G.games.filter(g => g.group === name).map(g => {
        const b = el('button', g.name, 'gr-game');
        b.type = 'button';
        b.dataset.key = g.key;
        if (g.key === G.key) b.setAttribute('aria-current', 'true');
        b.onclick = () => { location.hash = '#rules/' + encodeURIComponent(g.key); };
        return b;
      }));
      return box;
    }));
  }

  function listItems(lines) {
    const ul = el('ul');
    lines.forEach(t => ul.append(el('li', t)));
    return ul;
  }

  function shippedRules(box, game) {
    const info = (window.GAME_RULES || {})[game.key];
    if (!info) { box.append(el('p', 'There is no rules text for this game yet.', 'fine')); return; }
    box.append(el('h3', 'How it plays'), listItems(info.rules), el('p', `Your hand uses: ${info.uses}.`, 'gr-uses'));
    if (info.example) box.append(el('p', `Example: ${info.example}`, 'gr-uses'));
  }

  async function renderRules(game, token) {
    const box = $('gr-rules');
    box.replaceChildren();
    if (game.kind === 'shipped') { shippedRules(box, game); return; }
    box.append(el('p', 'Loading the rules…', 'fine'));
    try {
      const out = await api('games/rules', { key: game.key });
      if (token !== G.token) return;
      box.replaceChildren();
      for (const section of out.sections) {
        box.append(el('h3', section.heading));
        for (const block of section.blocks) box.append(block.list ? listItems(block.list) : el('p', block.p));
      }
    } catch (e) {
      if (token === G.token) box.replaceChildren(el('p', e.message, 'fine'));
    }
  }

  function select(key, focus) {
    const game = byKey(key) || G.games[0];
    if (!game) return;
    G.key = game.key;
    const token = ++G.token;
    $('gr-name').textContent = game.name;
    $('gr-summary').textContent = game.summary;
    $('gr-facts').replaceChildren(...game.facts.flatMap(([label, value]) => [el('dt', label), el('dd', value)]));
    $('gr-play').hidden = !game.play;
    $('gr-practise').hidden = !game.practise;
    $('gr-sample').hidden = !game.sample;
    const why = [];
    if (!game.play && game.reason) why.push(game.reason);
    else if (game.kind === 'shipped' && !game.practise && game.practise_reason) why.push(game.practise_reason);
    $('gr-why').textContent = why.join(' ');
    $('gr-detail').dataset.game = game.key;
    renderList();
    renderRules(game, token);
    if (focus) $('gr-detail').focus({ preventScroll: false });
  }

  $('gr-play').onclick = () => {
    const game = byKey(G.key);
    if (!game || !game.play) return;
    if (game.play.tab === 'play') { window.openGame(game.play.game, false); return; }
    location.hash = '#design';
    task(async () => {
      if (game.play.concept) await window.designForm.apply(game.play.concept);
      else await window.designForm.openId(game.play.concept_id);
      // The form checks the game on the server before its play button works: wait for that.
      for (let i = 0; i < 100 && !window.designForm.play(); i++) {
        await new Promise(resolve => setTimeout(resolve, 100));
        if (i === 99) throw Error('The game could not be started from here. Check the Design tab for what to fix.');
      }
    }, 'Loaded in the Design tab.');
  };
  $('gr-practise').onclick = () => {
    const game = byKey(G.key);
    if (game && game.practise) window.openGame(game.key, true);
  };
  $('gr-sample').onclick = () => {
    const game = byKey(G.key);
    if (!game) return;
    const seed = G.seeds[game.key] = (G.seeds[game.key] || 0) + 1;
    task(async () => {
      const out = await api('games/sample', { key: game.key, seed });
      location.hash = '#hands';
      await window.HandsUI.openSample(out);
    }, `Sample hand ${seed}: step through it with the controls.`);
  };
  $('gr-print').onclick = () => window.print();

  async function load() {
    try {
      const out = await api('games/list', {});
      G.games = out.games;
      G.loaded = true;
      select(keyFromHash() || G.key || (G.games[0] && G.games[0].key), false);
    } catch (e) {
      $('gr-name').textContent = 'Games are unavailable';
      $('gr-summary').textContent = e.message;
    }
  }
  let was = false;
  function onHash() {
    const here = location.hash.split('/')[0] === '#rules';
    const entering = here && !was;
    was = here;
    if (!here) return;
    if (entering) { load(); return; }          // the Design tab may have added concepts since the list was read
    const key = keyFromHash();
    if (key && key !== G.key) select(key, false);
  }
  window.addEventListener('hashchange', onHash);
  window.GamesPage = { reload: load, select: key => { location.hash = '#rules/' + encodeURIComponent(key); }, keys: () => G.games.map(g => g.key) };
  was = location.hash.split('/')[0] === '#rules';
  load();
})();
