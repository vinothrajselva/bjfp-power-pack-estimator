// Power Pack Assistant chat panel
(function () {
  const panel = document.getElementById('aiPanel');
  if (!panel) return;
  const fab = document.getElementById('aiFab');
  const body = document.getElementById('aiBody');
  const form = document.getElementById('aiForm');
  const text = document.getElementById('aiText');
  const foot = document.getElementById('aiFoot');
  const pid = panel.dataset.pid ? parseInt(panel.dataset.pid) : null;
  const page = panel.dataset.page || document.title;
  let chatId = null, loaded = false, busy = false, newChat = false;

  panel.querySelector('.ai-scope').textContent =
    pid ? '· this project' : '· general';

  // ── tiny, safe markdown (escape first, then format) ──
  function esc(s) {
    return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }
  function inline(s) {
    return s.replace(/`([^`]+)`/g, '<code>$1</code>')
            .replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>')
            .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, '$1<i>$2</i>');
  }
  function md(src) {
    const lines = esc(src || '').split('\n');
    let html = '', list = null, i = 0;
    const closeList = () => { if (list) { html += `</${list}>`; list = null; } };
    while (i < lines.length) {
      const l = lines[i];
      if (/^\s*\|.*\|\s*$/.test(l) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
        closeList();
        const cells = r => r.trim().replace(/^\||\|$/g, '').split('|').map(c => inline(c.trim()));
        html += '<table><tr>' + cells(l).map(c => `<th>${c}</th>`).join('') + '</tr>';
        i += 2;
        while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
          html += '<tr>' + cells(lines[i]).map(c => `<td>${c}</td>`).join('') + '</tr>';
          i++;
        }
        html += '</table>';
        continue;
      }
      let m;
      if ((m = l.match(/^\s*[-*•]\s+(.*)/))) {
        if (list !== 'ul') { closeList(); html += '<ul>'; list = 'ul'; }
        html += `<li>${inline(m[1])}</li>`;
      } else if ((m = l.match(/^\s*\d+[.)]\s+(.*)/))) {
        if (list !== 'ol') { closeList(); html += '<ol>'; list = 'ol'; }
        html += `<li>${inline(m[1])}</li>`;
      } else if ((m = l.match(/^#{1,4}\s+(.*)/))) {
        closeList(); html += `<h4>${inline(m[1])}</h4>`;
      } else if (l.trim() === '') {
        closeList();
      } else {
        closeList(); html += `<p>${inline(l)}</p>`;
      }
      i++;
    }
    closeList();
    return html;
  }

  function add(role, txt, tools) {
    const d = document.createElement('div');
    d.className = 'ai-msg ' + role;
    if (role === 'user') d.textContent = txt;
    else d.innerHTML = md(txt);
    if (tools && tools.length) {
      const t = document.createElement('div');
      t.className = 'ai-tools';
      t.textContent = 'Looked up: ' + [...new Set(tools)].join(', ').replace(/_/g, ' ');
      d.appendChild(t);
    }
    body.appendChild(d);
    body.scrollTop = body.scrollHeight;
    return d;
  }

  function setFoot(d) {
    if (d && d.today_inr !== undefined)
      foot.textContent = `Today's AI cost ≈ ₹${d.today_inr}` +
        (d.cost_inr ? ` · this chat ≈ ₹${d.cost_inr}` : '');
  }

  function welcome() {
    add('assistant', pid
      ? 'Hi Vinoth, I\'m Madhi — I can see this project. Ask me to check it, explain a figure, or look something up in Odoo.'
      : 'Hi Vinoth, I\'m Madhi — ask me anything about hydraulic power packs, your projects or Odoo products.');
  }

  async function load() {
    loaded = true;
    try {
      const r = await fetch('/api/ai/chat' + (pid ? `?pid=${pid}` : ''));
      const d = await r.json();
      if (!r.ok) { add('error', d.error || 'Could not load the assistant.'); return; }
      if (!d.configured) add('error', 'The AI key (ANTHROPIC_API_KEY) is not set yet, so the assistant cannot answer.');
      chatId = d.chat_id;
      if (!d.turns.length) welcome();
      d.turns.forEach(t => add(t.role, t.text));
      setFoot(d);
    } catch (e) { add('error', 'Could not reach the app: ' + e); }
  }

  async function sendMsg(msg) {
    if (busy || !msg.trim()) return;
    busy = true;
    add('user', msg);
    text.value = '';
    const typing = add('assistant', '');
    typing.innerHTML = '<span class="ai-typing">Thinking…</span>';
    try {
      const r = await fetch('/api/ai/chat', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({text: msg, pid, page, chat_id: newChat ? null : chatId, new: newChat})
      });
      const d = await r.json();
      typing.remove();
      if (!r.ok) { add('error', d.error || 'Something went wrong.'); return; }
      chatId = d.chat_id; newChat = false;
      add('assistant', d.reply, d.tools);
      setFoot(d);
    } catch (e) {
      typing.remove();
      add('error', 'Could not reach the app: ' + e);
    } finally { busy = false; text.focus(); }
  }

  fab.addEventListener('click', () => {
    panel.classList.toggle('d-none');
    if (!panel.classList.contains('d-none')) {
      if (!loaded) load();
      text.focus();
    }
  });
  document.getElementById('aiClose').addEventListener('click', () => panel.classList.add('d-none'));
  document.getElementById('aiNew').addEventListener('click', () => {
    body.innerHTML = ''; newChat = true; chatId = null; welcome();
  });
  form.addEventListener('submit', e => { e.preventDefault(); sendMsg(text.value); });
  text.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendMsg(text.value); }
  });
  // let other scripts (the bell) open the panel and ask a question
  window.madhiAsk = function (msg) {
    panel.classList.remove('d-none');
    const go = () => sendMsg(msg);
    if (!loaded) load().then(go); else go();
  };
  document.querySelectorAll('#aiChips .btn').forEach(b =>
    b.addEventListener('click', () => sendMsg(b.textContent)));
  if (!pid) document.getElementById('aiChips').style.display = 'none';
})();
