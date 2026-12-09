/* Auto-save for step pages.
 *
 * Any <form data-autosave> is saved in the background whenever its contents
 * change: typing, dropdowns, rows added/removed, or hidden fields set by a
 * picker. The form is POSTed to its own action with the header X-Autosave: 1;
 * the server saves and answers JSON instead of redirecting.
 *
 * Optional attributes on the form:
 *   data-autosave-dirty   save once right after the page loads (the page
 *                         shows state the server added but hasn't stored yet)
 * The page can listen for the 'autosave:before' event on the form to tidy
 * field values just before they are read.
 */
(function () {
  const forms = document.querySelectorAll('form[data-autosave]');
  if (!forms.length) return;

  // ── Status pill in the top bar ────────────────────────────────────────
  const pill = document.createElement('span');
  pill.id = 'autosaveStatus';
  pill.className = 'badge rounded-pill ms-2';
  pill.style.cssText = 'font-weight:500;font-size:11.5px;vertical-align:middle';
  const host = document.querySelector('#topbar .ms-auto') || document.getElementById('topbar') || document.body;
  host.appendChild(pill);
  function status(kind, text) {
    const cls = {saving: 'text-bg-warning', saved: 'text-bg-success', error: 'text-bg-danger', idle: 'text-bg-light border'};
    pill.className = 'badge rounded-pill ms-2 ' + (cls[kind] || cls.idle);
    pill.innerHTML = text;
  }
  status('idle', '<i class="bi bi-cloud-check me-1"></i>Auto-save on');

  const hhmm = () => new Date().toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});

  forms.forEach(form => {
    let lastSaved = null;      // serialized form at the last successful save
    let timer = null;
    let inFlight = false;
    let again = false;
    let submitting = false;

    function snapshot() {
      form.dispatchEvent(new CustomEvent('autosave:before'));
      return new URLSearchParams(new FormData(form)).toString();
    }

    function save(opts) {
      if (submitting) return;
      const body = snapshot();
      if (body === lastSaved) return;
      if (inFlight && !(opts && opts.keepalive)) { again = true; return; }
      inFlight = true;
      status('saving', '<span class="spinner-border spinner-border-sm me-1" style="width:.7rem;height:.7rem"></span>Saving…');
      fetch(form.getAttribute('action') || location.pathname, {
        method: 'POST',
        headers: {'X-Autosave': '1', 'Content-Type': 'application/x-www-form-urlencoded'},
        body, keepalive: !!(opts && opts.keepalive), credentials: 'same-origin',
      })
        .then(r => r.ok ? r.json() : Promise.reject(new Error('HTTP ' + r.status)))
        .then(res => {
          if (!res.ok) {          // nothing to save yet (e.g. no customer name)
            status('idle', '<i class="bi bi-pencil me-1"></i>' + (res.message || 'Not saved yet'));
            return;
          }
          lastSaved = body;
          if (res.url && res.url !== location.pathname) {   // a new project was just created
            form.setAttribute('action', res.url);
            history.replaceState(null, '', res.url);
          }
          status('saved', '<i class="bi bi-check2 me-1"></i>Saved ' + hhmm());
          form.dispatchEvent(new CustomEvent('autosave:saved', {detail: res}));
        })
        .catch(err => {
          status('error', '<i class="bi bi-exclamation-triangle me-1"></i>Not saved — retrying');
          console.warn('autosave failed', err);
          clearTimeout(timer); timer = setTimeout(save, 5000);
        })
        .finally(() => {
          inFlight = false;
          if (again) { again = false; schedule(); }
        });
    }

    function schedule(ms) {
      clearTimeout(timer);
      timer = setTimeout(save, ms == null ? 800 : ms);
    }

    // Typing / selecting anywhere on the page (some pickers sit outside the form)
    document.addEventListener('input', () => schedule());
    document.addEventListener('change', () => schedule(300));
    // Rows added or removed by page scripts
    new MutationObserver(() => schedule()).observe(form, {childList: true, subtree: true});
    // Hidden fields filled in by scripts fire no events — check every 3 s
    setInterval(() => { if (!inFlight && snapshot() !== lastSaved) schedule(0); }, 3000);

    form.addEventListener('submit', () => { submitting = true; clearTimeout(timer); });

    // Leaving the page (link, back button, closing the tab): flush now
    const flush = () => { clearTimeout(timer); save({keepalive: true}); };
    window.addEventListener('pagehide', flush);
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') flush(); });

    // Baseline after the page's own scripts have built the form
    window.addEventListener('load', () => setTimeout(() => {
      lastSaved = form.hasAttribute('data-autosave-dirty') ? null : snapshot();
      if (lastSaved === null) save();
    }, 400));
  });
})();
