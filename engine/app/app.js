'use strict';
// The ECE screen. No library, no outside request. Text from notes is only ever inserted as text, never as HTML.
const $ = i => document.getElementById(i), DAY = 86400;
const K = {core: ['Always loaded', '#00d4ff'], know: ['Notes', '#4ade80'], mem: ['Decisions and facts', '#c084fc'], skill: ['Skills', '#ffb020']};
const still = matchMedia('(prefers-reduced-motion:reduce)').matches, phone = () => innerWidth <= 900;
let M = null, N = [], editing = false;

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) k.startsWith('on') ? e[k] = v : k === 'color' ? e.style.setProperty('--c', v) : v !== false && e.setAttribute(k, v);
  e.append(...kids.filter(k => k || k === 0));
  return e;
}
const button = (text, onclick, cls = 'act') => el('button', {class: cls, type: 'button', onclick}, text);

// ── Words ─────────────────────────────────────────────────────────────────────
const NAMES = {'claude-code': 'Claude Code', 'claude-ai': 'Claude', 'claude-desktop': 'Claude', 'claude': 'Claude', 'codex-mcp-client': 'Codex', 'codex': 'Codex',
  'cursor-vscode': 'Cursor', 'gemini-cli-mcp-client': 'Gemini', 'gemini-cli': 'Gemini', 'chatgpt': 'ChatGPT', 'you': 'you', 'user': 'you', 'user_stated': 'you'};
const who = by => !by || by.length > 28 || ['conversation', 'agent', 'ai', 'manual', 'ece', 'unknown'].includes(by) ? '' : NAMES[by] || by.replace(/[-_]+/g, ' ').replace(/^\p{L}/u, c => c.toUpperCase());
const days = t => Math.max(0, (Date.now() / 1000 - t) / DAY);
function ago(t) {
  const start = new Date(); start.setHours(0, 0, 0, 0);
  const u = Math.ceil((start / 1000 - t) / DAY);
  return u < 1 ? 'today' : u < 2 ? 'yesterday' : u < 14 ? u + ' days ago' : u < 60 ? Math.round(u / 7) + ' weeks ago' : u < 700 ? Math.round(u / 30.4) + ' months ago' : Math.round(u / 365) + ' years ago';
}
const cap = s => s && s[0].toUpperCase() + s.slice(1);
const credit = n => [who(n.by) && 'saved by ' + who(n.by), 'last used ' + ago(n.used)].filter(Boolean).join(', ');
const many = n => n.toLocaleString() + (n === 1 ? ' memory' : ' memories');

// ── Talking to the engine ─────────────────────────────────────────────────────
class Gone extends Error {}
async function api(path, body) {
  const headers = {}, key = localStorage.getItem('ece-key');
  if (key) headers.Authorization = 'Bearer ' + key;
  if (body) headers['Content-Type'] = 'application/json';
  let r;
  try { r = await fetch('/app/api/' + path, {method: body ? 'POST' : 'GET', headers, body: body && JSON.stringify(body)}); }
  catch { asleep(); throw new Gone('ECE is not running.'); }
  const data = await r.json().catch(() => ({}));
  if (r.ok) return data;
  if (r.status === 401 || data.detail === 'Invalid API token') { askKey(!!key); throw new Gone('This ECE asks for its key.'); }
  throw new Error(typeof data.detail === 'string' ? data.detail : 'That did not work. Try again.');
}
const tell = e => { if (!(e instanceof Gone)) toast(e.message); };

let waking = 0;
function asleep() {
  if (waking) return;
  over(el('h2', {id: 'overt'}, 'ECE is not running'), el('p', {}, location.hostname === '127.0.0.1' || location.hostname === 'localhost'
    ? 'Open it with the ECE icon on this computer. This page comes back by itself.' : 'Open ECE on your computer. This page comes back by itself.'));
  waking = setInterval(async () => {
    try { if (!(await fetch('/app/icon.png?' + Date.now(), {cache: 'no-store'})).ok) return; } catch { return; }
    clearInterval(waking); waking = 0; $('over').hidden = true; load();
  }, 2500);
}
function askKey(wrong) {
  const input = el('input', {type: 'password', 'aria-label': 'Key', autocomplete: 'off'});
  over(el('h2', {id: 'overt'}, 'This ECE asks for its key'), el('p', {}, wrong ? 'That key is not right. It is the OMNI_API_KEY of the computer that runs ECE.' : 'It is the OMNI_API_KEY of the computer that runs ECE.'),
    el('form', {onsubmit: e => { e.preventDefault(); localStorage.setItem('ece-key', input.value.trim()); $('over').hidden = true; load(); }}, input, el('button', {class: 'go'}, 'Open')));
  input.focus();
}
function over(...kids) { $('over').replaceChildren(el('img', {src: '/app/icon.png', alt: '', width: 96, height: 96}), ...kids); $('over').hidden = false; }

let tt;
function toast(text, undo) {
  const t = $('toast');
  t.replaceChildren(el('span', {}, text), ...(undo ? [button('Undo', async () => { t.hidden = true; try { await undo(); await load(); } catch (e) { tell(e); } }, '')] : []));
  t.hidden = false; clearTimeout(tt); tt = setTimeout(() => t.hidden = true, undo ? 9000 : 6000);
}

// ── Loading ───────────────────────────────────────────────────────────────────
async function load() {
  let m;
  try { m = await api('map'); } catch (e) { return tell(e); }
  M = m; const old = new Map(N.map(n => [n.id, n])), keep = lit.filter(n => !m.nodes.some(x => x.id === n.id));
  let rows = m.nodes;
  if (innerWidth <= 620) { const room = {core: 4, know: 14, mem: 10, skill: 5}; rows = rows.filter(n => room[n.kind]-- > 0); }
  N = [...rows, ...keep].map(n => Object.assign(old.get(n.id) || {}, n));
  link(); place(); feed(); left(); head();
  if (!$('list').hidden && document.activeElement?.className !== 'find') list(true);
}
function link() { const by = new Map(N.map(n => [n.id, n])); N.forEach(n => n.to = (n.links || []).map(i => by.get(i)).filter(Boolean)); }
function head() {
  $('count').replaceChildren(el('b', {}, many(M.total)), phone() ? '' : ' on ' + (/^(127\.|localhost)/.test(location.hostname) ? 'this' : 'your') + ' computer');
  const seen = new Map(); M.agents.forEach(([a, t]) => { const n = who(a); if (n && !(seen.get(n) > t)) seen.set(n, t); });
  $('ais').replaceChildren(...[...seen].slice(0, 3).map(([n, t]) => { const on = Date.now() / 1000 - t < 900; return el('span', {class: on ? '' : 'off'}, on ? n : n + ', ' + ago(t)); }));
  if (!$('tries').childElementCount) {
    const top = M.nodes.filter(n => n.kind === 'know' && n.title.length < 32).sort((a, b) => b.used - a.used).slice(0, 3);
    $('tries').replaceChildren(...top.map(n => button(n.title, () => { $('q').value = n.title; ask(n.title); }, 'q')));
  }
}
function left() {
  const h = M.handoff, box = $('left'), user = M.nodes.find(n => n.id === 'Core/USER.md');
  const copy = async (text, said) => { try { await navigator.clipboard.writeText(text); toast(said); } catch { toast('Copy this: ' + text); } };
  if (user && /Your Name|What you do \(e\.g\./.test(user.text)) {
    return box.replaceChildren(el('h2', {}, 'Start here'), el('p', {}, 'Tell your AIs who you are, once. Every one of them reads it before the first answer.'),
      button('Write about yourself', () => open(user, true), 'go'));
  }
  if (!h.summary) {
    const cmd = 'python engine/omniscience.py setup-ai claude-code', none = !M.agents.length;
    return box.replaceChildren(el('h2', {}, none ? 'Connect your first AI' : 'Where you left off'),
      el('p', {}, none ? 'Run this in the ECE folder. For Codex, Cursor or Claude Desktop, change the last word.' : 'Nothing yet. At the end of a session your AI writes here what was done and what comes next.'),
      ...(none ? [el('code', {}, cmd), button('Copy the command', () => copy(cmd, 'Copied. Run it in the ECE folder.'), 'go')] : []));
  }
  box.replaceChildren(el('h2', {}, 'Where you left off'), el('p', {class: 'when'}, cap([who(h.by) && 'with ' + who(h.by), h.when && ago(h.when)].filter(Boolean).join(', '))),
    el('p', {class: 'sum', title: h.summary}, h.summary),
    el('ul', {class: 'next'}, ...h.next.slice(0, 6).map(s => {
      const c = el('input', {type: 'checkbox'}); c.checked = s.done;
      c.onchange = async () => { try { await api('step', {text: s.text, done: c.checked}); s.done = c.checked; } catch (e) { c.checked = !c.checked; tell(e); } };
      return el('li', {}, el('label', {}, c, el('span', {}, s.show)));
    })),
    button('Continue in any AI', () => copy('Load my context from ECE and continue where we left off.', 'Copied. Paste it in any AI connected to ECE.'), 'go'));
}
function feed() {
  if (editing) return;
  const rows = M.learned.slice(0, 12);
  $('items').replaceChildren(...(rows.length ? rows.map(n => {
    const box = el('div', {class: 'item', color: K.mem[1]});
    box.append(el('p', {}, el('button', {type: 'button', onclick: () => open(n)}, n.text)),
      el('div', {class: 'who'}, el('i'), cap([who(n.by), ago(n.born)].filter(Boolean).join(', ')),
        el('span', {class: 'b'}, button('Correct', () => correct(n, box), ''), button('Forget', () => forget(n), ''))));
    return box;
  }) : [el('p', {class: 'item'}, 'Nothing yet. Tell a connected AI "remember that…", or type it in the box above.')]));
}

// ── Correct, forget, remember ─────────────────────────────────────────────────
async function correct(n, box) {
  let note; try { note = await api('note?id=' + encodeURIComponent(n.id)); } catch (e) { return tell(e); }
  const area = el('textarea', {'aria-label': 'Correct this memory', class: n.id.includes('#') ? 'short' : ''}); area.value = note.text;
  const done = () => { editing = false; feed(); };
  editing = true;
  box.replaceChildren(area, el('div', {class: 'row'}, button('Save correction', async () => {
    if (!area.value.trim() || area.value === note.text) return done(), !$('sheet').hidden && open(n);
    try {
      const r = await api('correct', {id: n.id, text: area.value, version: note.version});
      done(); toast('Corrected. Every AI reads the new text.', () => api('undo', {undo: r.undo}));
      const was = N.find(m => m.id === n.id); if (was) was.id = r.id;
      await load(); if (!$('sheet').hidden) open({...n, id: r.id});
    } catch (e) { tell(e); }
  }), button('Cancel', () => { done(); if (!$('sheet').hidden) open(n); })));
  area.focus();
}
async function forget(n) {
  try {
    const r = await api('forget', {id: n.id});
    shut(); clear(); N = N.filter(m => m.id !== n.id); await load();
    toast('Forgotten: ' + n.title, () => api('undo', {undo: r.undo}));
  } catch (e) { tell(e); }
}
async function remember(text) {
  try {
    const r = await api('remember', {text: cap(text)});
    $('q').value = ''; clear(); await load();
    const n = N.find(m => m.id === r.id); if (n) { lit = [n]; setTimeout(() => { if (lit[0] === n) lit = []; }, 3500); }
    toast('Saved. Every AI can use it now.', async () => { await api('forget', {id: r.id}); });
  } catch (e) { tell(e); }
}

// ── Asking ────────────────────────────────────────────────────────────────────
let turn = 0;
async function ask(q) {
  q = q.trim(); if (!q) return clear();
  const m = q.match(/^(?:remember(?: that)?|recuerda(?: que)?)[:,]?\s+(.+)/is); if (m) return remember(m[1]);
  const mine = ++turn; document.body.classList.add('busy');
  let r; try { r = await api('ask', {query: q}); } catch (e) { return tell(e); } finally { document.body.classList.remove('busy'); }
  if (mine !== turn) return;
  shut(); list(false); N = N.filter(n => !n.guest);
  lit = r.answers.map(a => { let n = N.find(m => m.id === a.id); if (!n) { n = {...a, guest: true}; N.push(n); } return n; });
  link(); place();
  const words = [...new Set(q.toLowerCase().match(/[\p{L}\d]{4,}/gu) || [])].map(w => w.slice(0, Math.max(4, w.length - 2)));
  const mark = text => text.split(/([\p{L}\d]+)/u).map(w => words.some(v => w.toLowerCase().startsWith(v)) ? el('mark', {}, w) : w);
  const A = $('answers');
  A.replaceChildren(...(r.answers.length
    ? [!r.sure && el('p', {class: 'hint'}, 'Nothing answers that for sure. These are the closest notes.'), ...r.answers.map((a, i) => {
        const b = el('button', {class: 'ans', type: 'button', color: K[a.kind][1], onclick: () => open(a)}, el('p', {}, ...mark(a.text)), el('small', {}, [a.title, who(a.by) && 'saved by ' + who(a.by), 'from ' + ago(a.born)].filter(Boolean).join(', ')));
        b.style.animationDelay = i * 70 + 'ms'; return b;
      })].filter(Boolean)
    : [el('div', {class: 'ans', color: '#8b5cf6'}, el('p', {}, 'Nothing in your memory about that yet.'), el('small', {}, 'Type "remember" and the fact, and every AI will know it.'))]));
  A.hidden = false; $('tools').hidden = !phone();
}
function clear() { turn++; lit = []; N = N.filter(n => !n.guest); $('answers').hidden = true; $('tools').hidden = false; }

// ── One note ──────────────────────────────────────────────────────────────────
function inline(text) {
  text = text.replace(/!?\[\[([^\]|]+)(?:\|([^\]]+))?\]\]/g, (_, a, b) => b || a.split('/').pop()).replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1');
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`)/).map(p => p.startsWith('**') && p.length > 4 ? el('strong', {}, p.slice(2, -2)) : p.length > 2 && p[0] === '`' ? el('code', {}, p.slice(1, -1)) : p);
}
function readable(text, title) {
  const out = el('div', {class: 't'}); let ul = null, pre = null, para = null;
  for (const line of text.replace(/<!--[\s\S]*?-->/g, '').split('\n')) {
    if (/^\s*```/.test(line)) { pre = pre ? null : out.appendChild(el('pre')); ul = para = null; continue; }
    if (pre) { pre.append(line + '\n'); continue; }
    const h = line.match(/^#{1,6}\s+(.*)/), li = line.match(/^\s*(?:[-*+]|\d+\.)\s+(?:\[([ xX])\]\s+)?(.*)/), q = line.replace(/^\s*>\s?(\[!\w+\][+-]?\s*)?/, '');
    if (h) { ul = para = null; if (h[1].trim() !== title) out.append(el('h4', {}, ...inline(h[1]))); }
    else if (li) { para = null; ul = ul || out.appendChild(el('ul')); ul.append(el('li', {}, li[1] && li[1] !== ' ' ? 'Done: ' : '', ...inline(li[2]))); }
    else if (!q.trim() || /^[-|: ]{3,}$/.test(q)) ul = para = null;
    else if (ul && /^\s{2,}/.test(line)) ul.lastChild.append(' ', ...inline(q.trim()));
    else { ul = null; if (para) para.append(' ', ...inline(q)); else para = out.appendChild(el('p', {}, ...inline(q))); }
  }
  return out;
}
let from = null;
async function open(n, edit) {
  let note; try { note = await api('note?id=' + encodeURIComponent(n.id)); } catch (e) { return tell(e); }
  const s = $('sheet'), here = N.find(m => m.id === n.id), body = el('div', {}, readable(note.text, note.title));
  if (s.hidden) from = document.activeElement;
  const near = here ? N.filter(m => here.to.includes(m) || m.to.includes(here)) : [];
  s.style.setProperty('--c', K[note.kind][1]); editing = false;
  s.replaceChildren(...[button('Close', shut), el('h2', {}, note.title), el('p', {class: 'm'}, K[note.kind][0] + '. ' + cap(credit(note)) + '.'), body,
    el('div', {class: 'row'}, note.edit && button('Correct', () => correct(note, body)), note.forget && button('Forget', () => forget(note)),
      M.obsidian && el('a', {class: 'act', href: 'obsidian://open?path=' + encodeURIComponent(note.path)}, 'Open in Obsidian')),
    !note.edit && el('p', {class: 'm'}, 'This file lives outside your vault, so it can only be read here.'),
    el('h3', {}, 'Connected to'), el('div', {class: 'row'}, ...(near.length ? near.slice(0, 14).map(m => button(m.title, () => open(m), 'q')) : ['Nothing on the map yet.'])),
    el('p', {class: 'm'}, note.file)].filter(Boolean));
  s.hidden = false; s.scrollTop = 0; pinned = here || null; s.focus({preventScroll: true});
  if (edit) correct(note, body);
}
function shut() { if ($('sheet').hidden) return; $('sheet').hidden = true; pinned = null; editing = false; from?.isConnected && from.focus?.({preventScroll: true}); }

// ── Every note ────────────────────────────────────────────────────────────────
function list(on) {
  const L = $('list'); L.hidden = !on; cv.hidden = on; $('all').setAttribute('aria-pressed', on); $('all').textContent = on ? 'Show the map' : 'All notes'; $('grow').hidden = on;
  if (!on) return;
  clear();
  const find = el('input', {class: 'find', placeholder: 'Filter by title', 'aria-label': 'Filter by title', oninput: () => fill()}), full = new Set();
  const fill = () => {
    const w = find.value.trim().toLowerCase();
    L.replaceChildren(find, ...Object.entries(K).map(([k, [name, c]]) => {
      const rows = M.all.filter(r => r[2] === k && (!w || r[1].toLowerCase().includes(w) || r[0].toLowerCase().includes(w)));
      if (!rows.length) return '';
      return el('section', {color: c}, el('h3', {}, `${name} (${rows.length.toLocaleString()})`), ...(full.has(k) ? rows : rows.slice(0, 40)).map(r => button(r[1], () => open({id: r[0]}), '')),
        !full.has(k) && rows.length > 40 && button(`Show all ${rows.length.toLocaleString()}`, () => { full.add(k); fill(); }, 'more'));
    }));
    find.focus({preventScroll: true});
  };
  fill();
}

// ── The map: the center is now, the edge is the beginning ─────────────────────
const cv = $('c'), g = cv.getContext('2d'), FONT = 'px Inter,"Avenir Next","Segoe UI Variable",Ubuntu,system-ui,sans-serif';
let W = 0, H = 0, D = 1, rot = 0, lit = [], hover = null, pinned = null, T = 0, play = 0, last = 0, G = null, old = 30;
const F = u => .3 + .7 * Math.min(1, Math.log(1 + u) / Math.log(1 + old));
function place() {
  const gcd = (a, b) => b ? gcd(b, a % b) : a;
  for (const [k, [start, arc]] of Object.entries({core: [0, 6.283], know: [-.55, 2.9], mem: [2.8, 1.65], skill: [4.6, 1]})) {
    const s = N.filter(n => n.kind === k); let step = Math.max(1, Math.round(s.length * .38)); while (gcd(step, s.length) > 1) step++;
    s.forEach((n, i) => { n.a = start + arc * ((i * step) % s.length + .5) / s.length; n.f ??= 0; n.o ??= 0; n.g ??= 0; n.d = days(n.born); n.u = days(n.used); });
  }
  old = Math.max(14, ...N.filter(n => n.kind !== 'core').map(n => n.u));
}
function size() { const b = cv.getBoundingClientRect(); D = Math.min(devicePixelRatio || 1, 2); W = b.width; H = b.height; cv.width = W * D; cv.height = H * D; }
function geo() { const wide = W > 620, top = wide ? 125 : 12, bot = wide ? (lit.length && !$('answers').hidden ? 200 : 70) : 12; return {x: W / 2, y: top + (H - top - bot) / 2, rx: W * (wide ? .42 : .43), ry: Math.max(40, (H - top - bot) / 2 - 14)}; }
function draw(ms) {
  requestAnimationFrame(draw);
  const dt = Math.min(ms - last, 50); last = ms;
  if (!W || document.hidden || cv.hidden) return;
  const act = hover || pinned, small = W <= 620;
  if (!still && !act) rot += dt * .000016;
  if (play) { T = Math.max(0, T - dt * play); if (!T) stop(); }
  const t = geo(); G = G || t; for (const k in t) G[k] += (t[k] - G[k]) * .1;
  const e = still ? 1 : .09;
  g.setTransform(D, 0, 0, D, 0, 0); g.clearRect(0, 0, W, H);
  const glow = g.createRadialGradient(G.x, G.y, 0, G.x, G.y, G.rx * .62); glow.addColorStop(0, '#3a1f86aa'); glow.addColorStop(.45, '#1d124766'); glow.addColorStop(1, '#07070f00'); g.fillStyle = glow; g.fillRect(0, 0, W, H);
  g.font = 13 + FONT; g.textAlign = 'center'; const boxes = [];
  const rings = [[1, 'yesterday'], [7, 'last week'], [30, 'last month'], [182, 'six months']].filter(r => r[0] < old * .55).concat([[old, 'the beginning']]);
  rings.forEach(([u, s], i) => {
    const f = F(u), end = i === rings.length - 1; g.strokeStyle = '#8b5cf62e'; g.lineWidth = 1; g.beginPath(); g.ellipse(G.x, G.y, G.rx * f, G.ry * f, 0, 0, 7); g.stroke();
    if (!end && (lit.length || small && i)) return;
    const y = G.y + G.ry * f, w = g.measureText(s).width + 14; g.fillStyle = '#07070f'; g.fillRect(G.x - w / 2, y - 9, w, 18); g.fillStyle = '#8d86b8'; g.fillText(s, G.x, y + 4); boxes.push([G.x - w / 2, y - 9, w, 18]);
  });
  if (play) boxes.push([G.x - (small ? 130 : 225), G.y - 34, small ? 260 : 450, 88]);
  for (const n of N) {
    const on = n.d >= T, i = lit.indexOf(n), age = T > n.u ? n.d - T : n.u - T, f = n.kind === 'core' ? .15 : i >= 0 ? .42 : F(Math.max(0, age));
    n.f += (f - n.f) * e; n.o += ((on ? 1 : 0) - n.o) * e; n.g += ((i >= 0 ? 1 : 0) - n.g) * e;
    const a = n.a + (n.kind === 'core' ? rot * 3 : rot); n.px = G.x + Math.cos(a) * G.rx * n.f; n.py = G.y + Math.sin(a) * G.ry * n.f;
    if (i >= 0) n.slot = [[-.44, -.12], [.44, -.12], [0, .5]][i];
    if (n.slot && n.g > .01) { n.px += (G.x + n.slot[0] * G.rx - n.px) * n.g; n.py += (G.y + n.slot[1] * G.ry - n.py) * n.g; }
  }
  g.lineWidth = 1;
  for (const n of N) for (const m of n.to) {
    if (n.o < .1 || m.o < .1) continue; const hi = act && (n === act || m === act);
    g.globalAlpha = Math.min(n.o, m.o) * (hi ? .95 : lit.length ? .05 : .17); g.strokeStyle = hi ? '#c4b5fd' : '#8b7bd0'; g.beginPath(); g.moveTo(n.px, n.py);
    g.quadraticCurveTo((n.px + m.px) * .375 + G.x * .25, (n.py + m.py) * .375 + G.y * .25, m.px, m.py); g.stroke();
  }
  lit.forEach((n, i) => { const b = g.createLinearGradient(G.x, G.y, n.px, n.py); b.addColorStop(0, '#fff0'); b.addColorStop(1, K[n.kind][1]); g.globalAlpha = n.g * .9; g.strokeStyle = b; g.lineWidth = 3.5 - i; g.beginPath(); g.moveTo(G.x, G.y); g.lineTo(n.px, n.py); g.stroke(); });
  const rank = n => (n === act ? 2e6 : 0) + (lit.includes(n) ? 1e6 : 0) + (n.kind === 'core' ? 1e5 : 0) - n.u;
  for (const n of [...N].sort((a, b) => rank(b) - rank(a))) {
    const near = act && (act === n || act.to.includes(n) || n.to.includes(act)), dim = lit.length && !n.g ? .25 : act && !near ? .35 : 1, al = n.o * Math.max(dim, n.g);
    const r = (n.kind === 'core' ? 7 : 4.5 + Math.min(4, n.to.length)) * (small ? .8 : 1) + n.g * 5 + (act === n ? 3 : 0);
    g.globalAlpha = al * .2; g.fillStyle = K[n.kind][1]; g.beginPath(); g.arc(n.px, n.py, r * 2.3, 0, 7); g.fill(); g.globalAlpha = al; g.beginPath(); g.arc(n.px, n.py, r, 0, 7); g.fill();
    if (al < .3) continue;
    const big = n.g > .5 || act === n; if (!big && lit.length) continue;
    let s = n.title; if (!big && s.length > 26) s = s.slice(0, 24).trimEnd() + '…';
    g.font = (big ? '650 15' : '13') + FONT; const w = g.measureText(s).width, y = n.py + r + (big ? 19 : 16), x = Math.max(w / 2 + 4, Math.min(W - w / 2 - 4, n.px)), B = [x - w / 2 - 3, y - 12, w + 6, 17];
    const hits = b => B[0] < b[0] + b[2] && B[0] + B[2] > b[0] && B[1] < b[1] + b[3] && B[1] + B[3] > b[1];
    if (!big && (boxes.some(hits) || N.some(m => m !== n && m.o > .5 && Math.abs(m.px - x) < w / 2 + 4 && Math.abs(m.py - y + 4) < 11))) continue;
    boxes.push(B); g.fillStyle = big ? '#fff' : n.u < 8 || n.kind === 'core' ? '#d9d4f3' : '#a19bc6'; g.fillText(s, x, y);
  }
  g.globalAlpha = 1;
  if (play) {
    const d = new Date(Date.now() - T * DAY * 1000), n = M.births.filter(b => b <= d / 1000).length;
    g.fillStyle = '#fff'; g.font = '750 ' + (small ? 26 : 44) + FONT; g.fillText(d.toLocaleDateString('en', {month: 'long', day: 'numeric', year: 'numeric'}), G.x, G.y + 8);
    g.fillStyle = '#d6d0f2'; g.font = (small ? 15 : 20) + FONT; g.fillText(many(n), G.x, G.y + (small ? 32 : 42));
  }
}
function stop() { play = 0; T = 0; $('grow').textContent = 'Watch it grow'; }
$('grow').onclick = () => { clear(); shut(); if (play) return stop(); T = Math.max(1, ...N.map(n => n.d)); play = T / 9000; N.forEach(n => { n.o = 0; n.f = 0; }); $('grow').textContent = 'Skip to today'; };
const hit = e => { const b = cv.getBoundingClientRect(), x = e.clientX - b.left, y = e.clientY - b.top; let best = null, d = 26; for (const n of N) { const q = Math.hypot(n.px - x, n.py - y); if (q < d && n.o > .5) { d = q; best = n; } } return best; };
cv.onpointermove = e => { hover = hit(e); cv.style.cursor = hover ? 'pointer' : ''; }; cv.onpointerleave = () => hover = null; cv.onclick = e => { const n = hit(e); if (n) open(n); };

// ── Start ─────────────────────────────────────────────────────────────────────
$('form').onsubmit = e => { e.preventDefault(); ask($('q').value); }; $('q').oninput = e => { if (!e.target.value) clear(); };
$('key').append(...Object.values(K).map(([n, c]) => el('span', {color: c}, el('i'), n)));
$('all').onclick = () => { shut(); list($('list').hidden); };
addEventListener('keydown', e => {
  if (e.key === 'Escape' && !editing) { if (!$('sheet').hidden) shut(); else { $('q').value = ''; clear(); } }
  if (e.key === '/' && !/INPUT|TEXTAREA/.test(document.activeElement.tagName)) { e.preventDefault(); $('q').focus(); }
});
size(); new ResizeObserver(size).observe(cv); requestAnimationFrame(draw); load();
setInterval(() => { if (!document.hidden && !editing && !play && !waking && $('over').hidden) load(); }, 20000);
if ('serviceWorker' in navigator && isSecureContext) navigator.serviceWorker.register('/app/sw.js', {scope: '/app'}).catch(() => {});
