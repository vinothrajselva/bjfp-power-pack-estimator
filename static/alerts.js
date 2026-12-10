// Madhi's bell: watchdog alerts (rule checks, Odoo cost changes, app errors)
(function () {
  const btn = document.getElementById('bellBtn');
  if (!btn) return;
  const menu = document.getElementById('bellMenu');
  const list = document.getElementById('bellList');
  const count = document.getElementById('bellCount');
  const ICON = {error: 'bi-x-octagon-fill text-danger', warning: 'bi-exclamation-triangle-fill text-warning',
                info: 'bi-info-circle-fill text-info'};
  let items = [];

  const esc = s => String(s || '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));

  function render() {
    const unread = items.filter(i => i.unread).length;
    count.textContent = unread > 9 ? '9+' : unread;
    count.classList.toggle('d-none', !unread);
    btn.classList.toggle('has-error', items.some(i => i.unread && i.level === 'error'));
    if (!items.length) { list.innerHTML = '<div class="bell-empty">All clear — nothing needs attention.</div>'; return; }
    list.innerHTML = items.map(i => `
      <div class="bell-item ${i.unread ? 'unread' : ''}" data-id="${i.id}">
        <i class="bi ${ICON[i.level] || ICON.info}"></i>
        <div class="bell-text">
          <div class="bell-proj">${esc(i.project)} <span>${esc(i.when)}</span></div>
          <div>${esc(i.msg)}</div>
          <div class="bell-actions">
            ${i.link ? `<a href="${esc(i.link)}">Open</a>` : ''}
            ${window.madhiAsk ? '<a href="#" data-ask>Ask Madhi</a>' : ''}
            <a href="#" data-dismiss class="text-muted">Dismiss</a>
          </div>
        </div>
      </div>`).join('');
  }

  async function load() {
    try {
      const r = await fetch('/api/alerts');
      if (!r.ok) return;
      items = (await r.json()).items;
      render();
    } catch (e) { /* offline — try again next time */ }
  }

  btn.addEventListener('click', e => {
    e.stopPropagation();
    menu.classList.toggle('d-none');
  });
  document.addEventListener('click', e => {
    if (!menu.contains(e.target) && e.target !== btn) menu.classList.add('d-none');
  });
  document.getElementById('bellReadAll').addEventListener('click', async () => {
    await fetch('/api/alerts/read-all', {method: 'POST'});
    items.forEach(i => i.unread = false);
    render();
  });
  list.addEventListener('click', async e => {
    const row = e.target.closest('.bell-item');
    if (!row) return;
    const it = items.find(i => i.id == row.dataset.id);
    if (e.target.hasAttribute('data-dismiss')) {
      e.preventDefault();
      await fetch(`/api/alerts/${it.id}/dismiss`, {method: 'POST'});
      items = items.filter(i => i !== it);
      render();
    } else if (e.target.hasAttribute('data-ask')) {
      e.preventDefault();
      menu.classList.add('d-none');
      window.madhiAsk(`Explain this alert and tell me how to fix it — ${it.project}` +
        (it.project_id ? ` (project id ${it.project_id})` : '') + `: ${it.msg}`);
    }
  });

  load();
  setInterval(load, 5 * 60 * 1000);   // refresh every 5 minutes while the page is open
})();
