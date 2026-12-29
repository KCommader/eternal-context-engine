'use strict';
// The ECE screen. No library, no outside request. Text from notes is only ever inserted as text, never as HTML.
const $ = i => document.getElementById(i), DAY = 86400;
const K = {core: ['Always loaded', '#00d4ff'], know: ['Notes', '#4ade80'], mem: ['Decisions and facts', '#c084fc'], skill: ['Skills', '#ffb020']};
const still = matchMedia('(prefers-reduced-motion:reduce)').matches, phone = () => innerWidth <= 900;
let M = null, N = [], editing = false, seenMap = '';

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) k.startsWith('on') ? e[k] = v : k === 'color' ? e.style.setProperty('--c', v) : v !== false && e.setAttribute(k, v);
  e.append(...kids.filter(k => k || k === 0));
  return e;
}
const button = (text, onclick, cls = 'act') => el('button', {class: cls, type: 'button', onclick}, text);

// ── Words ─────────────────────────────────────────────────────────────────────
const NAMES = {'claude-code': 'Claude Code', 'claude-ai': 'Claude', 'claude-desktop': 'Claude', 'claude': 'Claude', 'codex-mcp-client': 'Codex', 'codex': 'Codex',
  'cursor-vscode': 'Cursor', 'gemini-cli-mcp-client': 'Gemini', 'gemini-cli': 'Gemini', 'chatgpt': 'ChatGPT', 'antigravity-client': 'Antigravity', 'you': 'you', 'user': 'you', 'user_stated': 'you'};
const who = by => /^grok\b/.test(by) ? 'Grok' : !by || by.length > 28 || ['conversation', 'agent', 'ai', 'manual', 'ece', 'unknown'].includes(by) ? '' : NAMES[by] || by.replace(/[-_]+/g, ' ').replace(/^\p{L}/u, c => c.toUpperCase());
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
  const now = JSON.stringify({...m, now: 0}); if (now === seenMap) return; seenMap = now; wake();      // nothing new: leave the page alone
  M = m; const old = new Map(N.map(n => [n.id, n]));
  let rows = m.nodes;
  if (innerWidth <= 620) { const room = {core: 4, know: 14, mem: 10, skill: 5}; rows = rows.filter(n => room[n.kind]-- > 0); }
  const ids = new Set(rows.map(n => n.id)), rest = N.filter(n => !ids.has(n.id));
  rest.forEach(n => { if (!lit.includes(n)) n.gone = true; });      // it fades out where it was
  N = [...rows.map(n => Object.assign(old.get(n.id) || {}, n, {gone: false, guest: false})), ...rest];
  link(); place(); feed(); left(); head();
  if (!$('list').hidden && document.activeElement?.className !== 'find') list(true);
}
function link() { const by = new Map(N.map(n => [n.id, n])); N.forEach(n => n.to = (n.links || []).map(i => by.get(i)).filter(Boolean)); }
function head() {
  $('count').replaceChildren(el('b', {}, many(M.total)), phone() ? '' : ' on ' + (/^(127\.|localhost)/.test(location.hostname) ? 'this' : 'your') + ' computer');
  const seen = new Map(); M.agents.forEach(([a, t]) => { const n = who(a); if (n && !(seen.get(n) > t)) seen.set(n, t); });
  $('ais').replaceChildren(...[...seen].slice(0, 4).map(([n, t]) => { const on = Date.now() / 1000 - t < 900; return el('span', {class: on ? '' : 'off'}, on ? n : n + ', ' + ago(t)); }));
  if (!$('tries').childElementCount) {
    const titles = new Set(), top = M.nodes.filter(n => n.kind === 'know' && n.title.length < 32 && !titles.has(n.title) && titles.add(n.title)).sort((a, b) => b.used - a.used).slice(0, 3);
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
    if (!area.value.trim() || area.value === note.text) return done(), opened() && open(n);
    try {
      const r = await api('correct', {id: n.id, text: area.value, version: note.version});
      done(); toast('Corrected. Every AI reads the new text.', () => api('undo', {undo: r.undo}));
      const was = N.find(m => m.id === n.id); if (was) was.id = r.id; seenMap = '';
      await load(); if (opened()) open({...n, id: r.id});
    } catch (e) { tell(e); }
  }), button('Cancel', () => { done(); if (opened()) open(n); })));
  area.focus();
}
async function forget(n) {
  try {
    const r = await api('forget', {id: n.id});
    shut(); clear(); await load();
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
  shut(); fit(); list(false); N.forEach(n => { if (n.guest) n.gone = true; });
  lit = r.answers.map(a => { let n = N.find(m => m.id === a.id); if (!n) { n = {...a, guest: true}; N.push(n); } n.gone = false; return n; });
  link(); place(); wake();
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
function clear() { turn++; lit = []; N.forEach(n => { if (n.guest) n.gone = true; }); $('answers').hidden = true; $('tools').hidden = false; }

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
  const again = opened(); if (!again) from = document.activeElement;
  const near = here ? N.filter(m => here.to.includes(m) || m.to.includes(here)) : [];
  s.style.setProperty('--c', K[note.kind][1]); editing = false;
  s.replaceChildren(...[button('Close', shut), el('h2', {}, note.title), el('p', {class: 'm'}, K[note.kind][0] + '. ' + cap(credit(note)) + '.'), body,
    el('div', {class: 'row'}, note.edit && button('Correct', () => correct(note, body)), note.forget && button('Forget', () => forget(note)),
      M.obsidian && el('a', {class: 'act', href: 'obsidian://open?path=' + encodeURIComponent(note.path)}, 'Open in Obsidian')),
    !note.edit && el('p', {class: 'm'}, 'This file lives outside your vault, so it can only be read here.'),
    el('h3', {}, 'Connected to'), el('div', {class: 'row'}, ...(near.length ? near.slice(0, 14).map(m => button(m.title, () => open(m), 'q')) : ['Nothing on the map yet.'])),
    el('p', {class: 'm'}, note.file)].filter(Boolean));
  s.classList.remove('out'); s.hidden = false; s.scrollTop = 0; pinned = here || null; visit(here);
  if (again && !still) for (const k of s.children) k.animate([{opacity: 0, transform: 'translateY(8px)'}, {opacity: 1, transform: 'none'}], {duration: 220, easing: 'ease-out'});
  s.focus({preventScroll: true});
  if (edit) correct(note, body);
}
const opened = () => !$('sheet').hidden && !$('sheet').classList.contains('out');
function shut() {
  if (!opened()) return; const s = $('sheet'); s.classList.add('out'); setTimeout(() => { if (s.classList.contains('out')) { s.hidden = true; s.classList.remove('out'); } }, still ? 0 : 200);
  fit(); pinned = null; editing = false; from?.isConnected && from.focus?.({preventScroll: true});
}

// ── Every note ────────────────────────────────────────────────────────────────
function list(on) {
  const L = $('list'); L.hidden = !on; cv.hidden = on; $('all').setAttribute('aria-pressed', on); $('all').textContent = on ? 'Show the map' : 'All notes'; $('grow').hidden = on; if (on) $('fit').hidden = true;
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
// Every dot hangs from its place in time by a spring. Linked notes pull each other, close ones make room.
const cv = $('c'), g = cv.getContext('2d'), FONT = 'px Inter,"Avenir Next","Segoe UI Variable",Ubuntu,system-ui,sans-serif';
let W = 0, H = 0, D = 1, rot = 0, lit = [], hover = null, pinned = null, T = 0, play = 0, last = 0, G = null, old = 30, clock = 0;
let grab = null, mouse = null, V = {z: 1, x: 0, y: 0}; const C = {z: 1, x: 0, y: 0}, touches = new Map();
const F = u => .3 + .7 * Math.min(1, Math.log(1 + u) / Math.log(1 + old)), clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const SLOTS = [[-.44, -.12], [.44, -.12], [0, .5]];
const halo = Object.fromEntries(Object.entries(K).map(([k, [, c]]) => {      // the soft light, drawn once and reused
  const s = document.createElement('canvas'), x = s.getContext('2d'); s.width = s.height = 128;
  const r = x.createRadialGradient(64, 64, 0, 64, 64, 64); r.addColorStop(0, c + 'aa'); r.addColorStop(.35, c + '44'); r.addColorStop(.7, c + '12'); r.addColorStop(1, c + '00');
  x.fillStyle = r; x.fillRect(0, 0, 128, 128); return [k, s];
}));
function place() {
  const gcd = (a, b) => b ? gcd(b, a % b) : a;
  for (const [k, [start, arc]] of Object.entries({core: [0, 6.283], know: [-.55, 2.9], mem: [2.8, 1.65], skill: [4.6, 1]})) {
    const s = N.filter(n => n.kind === k && !n.gone); let step = Math.max(1, Math.round(s.length * .38)); while (gcd(step, s.length) > 1) step++;
    s.forEach((n, i) => { n.a = start + arc * ((i * step) % s.length + .5) / s.length; });
  }
  N.forEach((n, i) => {
    n.d = days(n.born); n.u = days(n.used); n.deg = N.filter(m => n.to.includes(m) || m.to.includes(n)).length;
    if (n.x === undefined) Object.assign(n, {a: n.a ?? i, x: Math.cos(n.a ?? i) * 24, y: Math.sin(n.a ?? i) * 24, vx: 0, vy: 0, hx: 0, hy: 0, ax: 0, ay: 0, o: 0, g: 0, h: 0, k: 1, l: 0, r: 5, ph: i * 2.4});
  });
  old = Math.max(14, ...N.filter(n => n.kind !== 'core').map(n => n.u));
}
function size() { const b = cv.getBoundingClientRect(); D = Math.min(devicePixelRatio || 1, 2); W = b.width; H = b.height; cv.width = W * D; cv.height = H * D; if (W && G) paint(0); }
function geo() { const wide = W > 620, top = wide ? 125 : 12, bot = wide ? (lit.length && !$('answers').hidden ? 200 : 70) : 12; return {x: W / 2, y: top + (H - top - bot) / 2, rx: W * (wide ? .42 : .43), ry: Math.max(40, (H - top - bot) / 2 - 14)}; }

function look(z, x, y) { V = {z: clamp(z, .6, 6), x, y}; V.x = clamp(V.x, -W * .6 * V.z, W * .6 * V.z); V.y = clamp(V.y, -H * .6 * V.z, H * .6 * V.z); const home = Math.abs(V.z - 1) < .02 && Math.hypot(V.x, V.y) < 6; $('fit').hidden = home; cv.style.touchAction = home ? 'pan-y' : 'none'; }
const fit = () => look(1, 0, 0);
function zoom(by, px = G.x, py = G.y) { const z = clamp(V.z * by, .6, 6), k = z / V.z, x = px - G.x, y = py - G.y; look(z, x - (x - V.x) * k, y - (y - V.y) * k); }
function visit(n) {      // glide until the note sits in the part of the map its page leaves free
  if (W <= 900 || !n || n.hx === undefined) return;
  const z = Math.max(1.35, Math.min(V.z, 2.5)), free = W - Math.min(560, W); look(z, Math.max(110, free / 2) - W / 2 - n.hx * z, -n.hy * z);
}

function homes() {
  for (const n of N) {
    const on = !n.gone && n.d >= T, i = lit.indexOf(n), age = T > n.u ? n.d - T : n.u - T, f = n.kind === 'core' ? .15 : F(Math.max(0, age)), a = n.a + (n.kind === 'core' ? rot * 3 : rot);
    n.on = on; n.i = i;
    if (i >= 0) { n.hx = SLOTS[i][0] * G.rx; n.hy = SLOTS[i][1] * G.ry; }
    else { n.hx = Math.cos(a) * G.rx * f; n.hy = Math.sin(a) * G.ry * f; if (!still) { n.hx += Math.sin(clock * .5 + n.ph) * 3.5; n.hy += Math.cos(clock * .41 + n.ph * 1.7) * 3.5; } }
    if (!on && T) { n.x = Math.cos(a) * 20; n.y = Math.sin(a) * 20; n.vx = n.vy = 0; }
    n.size = ((n.kind === 'core' ? 7 : 4.5 + Math.min(4, n.deg * .7)) * (W <= 620 ? .8 : 1));
  }
}
function step(h) {
  for (const n of N) { const k = n.i >= 0 ? 30 : 15; n.ax = (n.hx - n.x) * k - n.vx * 6.2; n.ay = (n.hy - n.y) * k - n.vy * 6.2; }
  for (const n of N) for (const m of n.to) {
    if (n.i >= 0 || m.i >= 0 || n.o < .4 || m.o < .4) continue;
    const x = (m.x - m.hx) - (n.x - n.hx), y = (m.y - m.hy) - (n.y - n.hy), a = 26 / (1 + n.deg * .25), b = 26 / (1 + m.deg * .25);
    n.ax += x * a; n.ay += y * a; m.ax -= x * b; m.ay -= y * b;
  }
  for (let i = 0; i < N.length; i++) { const n = N[i]; if (!n.on) continue; for (let j = i + 1; j < N.length; j++) {
    const m = N[j]; if (!m.on || n.i >= 0 || m.i >= 0) continue;
    const held = grab && (grab.n === n || grab.n === m), room = (n.size + m.size) * 1.5 + (held ? 26 : 10), x = m.x - n.x, y = m.y - n.y;
    if (Math.abs(x) >= room || Math.abs(y) >= room) continue;
    const d = Math.hypot(x, y) || .01; if (d >= room) continue;
    const p = (room - d) * 48 / d; n.ax -= x * p; n.ay -= y * p; m.ax += x * p; m.ay += y * p;
  } }
  for (const n of N) {
    if (grab?.n === n && grab.moved) { n.ax = (grab.x - n.x) * 620 - n.vx * 46; n.ay = (grab.y - n.y) * 620 - n.vy * 46; }
    n.vx += n.ax * h; n.vy += n.ay * h; n.x += n.vx * h; n.y += n.vy * h;
  }
}
// At rest the map drifts a few pixels a second: 20 drawings a second look the same and cost half.
let brisk = 0; const wake = () => { brisk = performance.now() + 2500; };
for (const e of ['pointermove', 'pointerdown', 'wheel', 'keydown', 'resize']) addEventListener(e, wake, {capture: true, passive: true});
function draw(ms) {
  requestAnimationFrame(draw);
  if (ms > brisk && !play && !grab && ms - last < 45) return;
  const dt = Math.min(ms - last, 50) / 1000; last = ms;
  if (!W || document.hidden || cv.hidden) return;
  paint(dt);
}
function paint(dt) {
  hover = mouse && !grab ? hit(...mouse) : null;      // the map can move under a still mouse
  const act = grab?.n || hover || pinned, small = W <= 620, near = rate => still ? 1 : 1 - Math.exp(-dt * rate);
  clock += dt; if (!still && !act) rot += dt * .016;
  if (play) { T = Math.max(0, T - dt * 1000 * play); if (!T) stop(); }
  const t = geo(); G = G || t; for (const k in t) G[k] += (t[k] - G[k]) * near(7);
  for (const k in C) C[k] += (V[k] - C[k]) * near(grab && !grab.n ? 30 : 9);
  homes();
  if (still) N.forEach(n => { if (grab?.n !== n) { n.x = n.hx; n.y = n.hy; n.vx = n.vy = 0; } });
  if (dt && (!still || grab)) { const times = Math.ceil(dt * 120); for (let i = 0; i < times; i++) step(dt / times); }

  const X = G.x + C.x, Y = G.y + C.y, Z = C.z, swell = Math.pow(Z, .55);
  g.setTransform(D, 0, 0, D, 0, 0); g.clearRect(0, 0, W, H); g.globalAlpha = 1;
  const glow = g.createRadialGradient(X, Y, 0, X, Y, G.rx * .62 * Z); glow.addColorStop(0, '#3a1f86aa'); glow.addColorStop(.45, '#1d124766'); glow.addColorStop(1, '#07070f00'); g.fillStyle = glow; g.fillRect(0, 0, W, H);
  g.textAlign = 'center'; g.lineJoin = 'round'; const boxes = [];
  const words = (s, x, y, color) => { g.strokeStyle = '#07070fd9'; g.lineWidth = 4; g.strokeText(s, x, y); g.fillStyle = color; g.fillText(s, x, y); };
  g.font = 13 + FONT;
  const rings = [[1, 'yesterday'], [7, 'last week'], [30, 'last month'], [182, 'six months']].filter(r => r[0] < old * .55).concat([[old, 'the beginning']]);
  rings.forEach(([u, s], i) => {
    const f = F(u) * Z, end = i === rings.length - 1; g.strokeStyle = '#8b5cf62e'; g.lineWidth = 1; g.beginPath(); g.ellipse(X, Y, G.rx * f, G.ry * f, 0, 0, 7); g.stroke();
    if (!end && (lit.length || small && i && Z < 1.5)) return;
    const y = Y + G.ry * f, w = g.measureText(s).width + 14; words(s, X, y + 4, '#8d86b8'); boxes.push([X - w / 2, y - 9, w, 18]);
  });
  if (play) boxes.push([G.x - (small ? 130 : 225), G.y - 34, small ? 260 : 450, 88]);

  for (const n of N) {
    const close = act && (act === n || act.to.includes(n) || n.to.includes(act));
    n.o += ((n.on ? 1 : 0) - n.o) * near(n.gone ? 9 : 5); n.g += ((n.i >= 0 ? 1 : 0) - n.g) * near(6); n.h += ((act === n ? 1 : 0) - n.h) * near(12);
    n.k += ((lit.length ? (n.i >= 0 ? 1 : .22) : act && !close ? .28 : 1) - n.k) * near(8);
    n.r = (n.size * swell + n.g * 5 + n.h * 3.5) * Math.min(1, n.o * 1.15); n.px = X + n.x * Z; n.py = Y + n.y * Z;
  }
  if (N.some(n => n.gone && n.o < .02)) { N = N.filter(n => !(n.gone && n.o < .02)); link(); }

  for (const n of N) for (const m of n.to) {
    const o = Math.min(n.o, m.o); if (o < .05) continue;
    const hi = Math.max(n.h, m.h), cx = (n.px + m.px) * .4 + X * .2, cy = (n.py + m.py) * .4 + Y * .2;
    g.globalAlpha = o * Math.max(.2 * Math.min(n.k, m.k), hi * .9); g.strokeStyle = hi > .3 ? '#c4b5fd' : '#8b7bd0'; g.lineWidth = 1 + hi * .8; g.beginPath(); g.moveTo(n.px, n.py); g.quadraticCurveTo(cx, cy, m.px, m.py); g.stroke();
    if (hi > .1 && !still) {      // a spark runs from the note you touch to the ones it knows
      const [a, b] = n.h > m.h ? [n, m] : [m, n], q = (clock * .55 + b.ph) % 1, p = 1 - q;
      g.globalAlpha = hi * Math.sin(q * Math.PI); g.fillStyle = '#fff'; g.beginPath(); g.arc(p * p * a.px + 2 * p * q * cx + q * q * b.px, p * p * a.py + 2 * p * q * cy + q * q * b.py, 2, 0, 7); g.fill();
    }
  }
  lit.forEach((n, i) => { const b = g.createLinearGradient(X, Y, n.px, n.py); b.addColorStop(0, '#fff0'); b.addColorStop(1, K[n.kind][1]); g.globalAlpha = n.g * .9; g.strokeStyle = b; g.lineWidth = 3.5 - i; g.beginPath(); g.moveTo(X, Y); g.lineTo(n.px, n.py); g.stroke(); });

  for (const n of N) {
    const al = n.o * Math.max(n.k, n.g, n.h), R = n.r * (3 + n.h * .8); if (al < .02 || n.px < -60 || n.px > W + 60 || n.py < -60 || n.py > H + 60) continue;
    g.globalAlpha = al * .8; g.drawImage(halo[n.kind], n.px - R, n.py - R, R * 2, R * 2);
    g.globalAlpha = al; g.fillStyle = K[n.kind][1]; g.beginPath(); g.arc(n.px, n.py, n.r, 0, 7); g.fill();
  }

  // Names fade in and out. One that is already showing keeps its place, so they never flicker.
  const rank = n => n.h * 2e6 + (n.i >= 0 ? 1e6 : 0) + (n.kind === 'core' ? 1e5 : 0) + (n.l > .5 ? 5e4 : 0) + n.deg * 30 - n.u, moving = Math.abs(C.z - V.z) > .02;
  for (const n of [...N].sort((a, b) => rank(b) - rank(a))) {
    const big = n.i >= 0 || act === n; let s = n.title; if (!big && Z < 1.8 && s.length > 26) s = s.slice(0, 24).trimEnd() + '…';
    g.font = (big ? '650 15' : '13') + FONT; const w = g.measureText(s).width, y = n.py + n.r + (big ? 19 : 16), x = big ? clamp(n.px, w / 2 + 4, W - w / 2 - 4) : n.px, B = [x - w / 2 - 3, y - 12, w + 6, 17];
    const hits = b => B[0] < b[0] + b[2] && B[0] + B[2] > b[0] && B[1] < b[1] + b[3] && B[1] + B[3] > b[1], inside = big || B[0] > (Z > 1.1 ? -20 : 0) && B[0] + B[2] < W + (Z > 1.1 ? 20 : 0);
    const show = n.on && inside && (big || !lit.length && !(moving && n.l < .1) && !boxes.some(hits) && !N.some(m => m !== n && m.o > .5 && Math.abs(m.px - x) < w / 2 + 3 && Math.abs(m.py - y + 4) < 9));
    n.l += ((show ? 1 : 0) - n.l) * near(show ? 7 : 11); if (show) boxes.push(B);
    const al = n.l * n.o * Math.max(n.k, n.h); if (al < .03) continue;
    g.globalAlpha = al; words(s, x, y, big ? '#fff' : n.u < 8 || n.kind === 'core' ? '#d9d4f3' : '#a19bc6');
  }
  g.globalAlpha = 1;
  if (play) {
    const d = new Date(Date.now() - T * DAY * 1000), n = M.births.filter(b => b <= d / 1000).length;
    g.font = '750 ' + (small ? 26 : 44) + FONT; words(d.toLocaleDateString('en', {month: 'long', day: 'numeric', year: 'numeric'}), G.x, G.y + 8, '#fff');
    g.font = (small ? 15 : 20) + FONT; words(many(n), G.x, G.y + (small ? 32 : 42), '#d6d0f2');
  }
}
function stop() { play = 0; T = 0; $('grow').textContent = 'Watch it grow'; }
$('grow').onclick = () => { clear(); shut(); fit(); if (play) return stop(); T = Math.max(1, ...N.map(n => n.d)); play = T / 9000; N.forEach(n => { n.o = n.l = 0; }); $('grow').textContent = 'Skip to today'; };

// ── Touching the map: pull a dot, move the map, zoom ──────────────────────────
const at = e => { const b = cv.getBoundingClientRect(); return [e.clientX - b.left, e.clientY - b.top]; };
const hit = (x, y) => { let best = null, d = 1e9; for (const n of N) { const q = Math.hypot(n.px - x, n.py - y) - n.r; if (q < 14 && q < d && n.o > .5 && !n.gone) { d = q; best = n; } } return best; };
const world = (x, y) => [(x - G.x - C.x) / C.z, (y - G.y - C.y) / C.z];
cv.addEventListener('touchstart', e => { const [x, y] = at(e.touches[0]); if (e.touches.length > 1 || hit(x, y)) e.preventDefault(); }, {passive: false});
cv.onpointerdown = e => {
  if (e.button || !G) return; const [x, y] = at(e); touches.set(e.pointerId, [x, y]); cv.setPointerCapture(e.pointerId);
  if (touches.size > 1) { grab = null; return; }
  const n = hit(x, y); grab = {n, sx: x, sy: y, lx: x, ly: y, vx: 0, vy: 0, t: e.timeStamp, moved: false}; if (n) { [grab.x, grab.y] = world(x, y); cv.style.cursor = 'grabbing'; }
};
cv.onpointermove = e => {
  const [x, y] = at(e);
  if (!touches.has(e.pointerId)) { if (e.pointerType === 'mouse' && G) { mouse = [x, y]; cv.style.cursor = hit(x, y) ? 'pointer' : 'grab'; } return; }
  if (touches.size === 2) {
    const other = [...touches].find(([i]) => i !== e.pointerId)[1], was = touches.get(e.pointerId), a = Math.hypot(was[0] - other[0], was[1] - other[1]), b = Math.hypot(x - other[0], y - other[1]);
    if (a > 8 && b > 8) zoom(b / a, (x + other[0]) / 2, (y + other[1]) / 2); look(V.z, V.x + (x - was[0]) / 2, V.y + (y - was[1]) / 2); touches.set(e.pointerId, [x, y]); return;
  }
  touches.set(e.pointerId, [x, y]); if (!grab) return;
  if (!grab.moved && Math.hypot(x - grab.sx, y - grab.sy) < 5) return;
  grab.moved = true; cv.style.cursor = 'grabbing';
  if (grab.n) [grab.x, grab.y] = world(x, y);
  else { const dt = Math.max(1, e.timeStamp - grab.t); grab.vx = grab.vx * .7 + (x - grab.lx) / dt * .3; grab.vy = grab.vy * .7 + (y - grab.ly) / dt * .3; look(V.z, V.x + x - grab.lx, V.y + y - grab.ly); }
  grab.lx = x; grab.ly = y; grab.t = e.timeStamp;
};
cv.onpointerup = cv.onpointercancel = e => {
  const was = grab; touches.delete(e.pointerId); grab = null; cv.style.cursor = 'grab'; if (!was || e.type === 'pointercancel') return;
  if (!was.moved) { if (was.n) open(was.n); else if (opened()) shut(); return; }
  if (!was.n && e.timeStamp - was.t < 60) look(V.z, V.x + was.vx * 170, V.y + was.vy * 170);      // it keeps gliding a little
};
cv.onpointerleave = () => { mouse = null; }; cv.ondblclick = e => { const [x, y] = at(e); if (!hit(x, y)) V.z > 1.05 ? fit() : zoom(2, x, y); };
cv.addEventListener('wheel', e => { if (!G || phone() && !e.ctrlKey) return; e.preventDefault(); const [x, y] = at(e); zoom(Math.exp(-clamp(e.deltaY * (e.deltaMode ? 24 : 1), -240, 240) * (e.ctrlKey ? .009 : .0018)), x, y); }, {passive: false});
$('fit').onclick = fit;

// ── Start ─────────────────────────────────────────────────────────────────────
$('form').onsubmit = e => { e.preventDefault(); ask($('q').value); }; $('q').oninput = e => { if (!e.target.value) clear(); };
$('key').append(...Object.values(K).map(([n, c]) => el('span', {color: c}, el('i'), n)));
$('all').onclick = () => { shut(); list($('list').hidden); };
addEventListener('keydown', e => {
  if (e.key === 'Escape' && !editing) { if (opened()) shut(); else { $('q').value = ''; clear(); } }
  if (e.key === '/' && !/INPUT|TEXTAREA/.test(document.activeElement.tagName)) { e.preventDefault(); $('q').focus(); }
  if (!/INPUT|TEXTAREA/.test(document.activeElement.tagName) && !e.ctrlKey && !e.metaKey && G) { if (e.key === '+' || e.key === '=') zoom(1.35); if (e.key === '-') zoom(1 / 1.35); if (e.key === '0') fit(); }
});
size(); new ResizeObserver(size).observe(cv); requestAnimationFrame(draw); load();
setInterval(() => { if (!document.hidden && !editing && !play && !waking && $('over').hidden) load(); }, 20000);
if ('serviceWorker' in navigator && isSecureContext) navigator.serviceWorker.register('/app/sw.js', {scope: '/app'}).catch(() => {});
