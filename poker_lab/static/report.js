'use strict';
// "Report a problem": one click from any tab saves what is on screen, and what the engine knows, to a folder
// on this computer. Nothing is sent anywhere else.
(function () {
  const open = $('report-open'), dialog = $('report-dialog'), note = $('report-note'), status = $('report-status');
  const send = $('report-send'), cancel = $('report-cancel');
  const phone = window.matchMedia('(max-width: 700px)');
  function label() {
    open.textContent = phone.matches ? 'Report' : 'Report a problem';
    open.setAttribute('aria-label', 'Report a problem');
  }
  label();
  phone.addEventListener('change', label);

  const say = (text, isError) => { status.textContent = text; status.classList.toggle('error', Boolean(isError)); };
  const text = id => { const node = $(id); return node ? node.textContent : null; };
  const safe = work => { try { return work(); } catch (e) { return { error: String(e) }; } };

  function tab() { return location.hash.slice(1); }
  function activeToken() {
    if (tab() === 'play') return window.phlPlayToken ? window.phlPlayToken() : null;
    if (tab() === 'hands') return window.phlHandsToken ? window.phlHandsToken() : null;
    return null;
  }
  function tablePicture() {
    const canvas = tab() === 'play' ? $('table') : tab() === 'hands' ? $('ring') : null;
    if (!canvas || !canvas.width || !canvas.height || canvas.offsetParent === null) return null;
    try {
      const pixels = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
      let drawn = false;
      for (let i = 3; i < pixels.length; i += 4 * 97) if (pixels[i]) { drawn = true; break; }
      if (!drawn) return null;
      const url = canvas.toDataURL('image/png');
      return url.length < 5300000 ? url : null;       // the server accepts 4 MB of picture
    } catch (e) { return null; }
  }
  function context() {
    return {
      hash: location.hash, viewport: { width: innerWidth, height: innerHeight, ratio: devicePixelRatio },
      game: safe(() => window.phlPlayDebug().variant), mode: document.documentElement.dataset.theme || 'day', userAgent: navigator.userAgent,
      texts: Object.fromEntries(['notice', 'hand-history', 'payoff', 'hand-message', 'hand-note'].map(id => [id, text(id)])),
      play: safe(() => window.phlPlayDebug()), hands: safe(() => window.phlHandsDebug()),
    };
  }

  open.onclick = () => {
    say('');
    cancel.textContent = 'Cancel';
    send.disabled = false;
    dialog.showModal();
    note.focus();
  };
  const leave = () => { if (dialog.open) dialog.close(); };
  cancel.onclick = leave;
  dialog.addEventListener('close', () => open.focus());
  dialog.addEventListener('click', e => { if (e.target === dialog) leave(); });

  send.onclick = async () => {
    send.disabled = true;
    say('Saving…');
    try {
      const body = { note: note.value, context: context() };
      const token = activeToken();
      if (token) body.token = token;
      const picture = $('report-image').checked ? tablePicture() : null;
      if (picture) body.image = picture;
      const out = await api('report', body);
      note.value = '';
      say(`Saved as ${out.id}. Folder: ${out.path}`);
      cancel.textContent = 'Close';
    } catch (e) {
      say(e.message, true);
    } finally {
      send.disabled = false;
    }
  };
})();
