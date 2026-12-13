'use strict';
/* Export and import of a concept, shared by the builder, the submitted list and the generator's results.
   `payload` is what the server reads: {id} for a submitted concept, or {concept, notes, interview, generator}. */
(function () {
  function say(node, text, kind) {
    node.className = 'dz-status' + (kind ? ' ' + kind : '');
    node.replaceChildren(text);
  }
  function render(node, out) {
    node.className = 'dz-status good';
    const links = el('span', undefined, 'dz-links');
    links.append('Download: ');
    out.files.forEach((file, i) => {
      const a = el('a', file.name);
      a.href = file.url;
      a.download = `${out.name}-${file.name}`;
      links.append(i ? ', ' : '', a);
    });
    node.replaceChildren(`Exported ${out.files.length} files. `, links);
    node.append(el('span', 'Saved in ' + out.folder, 'path'));
    if (!out.ruleset.included) node.append(el('span', 'ruleset.json was not written. ' + out.ruleset.reason, 'path'));
  }
  window.conceptExport = {
    async run(payload, node) {
      say(node, 'Exporting…');
      try { render(node, await api('concepts/export', payload)); } catch (e) { say(node, e.message, 'bad'); }
    },
    async copy(payload, node, box) {
      say(node, 'Writing the rules…');
      try {
        const out = await api('concepts/rules', payload);
        try {
          await navigator.clipboard.writeText(out.text);
          box.hidden = true;
          say(node, 'The rules are copied as text.', 'good');
        } catch (e) {
          box.value = out.text;
          box.hidden = false;
          box.focus();
          box.select();
          say(node, 'The browser would not copy for you, so the rules are in the box below: select all and copy.', 'good');
        }
      } catch (e) { say(node, e.message, 'bad'); }
    },
    async import(file, node) {
      say(node, 'Reading the file…');
      let data;
      try { data = JSON.parse(await file.text()); } catch (e) { say(node, 'That file is not JSON, so it is not a concept.json.', 'bad'); return null; }
      try {
        const out = await api('concepts/import', { file: data });
        say(node, out.message, 'good');
        return out;
      } catch (e) { say(node, e.message, 'bad'); return null; }
    },
  };
})();
