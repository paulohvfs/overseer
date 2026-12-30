// The panel. What agents write is only ever put in the page as text, never as markup.

const POLL_MS = 1500;
const AGENTS = { claude: 'Claude', codex: 'Codex', antigravity: 'Antigravity', opencode: 'OpenCode', devin: 'Devin', devin_plan: 'Devin Plan' };
const ROLES = {
  chat: 'Assistant', implement: 'Builder', implement_strong: 'Senior builder', review: 'Reviewer', re_review: 'Fix reviewer',
  final_review: 'Final reviewer', visual: 'Visual reviewer', explore: 'Explorer', investigate: 'Investigator', plan: 'Planner', mediate: 'Mediator', product_owner: 'Product owner',
};
const ROLE_HELP = {
  chat: 'Answers questions and does small tasks.', implement: 'Builds the next piece of the plan.', implement_strong: 'Takes on risky work and earlier failures.',
  review: 'Checks another agent’s commit, then approves it or sends it back.', re_review: 'Checks that the fixes solve what the review found.', final_review: 'Reviews a finished block of work.',
  visual: 'Takes screenshots and judges how it looks.', explore: 'Explores the code without changing it.', investigate: 'Digs into a bug or a design question.', plan: 'Divides the next epic into stories.',
  mediate: 'Finds out why the review keeps sending a story back, and says how it goes on.',
  product_owner: 'Answers as Overseer when you say what you want, and makes stories of it. It does not open the code.',
};
const DOING = {
  chat: 'Answering you', implement: 'Writing', implement_strong: 'Writing a hard part', review: 'Reviewing', re_review: 'Checking the fixes', final_review: 'Final review',
  visual: 'Checking the look', explore: 'Exploring', investigate: 'Investigating', plan: 'Planning the stories', mediate: 'Finding out why it comes back', product_owner: 'Making stories of what you want',
};
// What a turn is doing, what it did, and on what when no story tells it
const TASKS = {
  chat: ['talking with you', 'talked with you'], explore: ['looking around the code', 'looked around the code'], plan: ['planning the next stories', 'planned the next stories'],
  implement: ['building', 'built', 'the next piece'], implement_strong: ['building', 'built', 'a hard piece'], fix: ['fixing', 'fixed', 'what was found'],
  review: ['reviewing', 'reviewed', 'the work'], re_review: ['checking the fixes in', 'checked the fixes in', 'the work'], final_review: ['doing the final review of', 'did the final review of', 'the whole block'],
  visual: ['checking the look of', 'checked the look of', 'the work'], investigate: ['looking into', 'looked into', 'a problem'], mediate: ['finding out why the review sends back', 'found out why the review sent back', 'the work'], product_owner: ['making stories of', 'made stories of', 'what you want'],
};
// How an agent that looked at why the review keeps sending a story back had it go on
const LOOKED = {
  go_on: 'looked at why it kept coming back, and said how to go on', other_builder: 'looked at why it kept coming back, and has another agent go on',
  take_out: 'looked at why it kept coming back, and took out what was there before', ask: 'looked at why it kept coming back, and asks you',
};
const EFFORTS = { low: 'Low', medium: 'Medium', high: 'High', xhigh: 'Extra high', max: 'Maximum' };
const KINDS = { read: 'Read', search: 'Searched', edit: 'Edited', test: 'Ran checks', build: 'Built', run: 'Ran commands', git: 'Used git', web: 'Browsed the web', agent: 'Used helpers', skill: 'Used skills' };
const TABS = [['story', 'Conversation'], ['commands', 'Commands'], ['assets', 'Assets'], ['roles', 'Roles and effort'], ['skills', 'Skills'], ['instructions', 'Instructions']];

// --- The key in the address that Overseer opened. It leaves the address bar, and this browser keeps it: the bare address is enough later.
const told = new URLSearchParams(location.hash.slice(1));
const given = told.get('token');
let token = given || '';
try {
  if (given) localStorage.setItem('overseer-panel', given);
  else token = localStorage.getItem('overseer-panel') || '';
} catch { /* The browser blocks storage: a reload asks for the address again. */ }
if (given) history.replaceState(null, '', location.pathname + (told.get('project') ? `#/${told.get('project')}` : ''));

const remembered = (key, value) => { try { if (value === undefined) return localStorage.getItem(key); localStorage.setItem(key, value); } catch { /* The browser blocks storage. */ } return null; };

// --- Two looks of the same page. Each browser keeps its own: first the colors around the page, in the dark and in the light.
const LOOKS = {
  pro: { name: 'Pro', about: 'Sober colors. A mark on each agent tells its job.', around: ['#0c0e11', '#f5f6f8'] },
  playful: { name: 'Playful', about: 'Drawn mascots that dress for the job.', around: ['#162a33', '#fbfdfc'] },
};
const LOOK = 'overseer-look';
let look = Object.hasOwn(LOOKS, remembered(LOOK)) ? remembered(LOOK) : 'pro';
function wear() {
  document.getElementById('pro').disabled = look !== 'pro';
  document.querySelectorAll('meta[name="theme-color"]').forEach((meta, i) => { meta.content = LOOKS[look].around[i]; });
}
wear();
function changeLook(name) {
  if (!Object.hasOwn(LOOKS, name) || name === look) return;
  look = name;
  wear();
  painted = new WeakMap();
  shown = '';
  const at = scrollY;
  draw();
  scrollTo(0, at);
}
addEventListener('storage', (event) => { if (event.key === LOOK) changeLook(event.newValue); }); // chosen in another tab
function showLooks() {
  const putOn = (name) => { remembered(LOOK, name); changeLook(name); };
  const pick = (name) => { sheet.close(); putOn(name); document.querySelector('[data-k="look"]')?.focus({ preventScroll: true }); };
  const turn = (event) => { // the arrows only try a look on: Enter, or a click, takes it
    if (!/^Arrow/.test(event.key)) return;
    event.preventDefault();
    putOn(Object.keys(LOOKS).find((name) => name !== look));
    showLooks();
    sheet.querySelector('[aria-checked="true"]').focus();
  };
  openSheet('Look', h('div', { class: 'stack' }, h('p', { class: 'soft' }, 'Only for this browser. The page says and does the same in both.'), h('div', { class: 'looks', role: 'radiogroup', 'aria-label': 'Look', onkeydown: turn }, Object.entries(LOOKS).map(([name, l]) =>
    h('button', { class: name, role: 'radio', 'aria-checked': String(name === look), tabindex: name === look ? '0' : '-1', 'data-k': `look-${name}`, onclick: () => pick(name) }, h('span', { class: 'trio' }, Object.keys(AGENTS).slice(0, 3).map((agent) => mascot(agent, { still: true, as: name }))), h('b', {}, l.name), h('span', { class: 'soft small' }, l.about))))));
}

// When somebody last did something here. While they are at the panel, no alert goes to their phone.
let touched = Date.now();
let pointer = '';
for (const kind of ['pointerdown', 'pointermove', 'keydown', 'wheel', 'touchmove']) addEventListener(kind, (event) => {
  const at = `${event.screenX} ${event.screenY}`;
  if (kind === 'pointermove' && at === pointer) return; // the page moved under it, and nobody did anything
  if (kind === 'pointermove') pointer = at;
  touched = Date.now();
}, { passive: true, capture: true });
async function call(path, body, signal) {
  const options = { signal, headers: { 'X-Overseer-Token': token, ...(document.hidden ? {} : { 'X-Overseer-Touched': String(Math.max(0, Math.round((Date.now() - touched) / 1000))) }) } };
  if (body) Object.assign(options, { method: 'POST', body: JSON.stringify(body), headers: { ...options.headers, 'Content-Type': 'application/json' } });
  const reply = await fetch(path, options).catch(() => null);
  if (!reply || [502, 503, 504].includes(reply.status)) throw new Error('gone'); // what stands between them answers for a panel that is closed
  unheard = 0;
  const data = await reply.json().catch(() => { if (signal?.aborted) throw new Error('gone'); return {}; });
  if (!reply.ok) throw new Error(data.error || `error ${reply.status}`);
  return data;
}
const query = (path, values) => `${path}?${new URLSearchParams(values)}`;

// --- Small helpers
function h(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (name.startsWith('on')) node.addEventListener(name.slice(2), value);
    else if (name === 'class') node.className = value;
    else if (name === 'vars') for (const [k, v] of Object.entries(value)) node.style.setProperty(k, v);
    else if (name in node && typeof value !== 'string') node[name] = value;
    else node.setAttribute(name, value === true ? '' : value);
  }
  node.append(...children.flat(3).filter((c) => c !== null && c !== undefined && c !== false && c !== ''));
  return node;
}
// `code` and **strong** as agents write them in a line; the rest stays as it is
const onward = (href, key, text) => h('a', { class: 'onward', href, 'data-k': key }, text, icon('i-onward'));
const outside = () => h('span', { class: 'out', title: 'Opens in another tab' }, icon('i-out'));
const inline = (text) => text.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/).map((part) => (/^`.+`$/.test(part) ? h('code', {}, part.slice(1, -1)) : /^\*\*.+\*\*$/.test(part) ? h('b', {}, part.slice(2, -2)) : part));
// Markdown as the agents write it in a story: headings, lists and paragraphs
function prose(text) {
  const made = [];
  let last = null;
  let code = null;
  for (const line of text.split('\n')) {
    if (/^\s*```/.test(line)) { if (!code) made.push(code = h('pre', {})); else code = null; last = null; continue; }
    if (code) { code.append(`${line}\n`); continue; }
    const heading = line.match(/^(#{1,6})\s+(.+)/);
    const item = line.match(/^\s*(?:[-*•]|\d+[.)])\s+(?:\[[ xX]?\]\s+)?(.+)/);
    const row = line.match(/^\s*\|(.+)\|\s*$/);
    if (!line.trim()) { last = null; continue; }
    if (row) {
      if (/^[\s|:-]+$/.test(line)) continue;
      if (last?.tagName !== 'TABLE') made.push(last = h('table', {}));
      last.append(h('tr', {}, row[1].split(/(?<!\\)\|/).map((cell) => h(last.rows.length ? 'td' : 'th', {}, inline(cell.trim())))));
    } else if (heading) { made.push(h(heading[1].length > 2 ? 'h4' : 'h3', {}, inline(heading[2]))); last = null; }
    else if (item) { if (last?.tagName !== 'UL') made.push(last = h('ul', {})); last.append(h('li', {}, inline(item[1]))); }
    else if (last && last.tagName !== 'TABLE') (last.tagName === 'UL' ? last.lastChild : last).append(' ', ...inline(line.trim()));
    else made.push(last = h('p', {}, inline(line.trim())));
  }
  return made;
}
function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('class', 'icon');
  svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  use.setAttribute('href', `#${name}`);
  svg.append(use);
  return svg;
}
const nameOf = (agent) => AGENTS[agent] || (agent ? agent[0].toUpperCase() + agent.slice(1) : '');
const ownOf = (agent) => `of-${agent in AGENTS ? agent : 'other'}`;
const cliOf = (agent) => (agent === 'devin_plan' ? 'devin' : agent); // both have the same login, services and character, which is in another color
const bodyOf = (agent) => (agent in AGENTS ? cliOf(agent) : 'other');
const now = () => Date.now() / 1000;
const listed = (names) => new Intl.ListFormat('en-GB').format(names);
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
function span(seconds) {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min${s < 600 ? ` ${s % 60} s` : ''}`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
  return plural(Math.floor(s / 86400), 'day');
}
// The day is told only when the time alone could mean another one: "00:20" is clear at 22:00.
const isNear = (at) => (at > now() && at - now() < 12 * 3600) || isToday(at); // so the time says it
const dateOf = (at) => new Date(at * 1000).toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' });
function clock(at) {
  const time = new Date(at * 1000).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
  return isNear(at) ? time : `${dateOf(at)} ${time}`;
}
const size = (bytes) => (bytes < 1024 ? `${bytes} B` : bytes < 1048576 ? `${Math.round(bytes / 1024)} KB` : `${(bytes / 1048576).toFixed(1)} MB`);
const timer = (since) => (since ? h('span', { class: 'num', 'data-since': String(since) }, span(now() - since)) : '');
setInterval(() => { for (const node of document.querySelectorAll('[data-since]')) node.textContent = span(now() - Number(node.dataset.since)); }, 1000);

function toast(text, bad = false) {
  const node = h('div', { class: `toast${bad ? ' bad' : ''}` }, typeof text === 'string' ? inline(text) : text);
  const box = document.getElementById('toasts');
  box.append(node);
  // Shown again, it comes over a window that was opened since
  if (box.showPopover) { box.hidePopover(); box.showPopover(); }
  setTimeout(() => node.remove(), bad ? 9000 : 4500);
}
async function act(work, done) {
  try {
    const result = await work();
    if (done) toast(typeof done === 'function' ? done(result) : done);
    await refresh(true);
    return result;
  } catch (error) {
    toast(error.message === 'gone' ? 'The panel is closed. Run `overseer panel` to open it again.' : error.message, true);
    return null;
  }
}

// Draws a part of the page again only when what it shows changed, so that animations, focus and selections last.
let painted = new WeakMap();
function paint(node, data, build) {
  const seen = JSON.stringify(data);
  if (painted.get(node) === seen) return;
  painted.set(node, seen);
  const focused = node.contains(document.activeElement) ? document.activeElement.getAttribute('data-k') : null;
  const scrolled = [...node.querySelectorAll('[data-scroll]')].map((n) => [n.dataset.scroll, n.scrollTop, n.scrollLeft]);
  node.replaceChildren(...[build(data)].flat(3).filter(Boolean));
  if (focused) node.querySelector(`[data-k="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
  for (const [key, top, left] of scrolled) { const n = node.querySelector(`[data-scroll="${CSS.escape(key)}"]`); if (n) { n.scrollTop = top; n.scrollLeft = left; } }
}
// The same for a list that grows, of [key, class, data, build]: what is there stays, so that a selection in it lasts while more comes
function paintList(node, items) {
  const there = new Map([...node.children].map((child) => [child.dataset.part, child]));
  const wanted = items.map(([key, cls, data, build]) => { const child = there.get(key) || h('div', { 'data-part': key }); child.className = cls; paint(child, data, build); return child; });
  for (const child of [...node.children]) if (!wanted.includes(child)) child.remove();
  wanted.forEach((child, i) => { if (node.children[i] !== child) node.insertBefore(child, node.children[i] || null); });
}

// --- The characters, one for each agent. In the playful look what it wears and holds is its role.
const art = {};
async function loadArt() {
  const names = ['claude', 'codex', 'antigravity', 'opencode', 'devin', 'other', 'overseer', 'gear', 'icons'];
  await Promise.all(names.map(async (name) => {
    const text = await (await fetch(`/art/${name}.svg`)).text();
    art[name] = document.importNode(new DOMParser().parseFromString(text, 'image/svg+xml').documentElement, true);
  }));
  document.getElementById('art').append(art.icons);
}
function gear(id) {
  const part = art.gear.querySelector(`#${id.replace(/plan$/, 'explore').replace(/mediate$/, 'investigate').replace(/product_owner$/, 'explore')}`)?.cloneNode(true);
  part?.removeAttribute('id');
  return part || '';
}
function drawing(agent, role, state, buried) {
  const svg = art[bodyOf(agent)].cloneNode(true);
  const asleep = state === 'resting';
  const hat = state === 'gone' ? 'halo' : asleep ? 'sleep' : role;
  if (hat) svg.querySelector(`[data-slot="${hat === 'chat' ? 'ears' : 'hat'}"]`)?.append(gear(`hat-${hat}`));
  if (buried) svg.append(gear('grave'));
  if (role && !asleep) svg.querySelector('[data-slot="tool"]')?.append(gear(`tool-${role}`));
  return svg;
}
// In the pro look the light tells whether it is on, and one mark in the corner what its job is or why it has none. A large
// picture has its job in words next to it, so there the mark only tells what is wrong.
const JOBS = { chat: 'i-note', implement: 'i-code', implement_strong: 'i-bolt', review: 'i-eye', re_review: 'i-checks', final_review: 'i-shield', visual: 'i-camera', explore: 'i-compass', investigate: 'i-bug', plan: 'i-plan', mediate: 'i-scales', product_owner: 'i-story' };
const LIGHTS = { resting: 'rest', away: 'off', left_out: 'off', gone: 'gone' };
const MARKS = { resting: 'i-clock', away: 'i-warn', locked: 'i-key', left_out: 'i-minus' };
const shots = new Map(); // each is asked for once: the panel lets the browser keep nothing
function shot(name) {
  const img = h('img', { alt: '', decoding: 'sync' });
  if (!shots.has(name)) {
    shots.set(name, fetch(`/art/pro/${name}.webp`).then(async (reply) => {
      if (!reply.ok) throw new Error(name);
      shots.set(name, URL.createObjectURL(await reply.blob()));
      return shots.get(name);
    }).catch(() => { shots.delete(name); return ''; }));
  }
  const got = shots.get(name);
  if (typeof got === 'string') img.src = got; else got.then((url) => { if (url) img.src = url; });
  return img;
}
function posed(agent, role, state, moves, large) {
  const who = bodyOf(agent);
  const light = LIGHTS[state] || LIGHTS[state === 'locked' && 'away'] || 'on';
  const mark = MARKS[state] || (!large && role && state !== 'ready' && state !== 'gone' && (JOBS[role] || 'i-agent'));
  return h('span', { class: `shot ${state || 'plain'} of-${who} ${ownOf(agent)}` }, shot(`${who}-${light}`), moves ? [shot(`${who}-on-1`), who === 'codex' ? '' : shot(`${who}-on-2`)] : '', mark ? h('i', { class: 'mark' }, icon(mark)) : '');
}
function mascot(agent, { role = '', state = 'ready', still = false, as = look } = {}) {
  if (as === 'pro') return h('span', { class: `mascot${still ? ' still' : ''}` }, posed(agent, role, state, state === 'working' && !still, true));
  const classes = ['mascot', state === 'resting' && 'asleep', state === 'gone' && 'gone', ['away', 'locked', 'left_out'].includes(state) && 'away', state === 'working' && `works does-${role}`, still && 'still'];
  return h('span', { class: classes.filter(Boolean).join(' ') }, drawing(agent, role, state, state === 'gone'));
}
function face(agent, { role = '', state = '', tiny = false } = {}) {
  if (!agent) return h('span', { class: `face of-overseer${tiny ? ' tiny' : ''}` }, h('span', { class: 'mascot' }, art.overseer.cloneNode(true)));
  if (look === 'pro') return h('span', { class: `face ${ownOf(agent)}${tiny ? ' tiny' : ''}` }, posed(agent, role, state, false));
  return h('span', { class: `face ${ownOf(agent)}${tiny ? ' tiny' : ''}${['away', 'locked', 'left_out'].includes(state) ? ' off' : ''}${state === 'resting' ? ' asleep' : state === 'gone' ? ' gone' : ''}` }, drawing(agent, role, state));
}
const stateOf = (state, login) => (state === 'away' && login ? 'locked' : state);
function crest(project) {
  let n = 7;
  for (const char of project.path) n = (n * 31 + char.codePointAt(0)) >>> 0;
  return h('span', { class: 'crest', vars: { '--hue': String(n % 360) } }, icon(`c-${(n >>> 9) % 8}`));
}

// --- Where the user is: #/<project>/<page>, or #/<project>/<agent>/<tab>/<log>
const [STORIES, EPICS, EPIC, TALK] = ['stories', 'epics', 'epic', 'talk']; // the page of the plan, and what else it shows
const [TEAM, LINKS, SETTINGS, ACTIVITY] = ['agents', 'connections', 'settings', 'activity'];
const PAGES = ['', STORIES, TEAM, LINKS, SETTINGS, ACTIVITY];
const ofAgent = () => (PAGES.includes(route.agent) ? '' : route.agent);
let route = {};
function readRoute() {
  const [project = '', agent = '', tab = '', log = ''] = location.hash.replace(/^#\/?/, '').split('/').map(decodeURIComponent);
  route = { project, agent, tab: (agent === STORIES ? [EPICS, EPIC, TALK] : TABS.map(([t]) => t)).includes(tab) ? tab : 'story', log };
}
const link = (project, agent = '', tab = '', log = '') => `#/${[project, agent, tab, log].map(encodeURIComponent).join('/').replace(/\/+$/, '')}`;

const data = { projects: [], found: null, version: '', update: null, overview: null, turn: null, about: null, epic: null, talk: null };
const drafts = new Map();
// A page that stays open while Overseer is updated takes the new one by itself. What was typed goes along, and it waits
// while a window is open, something plays, or somebody types. The panel writes its version in here, so that a page which
// the browser kept from before is known too. When that comes back, the next try is a minute later.
const VERSION = '@VERSION@';
const CARRIED = 'overseer-carried';
let renewedFrom = '';
let retry = 0;
try {
  const carried = JSON.parse(sessionStorage.getItem(CARRIED) || 'null');
  sessionStorage.removeItem(CARRIED);
  if (carried) { renewedFrom = carried.version; retry = Date.now() + 60000; for (const [key, value] of carried.drafts) drafts.set(key, value); }
} catch { /* The browser blocks storage. */ }
let updating = 0; // when somebody pressed Update here: the panel is away for a moment
function renew() {
  if (renewedFrom && renewedFrom !== VERSION) toast(`Overseer was updated to ${VERSION}`);
  renewedFrom = '';
  if (VERSION === data.version || !updating && (Date.now() < retry || sheet.open || zoom.open || document.activeElement?.matches('textarea, input, select'))) return;
  if (!updating && [...document.querySelectorAll('audio, video')].some((a) => !a.paused) || [...drafts.values()].some((value) => value?.size)) return;
  try { sessionStorage.setItem(CARRIED, JSON.stringify({ version: VERSION, drafts: [...drafts].filter(([, value]) => !(value instanceof Map)) })); } catch { if ([...drafts.values()].some((value) => value)) return; }
  location.reload();
}
const opened = new Set();
let ticks = 0;
let busy = false;
let late = false; // something was pressed after the panel was asked: what comes back may be from before that
// A device that slept or changed networks may never get the answer that it waits for. The page gives such a question up
// when somebody comes back to it, or after a while, and asks again: what it shows is never old without saying so.
const SLOW_MS = 20000;
let asking = new AbortController();
// A phone that wakes up has no network for a few seconds. What is there stays meanwhile, and only then the page says that nobody answers.
const PATIENT_MS = 8000;
let unheard = 0; // since when somebody looks at the page and the panel gives no answer

async function refresh(must) {
  if (busy) { late ||= must === true; return; }
  busy = true;
  late = false;
  const { signal } = asking = new AbortController();
  const since = Date.now();
  const ask = (path) => call(path, null, signal);
  const slow = setTimeout(() => asking.abort(Date.now() - since > SLOW_MS * 1.5 ? 'back' : 'slow'), SLOW_MS); // later than that, the device slept
  try {
    if (ticks % 3 === 0 || !data.projects.length || !route.project) { Object.assign(data, await ask('/api/projects')); renew(); drawUpdate(); }
    ticks += 1;
    if (!data.projects.some((p) => p.id === route.project)) route.project = '';
    const asked = { ...route, agent: ofAgent() };
    if (!asked.project) {
      data.overview = null;
      draw();
      if (!data.found) { data.found = (await call('/api/found')).found; Object.assign(data, await call('/api/projects')); draw(); }
      return;
    }
    const wants = [ask(query('/api/overview', { project: asked.project }))];
    if (route.agent === STORIES && asked.tab === EPIC) wants.push(ask(query('/api/epic', { project: asked.project, id: asked.log })));
    if (route.agent === STORIES && asked.tab === TALK) wants.push(ask(query('/api/talk', { project: asked.project })));
    const ofTurn = asked.agent && !['roles', 'skills', 'instructions'].includes(asked.tab);
    if (asked.agent) wants.push(ask(query('/api/turn', { project: asked.project, agent: asked.agent, log: ofTurn ? asked.log : '' })));
    if (asked.agent && (!ofTurn && (ticks % 4 === 0 || data.about?.provider !== asked.agent || data.about?.project !== asked.project))) {
      wants.push(ask(query('/api/about', { project: asked.project, agent: asked.agent })).then((about) => { data.about = { ...about, project: asked.project }; }));
    }
    if (reading?.project === asked.project) wants.push(askComments(ask));
    const [overview, turn] = await Promise.all(wants);
    if (JSON.stringify({ ...asked, agent: asked.agent || (ofAgent() ? '' : route.agent) }) !== JSON.stringify(route)) return;
    data.overview = withoutSettled(overview, since);
    if (!document.hidden) await comeBack(asked.project, ask);
    const ofPlan = (tab) => (route.agent === STORIES && asked.tab === tab ? { ...turn, project: asked.project } : null);
    data.epic = ofPlan(EPIC);
    data.talk = ofPlan(TALK);
    data.turn = asked.agent ? { ...turn, agent: asked.agent, project: asked.project } : null;
    draw();
  } catch (error) {
    if (signal.reason === 'back') late = true;
    else drawTrouble(error, signal.reason === 'slow' ? since : Date.now());
  } finally {
    clearTimeout(slow);
    busy = false;
    if (late) refresh(true);
  }
}
// What happened since this browser last showed the project
const AWAY = 20 * 60;
const away = new Map();
async function comeBack(project, ask) {
  const key = `overseer-seen-${project}`;
  const before = Number(remembered(key));
  remembered(key, String(Math.round(now())));
  // Until the user closes the card, it comes back with the page, and tells what was done since then too
  const unread = `overseer-away-${project}`;
  if (before && now() - before > AWAY && !Number(remembered(unread))) remembered(unread, String(before));
  const from = Number(remembered(unread));
  if (from && (!away.has(project) || now() - before > AWAY)) away.set(project, await ask(query('/api/since', { project, at: String(from) })).catch((error) => { if (error.message === 'gone') throw error; return null; }));
}
// Before the first answer: the eye of Overseer wakes up and looks around
function connecting() {
  const view = document.getElementById('view');
  if (!data.version && !view.firstChild) paint(view, 'connecting', () => h('section', { class: 'connecting', role: 'status' }, art.overseer.cloneNode(true), h('p', {}, 'Connecting to your computer')));
}
function drawTrouble(error, since) {
  if (Date.now() - updating < 60000 && error.message === 'gone') return;
  if (error.message === 'gone') {
    if (document.hidden) return;
    unheard ||= since;
    if (Date.now() - unheard < PATIENT_MS) {
      connecting();
      return;
    }
  }
  const lost = error.message === 'missing_token' || error.message === 'forbidden';
  const view = document.getElementById('view');
  if (!lost && error.message !== 'gone') { toast(error.message, true); return; }
  shown = '';
  paint(view, [error.message], () => h('section', { class: 'card' }, h('div', { class: 'stack' }, mascot('antigravity', { state: 'resting' }), h('h1', {}, lost ? 'This browser isn’t connected yet' : 'The panel doesn’t answer'),
    h('p', { class: 'soft' }, inline(lost ? 'Run `overseer panel` in a terminal and open the link it prints. After that, this address is enough.' : 'Your agents keep working, and this page goes on by itself once the panel answers. If it is closed, run `overseer panel` in a terminal. On another device, look at its connection too.')))));
  view.firstChild.querySelector('.mascot').style.width = '190px';
}

// --- A newer version
// In the corner, until somebody takes it or puts it off for half a day
const LATER = 'overseer-later';
let put = {};
try { put = JSON.parse(localStorage.getItem(LATER) || '{}') || {}; } catch { /* The browser blocks storage. */ }
async function takeUpdate() {
  updating = Date.now();
  drawUpdate();
  await call('/api/update', {}).catch((error) => { updating = 0; toast(error.message, true); });
  while (Date.now() - updating < 60000) {  // the new panel answers in a second or two
    await new Promise((done) => { setTimeout(done, 700); });
    try { Object.assign(data, await call('/api/projects')); renew(); drawUpdate(); } catch { /* It is on its way. */ }
  }
  drawUpdate();
}
async function showNews(u) {
  const told = await call('/api/news').catch((error) => { toast(error.message, true); return null; });
  if (!told) return;
  const text = told.text.replace(/^## .*\n+/, '');
  openSheet(`What is new in ${told.version}`, h('div', { class: 'news prose' }, text ? prose(text) : h('p', {}, 'This version says nothing about itself.'),
    h('div', { class: 'acts' }, u.kind === 'ready' || u.alone ? h('button', { class: 'btn main of-overseer', onclick: () => { sheet.close(); takeUpdate(); } }, icon('i-install'), 'Update') : '', told.page ? h('a', { class: 'btn', href: told.page, target: '_blank', rel: 'noreferrer' }, 'See it on GitHub', outside()) : '')));
}
function drawUpdate() {
  const box = document.getElementById('update');
  const u = data.update;
  if (u && !u.busy && (u.trouble || (u.kind !== 'ready' && u.kind !== 'release'))) updating = 0;
  const busy = Boolean(u?.busy) || Date.now() - updating < 60000;
  const name = u && `${u.kind} ${u.to} ${u.runs} ${u.trouble}`;
  box.hidden = !busy && (!u || (put.name === name && Date.now() < put.until));
  if (!box.hidden) {
    const later = () => { put = { name, until: Date.now() + 12 * 3600000 }; try { localStorage.setItem(LATER, JSON.stringify(put)); } catch { /* It comes back with the page. */ } drawUpdate(); };
    const runs = u?.runs.length ? listed(u.runs) : '';
    const one = u?.runs.length === 1;
    const goesOn = runs && (u.meanwhile ? `${runs} ${one ? 'comes' : 'come'} along, and no agent is interrupted.` : `${runs} ${one ? 'finishes its step and goes' : 'finish their step and go'} on with it.`);
    const news = h('button', { class: 'btn bare', onclick: () => showNews(u) }, 'What’s new');
    const take = (words) => h('button', { class: 'btn main of-overseer', onclick: takeUpdate }, words);
    const [title, text, ...acts] = busy ? ['Updating…', `The page comes back by itself. ${goesOn}`]
      : u.trouble ? ['The update did not work', u.trouble, u.kind === 'runs' && !runs ? '' : take('Try again')]
      : u.kind === 'ready' ? [`Overseer ${u.to} is ready`, goesOn || 'It takes a few seconds, and what you typed stays.', take('Update'), news]
      : u.kind === 'release' ? [`Overseer ${u.to} is out`, u.alone ? goesOn || 'It takes about a minute, and what you typed stays.' : ['Bring it here with ', h('code', {}, u.command)], u.alone ? take('Update') : '', news]
      : u.kind === 'renewing' ? ['Almost up to date', `${runs} ${one ? 'goes' : 'go'} on with ${u.to} ${u.meanwhile ? 'once the checks that run now are over. The agents work on meanwhile.' : 'after this step.'}`]
      : [`${runs} still ${one ? 'uses' : 'use'} the version from before`, u.meanwhile ? `Go on with ${u.to}? No agent is interrupted.` : `Finish this step, and go on with ${u.to}?`, take(one ? 'Update the run' : 'Update the runs')];
    paint(box, [name, busy], () => [icon(busy || u.kind === 'renewing' ? 'i-hourglass' : u.trouble ? 'i-warn' : 'i-install'), h('b', { role: 'status' }, title), h('p', {}, text), acts.some(Boolean) ? h('div', { class: 'acts' }, acts) : '',
      busy ? '' : h('button', { class: 'btn bare close', 'aria-label': u.kind === 'renewing' ? 'Close' : 'Later', title: u.kind === 'renewing' ? 'Close' : 'Later', onclick: later }, icon('i-close'))]);
    box.classList.toggle('bad', Boolean(!busy && u.trouble));
  }
  document.documentElement.style.setProperty('--corner', box.hidden ? '0px' : `${box.offsetHeight + 10}px`);
}

// --- The way around: the five pages of a project, and the projects. On a phone the pages are at the bottom, where the
// thumb is, and the name at the top opens the projects.
const NAV = [['', 'i-overview', 'Overview'], [STORIES, 'i-board', 'Plan'], [TEAM, 'i-agent', 'Agents'], [LINKS, 'i-plug', 'Connections'], [SETTINGS, 'i-sliders', 'Settings']];
const badge = (n, says) => (n ? h('span', { class: 'badge', title: says }, String(n)) : '');
const needWords = (n) => `${n} ${n === 1 ? 'needs' : 'need'} you`;
function drawRail() {
  const o = data.overview;
  const at = !o ? '-' : ofAgent() ? TEAM : route.agent === ACTIVITY ? '' : route.agent;
  // What a story asks counts with the plan, and the rest with the overview, so nothing counts twice
  const waits = o ? needsOf(o).length : 0; // all of it is on the overview, so the number is there and nowhere else
  const elsewhere = data.projects.reduce((n, p) => n + (p.id === route.project ? 0 : p.waiting || 0), 0);
  paint(document.getElementById('rail'), [data.projects, route.project, at, o?.name, waits, alerts.on], () => [
    h('div', { class: 'masthead' }, h('a', { class: 'brand', href: '#/', title: 'All projects', 'data-k': 'all' }, art.overseer.cloneNode(true), 'Overseer'),
      o ? h('button', { class: 'brand here', 'aria-haspopup': 'dialog', 'aria-label': `${o.name}. Change the project`, 'data-k': 'projects', onclick: showProjects }, art.overseer.cloneNode(true), h('span', {}, o.name), badge(elsewhere, `${needWords(elsewhere)} in other projects`)) : '',
      h('button', { title: alerts.on ? 'Alerts are on' : 'Alerts are off', 'aria-label': 'Alerts', 'data-k': 'alerts', class: `btn bare bell${alerts.on ? ' lit' : ''}`, onclick: openAlerts }, icon('i-bell'))),
    o ? h('div', { class: 'nav' }, NAV.map(([page, sign, name]) => h('a', { class: 'go', href: link(o.id, page), 'aria-current': at === page && 'page', 'data-k': `to-${page || 'home'}` }, icon(sign), h('b', {}, name), page ? '' : badge(waits, needWords(waits))))) : '',
    h('div', { class: 'rail-projects' }, h('h2', {}, h('a', { href: '#/' }, 'Projects')), projectRows()),
  ]);
}
const projectRows = (told) => [data.projects.map((p) => h('a', { class: 'go', href: link(p.id), 'aria-current': p.id === route.project && 'page', 'data-k': p.id, title: `${p.path}\n${lately(p)}`, onclick: () => sheet.close() }, crest(p), told ? h('span', {}, h('b', {}, p.name), h('span', { class: 'soft small' }, lately(p))) : h('b', {}, p.name),
  p.waiting && p.id !== route.project ? badge(p.waiting, needWords(p.waiting)) : p.running ? h('span', { class: 'dot on', title: 'Running' }) : '')),
h('button', { class: 'go', 'data-k': 'add-project', onclick: addProject }, icon('i-plus'), h('b', {}, 'Add a project'))];
const showProjects = () => openSheet('Projects', h('div', { class: 'project-list' }, projectRows(true), h('a', { class: 'go', href: '#/', onclick: () => sheet.close() }, icon('i-folder'), h('b', {}, 'All projects'))), 'low');
const lately = (p) => (p.running ? (p.phase === 'verify' ? 'Running the checks' : p.phase === 'ci' ? 'Waiting for CI' : p.busy > 1 ? `${p.busy} agents at work` : p.provider ? `${nameOf(p.provider)}: ${(DOING[p.role] || 'working').toLowerCase()}` : p.phase === 'waiting' ? (['approve', 'stories', 'merge'].includes(p.cause) ? 'Waiting for you' : 'Waiting to retry') : 'Running') : 'Not running');
async function useProject(path) {
  const made = await act(() => call('/api/projects/add', { path }));
  if (made) { data.found = null; ticks = 0; location.hash = link(made.id); }
  return made;
}
// In a window of its own there are no tabs to open projects in
const asApp = matchMedia('(display-mode: standalone)').matches;
let install = null;
let ready = false;
addEventListener('beforeinstallprompt', (event) => { event.preventDefault(); install = event; if (ready) draw(); });
addEventListener('appinstalled', () => { install = null; toast('Installed. Look for the eye among your apps.'); draw(); });
const installer = () => (install ? h('section', { class: 'card offer' }, art.overseer.cloneNode(true), h('p', {}, h('b', {}, 'Install Overseer as an app'), h('span', { class: 'soft small' }, 'Its own icon and window, no browser bars.')), h('button', { class: 'btn main of-overseer', 'data-k': 'install', onclick: () => install.prompt() }, icon('i-install'), 'Install')) : '');
// Which project to look after: those where Overseer ran, and the other repositories that it finds
function chooser() {
  const projects = [...data.projects].sort((a, b) => b.running - a.running);
  const drop = async (p) => { if (await act(() => call('/api/projects/forget', { project: p.id }), `${p.name} is off the list. Its files weren’t touched.`)) { data.found = null; ticks = 0; refresh(); } };
  return [h('header', { class: 'top' }, h('div', {}, h('h1', {}, 'Which project?'), h('p', { class: 'soft' }, projects.length ? `${asApp ? 'They' : 'Each opens in its own tab, and they'} can all run at the same time.` : 'Pick a repository to start with.')), h('div', { class: 'acts' }, h('button', { class: 'btn bare', title: 'Look', 'aria-label': 'Look', 'data-k': 'look', onclick: showLooks }, icon('i-look')), h('button', { class: 'btn', onclick: addProject, 'data-k': 'other' }, icon('i-plus'), 'Add a folder'))),
    installer(), h('div', { class: 'projects' }, projects.map((p) => h('div', { class: `project${p.running ? ` on ${p.provider ? ownOf(p.provider) : 'of-overseer'}` : ''}` }, h('a', { href: link(p.id), target: !asApp && `overseer-${p.id}`, 'data-k': `pick-${p.id}` }, p.running && p.provider ? face(p.provider, { role: p.role, state: 'working' }) : crest(p),
      h('span', {}, h('b', {}, p.name), h('span', { class: 'small' }, lately(p)), h('span', { class: 'small', title: p.path }, p.shown)), p.waiting ? h('span', { class: 'badge', title: plural(p.waiting, 'decision waits', 'decisions wait') }, String(p.waiting)) : ''),
      p.running ? '' : h('button', { class: 'btn bare', title: 'Remove from this list', 'aria-label': `Remove ${p.name} from this list`, onclick: () => drop(p) }, icon('i-remove'))))),
    h('section', { class: 'card found' }, h('header', {}, h('h2', {}, 'Other repositories')), !data.found ? h('p', { class: 'empty' }, 'Looking…') : data.found.length ? h('div', {}, data.found.map((r) => h('button', { 'data-k': r.path, title: r.path, onclick: () => useProject(r.path) }, h('b', {}, r.name), h('span', { class: 'small soft' }, r.used ? 'Overseer ran here before' : r.shown)))) : h('p', { class: 'empty' }, 'No other repositories found.'))];
}
function addProject() {
  const input = h('input', { type: 'text', placeholder: '/Users/you/Projects/game', 'aria-label': 'Folder of the project' });
  const add = async (event) => { event.preventDefault(); if (await useProject(input.value)) sheet.close(); };
  openSheet('Add a project', h('form', { class: 'stack', onsubmit: add }, h('p', { class: 'soft' }, 'Paste the full path of a git repository. Projects where Overseer is running show up on their own.'), input, h('div', { class: 'acts' }, h('button', { class: 'btn main' }, 'Add project'))));
  input.focus();
}

// --- The page
let shown = '';
const parts = {};
function part(name, tag = 'section', cls = '') { parts[name] = h(tag, { class: cls }); return parts[name]; }
const LAYOUTS = {
  '': () => [h('div', { class: 'home' }, h('div', { class: 'flow' }, part('asks', 'section', 'needs'), part('away', 'div', 'came-back'), part('now', 'section', 'under-way'), part('made', 'section', 'made')), h('div', { class: 'flow' }, part('crew', 'section', 'crew'), part('links', 'section', 'links')))],
  [TEAM]: () => [part('list', 'div', 'cards crew-cards'), part('foot', 'div', 'foot-note')],
  [LINKS]: () => [part('list', 'div', 'services')],
  [SETTINGS]: () => [part('list', 'div', 'settings')],
  [ACTIVITY]: () => [part('told', 'section', 'told-by'), part('fresh', 'section', 'fresh'), part('list', 'section', 'timeline')],
  [STORIES]: () => (route.tab === TALK ? [part('body', 'div', 'card talk of-overseer'), part('say', 'section', 'compose of-overseer')] : route.tab === EPIC ? [h('div', { class: 'two' }, h('div', { class: 'stack' }, part('far', 'section', 'card'), part('what', 'section', 'card about-epic'), part('list', 'div', 'columns')), h('div', { class: 'stack' }, part('facts', 'section', 'card'), part('decided', 'section', 'card'), part('history', 'section', 'card')))]
    : route.tab === EPICS ? [part('list', 'div', 'columns')] : [part('plan', 'section', 'card stories'), part('lanes', 'nav', 'lane-tabs'), part('list', 'div', 'board')]),
};
const ofOneAgent = () => [part('problem', 'div'), part('who', 'section', `who ${ownOf(route.agent)}`), part('tabs', 'nav', `tabs ${ownOf(route.agent)}`), part('body', 'div', ownOf(route.agent)), part('say', 'section', `compose ${ownOf(route.agent)}`)];
function draw() {
  if (!data.version) return; // the panel did not answer yet
  drawRail();
  const view = document.getElementById('view');
  const o = data.overview;
  if (!o) {
    shown = '';
    document.title = 'Overseer';
    signTab(null);
    paint(view, ['choose', data.projects, data.found, Boolean(install)], chooser);
    return;
  }
  const wanted = `${o.id}/${route.agent}${route.agent === STORIES ? `/${route.tab}/${route.log}` : ''}`;
  if (shown !== wanted) {
    shown = wanted;
    talkAt = '';
    painted.delete(view);
    view.replaceChildren(...(LAYOUTS[route.agent] ? [part('top', 'header', 'top'), part('problem', 'div'), ...LAYOUTS[route.agent]()] : ofOneAgent()));
    scrollTo(0, 0);
    if (route.agent === LINKS) askServices(o);
  }
  const problems = [o.problem, o.unread].filter(Boolean);
  if (o.running && !o.live.talks) problems.push('This run uses an older Overseer: you can watch it, but not control it from here. Restart it to use the buttons.');
  const sign = o.running && o.stuck;
  paint(parts.problem, [problems, sign?.kind, sign?.text, sign?.provider, route.agent, o.live.talks], () => [problems.map((p) => h('p', { class: 'note' }, p)), sign ? stuck(o, sign) : '']);
  const drawPlan = { [EPICS]: drawEpics, [EPIC]: drawEpic, [TALK]: drawOverseer }[route.tab] || drawStories;
  ({ '': drawOverview, [STORIES]: drawPlan, [TEAM]: drawTeam, [LINKS]: drawLinks, [SETTINGS]: drawSettings, [ACTIVITY]: drawActivity }[route.agent] || drawAgent)(o);
  drawRunSettings(o);
  const workers = o.agents.filter((a) => a.state === 'working'), worker = workers[0];
  const waiting = needsOf(o).length;
  drawComments(o);
  signTab(o, o.running);
  navigator.setAppBadge?.(waiting).catch(() => {});
  document.title = `${waiting ? `(${waiting}) ` : ''}${workers.length > 1 ? `${workers.length} agents at work` : worker ? `${nameOf(worker.name)}: ${(DOING[worker.role] || 'working').toLowerCase()}` : o.live.phase === 'verify' ? 'Running the checks' : o.live.phase === 'ci' ? 'Waiting for CI' : restOf(o) ? `Waiting until ${clock(o.live.until)}` : o.running ? 'Between turns' : 'Not running'} · ${o.name}`;
}
// It may be fine, so this says what is known and leaves the choice to the user
function stuck(o, sign) {
  const who = sign.provider;
  const next = { quiet: 'It may be thinking hard, or it may have hung.', command: 'Some builds do take this long. A command that waits for input never ends.', after: 'What comes after a turn takes some minutes at most, so it may have hung.', rejected: 'A hint from you may save more rounds.' }[sign.kind];
  return h('div', { class: 'note stuck', role: 'status' }, icon('i-hourglass'), h('p', {}, h('b', {}, sign.text), ` ${next}`), h('div', { class: 'acts' },
    who && route.agent !== who ? h('a', { class: 'btn', href: link(o.id, who), 'data-k': 'stuck-see' }, sign.kind === 'rejected' ? `Write to ${nameOf(who)}` : 'See what it is doing') : '',
    h('button', { class: 'btn stop', disabled: !o.live.talks, 'data-k': 'stuck-stop', onclick: () => stopNow(o) }, icon('i-stop'), 'Stop now')));
}
const stopNow = (o) => { if (confirm('Stop now? Changes made so far stay in the working tree.')) act(() => call('/api/control', { project: o.id, action: 'stop' }), 'Stopping'); };
function welcomeBack(o, was) {
  const done = [[was.built, 'turn of work', 'turns of work'], [was.commits.length, 'commit'], [was.approved, 'approval'], [was.rejected, 'time sent back', 'times sent back']].filter(([n]) => n);
  // In the words of the agents, and whole. What led to no commit is there too, one step away.
  const made = was.work.filter((w) => w.commits.length);
  const others = made.length ? was.work.filter((w) => !w.commits.length) : [];
  const list = made.length ? made : was.work;
  const piece = (w) => h('li', {}, h('span', { class: 't num soft small' }, clock(w.at)), h('div', {}, h('p', {}, w.said || w.commits.join(', ')),
    w.said ? h('p', { class: 'soft small' }, w.commits.length ? `${nameOf(w.agent)} · ${w.commits.join(' · ')}` : w.rejected ? `${nameOf(w.agent)} sent the work back` : `${nameOf(w.agent)}, with nothing to commit`) : ''));
  const all = `${o.id}/back`;
  const rest = `${o.id}/back-others`;
  return h('section', { class: 'card back' }, h('header', {}, h('h2', {}, 'While you were away'), h('button', { class: 'btn bare', 'aria-label': 'Close', 'data-k': 'back-close', onclick: () => { remembered(`overseer-away-${o.id}`, ''); away.delete(o.id); draw(); } }, icon('i-close'))),
    h('p', { class: 'soft small' }, `Since ${clock(was.at)}${was.seconds >= 60 ? `, ${span(was.seconds)} of work by ${listed(Object.keys(was.agents).map(nameOf))}` : ''}.`),
    h('div', { class: 'facts' }, done.map(([n, one, many]) => h('span', {}, plural(n, one, many)))),
    was.ended ? h('p', {}, `${plainly(was.ended)[0]}.`) : '',
    list.length ? h('ol', { class: 'did' }, some(list, all, 8).map(piece)) : '', more(list, all, 8),
    others.length ? h('details', { class: 'others', open: opened.has(rest), ontoggle: (e) => { if (e.target.open) opened.add(rest); else opened.delete(rest); } }, h('summary', { class: 'small', 'data-k': 'back-others' }, `${plural(others.length, 'other turn', 'other turns')} on the way there`), h('ol', { class: 'did' }, others.map(piece))) : '');
}
// Why this agent has the turn, from what the router said
const WHY = [
  [/^pinned by user/, () => 'you pinned it'], [/^the prompt is for/, () => 'your message was for it'], [/^author of the work/, () => 'it wrote this, so it finishes it'],
  [/^cross-review/, () => 'it didn’t write this, so it reads it with fresh eyes'], [/^no other provider is left/, () => 'no one else can review right now'],
  [/^vision-capable/, () => 'it can look at pictures, and has the most quota left for it'], [/^5h\+weekly balanced.*build=/, () => 'it has quota left for the most builds'], [/^5h\+weekly balanced/, () => 'it has the most quota left'], [/^5h\+weekly shared/, () => 'each gets a part of the work, and it is its turn'], [/^no quota telemetry/, () => 'it is the one that is free, though its quota is not known'],
];
function whyOf(o, agent, reason, job) {
  const able = o.agents.filter((a) => a.state !== 'gone' && o.team.jobs[a.name]?.[job]);
  if (able.length === 1 && able[0].name === agent && !/^(pinned|the prompt)/.test(reason)) return `it is the only one that ${job === 'review' ? 'reviews' : 'builds'} here`;
  return WHY.find(([form]) => form.test(reason))?.[1]() || '';
}

// Where the project is besides here, and pages of its own, such as a gallery that the agents build. Each opens in a tab of its own.
const signOf = (url) => (/(^|\.)figma\.com$/.test(URL.canParse(url) ? new URL(url).hostname : '') ? 'i-figma' : 'i-web');
function renamePage(page, save, back) {
  const input = h('input', { type: 'text', maxlength: '40', value: page.name, 'data-k': 'page-name' });
  openSheet(`Rename ${page.name}`, h('form', { class: 'stack say plain', onsubmit: (event) => { event.preventDefault(); save(input.value); } }, h('label', { class: 'small soft' }, page.path ? 'Only here: its file stays as it is. Leave it empty to use the title of the page.' : 'Leave it empty to use the name of the service.', input), h('div', { class: 'acts' }, h('button', { class: 'btn main' }, 'Save'), h('button', { class: 'btn', type: 'button', onclick: back }, 'Back'))));
  input.select();
}
async function choosePages(id) {
  const change = async (action, path, done, name = '') => { if (await act(() => call('/api/pages', { project: id, action, path, name }), done)) await show(); };
  const show = async () => {
    const got = await act(() => call(query('/api/pages', { project: id })));
    if (!got || data.overview?.id !== id) return;
    const input = h('input', { type: 'text', inputmode: 'url', autocapitalize: 'none', spellcheck: 'false', placeholder: 'docs/index.html or https://www.figma.com/…', 'data-k': 'page-path' }), name = h('input', { type: 'text', maxlength: '40', 'data-k': 'page-name' });
    const row = (p, ...buttons) => h('li', {}, h('div', {}, h('b', {}, p.name), h('p', { class: 'soft small' }, p.path || p.url, !p.path ? '' : p.at ? ` · from ${clock(p.at)}` : ' · not there now')), buttons);
    const rename = (p) => h('button', { class: 'btn bare', title: `Rename ${p.name}`, 'aria-label': `Rename ${p.name}`, onclick: () => renamePage(p, (called) => change('add', p.path || p.url, 'Renamed', called), show) }, icon('i-edit'));
    const mine = data.overview.pages, away = data.overview.links;
    openSheet('Pages and links', h('div', { class: 'stack' }, h('p', { class: 'soft' }, 'A gallery, a report, the docs: any .html file of this project, always as it is at that moment. Or a link to somewhere else, such as its file in Figma. They open from here on every device of yours.'),
      mine.length + away.length ? h('ul', { class: 'page-list' }, away.map((l) => row(l, rename(l), h('button', { class: 'btn', 'aria-label': `Remove ${l.name}`, onclick: () => change('remove', l.url, `${l.name} is off the list`) }, 'Remove'))), mine.map((p) => row(p, rename(p), h('button', { class: 'btn', 'aria-label': `Remove ${p.name}`, onclick: () => change('remove', p.path, `${p.name} is off the list. Its file wasn’t touched.`) }, 'Remove')))) : '',
      got.found.length ? [h('h3', {}, 'Found in this project'), h('ul', { class: 'page-list' }, got.found.map((p) => row(p, h('button', { class: 'btn', 'aria-label': `Add ${p.name}`, onclick: () => change('add', p.path, `${p.name} added`) }, icon('i-plus'), 'Add'))))] : '',
      h('form', { class: 'stack say plain', onsubmit: (event) => { event.preventDefault(); change('add', input.value, 'Added', name.value); } }, h('label', { class: 'small soft' }, 'The path of a page, or a web address', input), h('label', { class: 'small soft' }, 'What to call it (optional)', name), h('div', { class: 'acts' }, h('button', { class: `btn${got.found.length ? '' : ' main'}` }, 'Add')))));
  };
  await show();
}

// --- The overview: what needs the user, what is under way, who works, and what came of it. Settings have a page of their own.
const openStory = (id) => { const s = data.overview && storyNow(data.overview, id); if (s) readStory(data.overview, s); };
// What only the user can settle, one row for each. What a story asks is told with the story, so it is there once.
function needsOf(o) {
  const t = o.stories;
  const ofStory = (s) => {
    const d = s.status === 'waiting' && askedIn(o, s);
    const asks = s.status === 'waiting' && /\?$/.test(s.why || '');
    const [title, about] = d ? [d.title, `${s.title}${d.more ? `, and ${plural(d.more, 'more question')}` : ''}`] : asks ? [s.why, s.title] : [s.title, s.why ? sentence(s.why) : readyOf(s)];
    const does = d || asks ? { verb: 'Answer', press: () => openStory(s.id) } : failed(o, s) ? { verb: 'Try again', press: () => reply(o, s.id, '') } : s.status === 'ready' && webOf(s) ? { verb: openPull(s), href: webOf(s), away: true } : { verb: 'See it', press: () => openStory(s.id) };
    return { key: `story-${s.id}`, title, about, story: s.id, ...does };
  };
  return [
    ...o.agents.filter((a) => a.login).map((a) => ({ key: `login-${a.name}`, title: `${nameOf(a.name)} needs a login`, about: 'It gets no work until then.', verb: 'See how', href: link(o.id, a.name) })),
    ...(t.proposed.length && !t.changes ? [{ key: 'approve', title: `${plural(t.proposed.length, 'story', 'stories')} to approve`, about: 'Nothing of the plan is built before.', verb: 'See them', href: link(o.id, STORIES) }] : []),
    ...t.stories.filter((s) => s.status === 'waiting' || s.status === 'ready').map(ofStory),
    ...[o.talk.waits].filter(Boolean).map((w) => ({ key: 'talk', title: w.title, about: `Overseer proposes ${heap(w)}${w.asks ? `, and has ${w.asks > 1 ? `${w.asks} questions` : 'a question'} for you` : ''}`, verb: 'Read', href: link(o.id, STORIES, TALK) })),
    ...loose(o).map((d) => ({ key: `ask-${d.id}`, title: d.title, about: d.media ? 'With pictures or sounds' : '', verb: 'Answer', press: () => openSheet(d.title, h('div', { class: 'whole' }, question(o, d, true))) })),
  ];
}
const inShort = (title, about) => h('div', { class: 'txt' }, h('b', {}, title), about ? h('p', { class: 'soft small' }, about) : '');
const needRow = (n, first) => {
  const name = n.story ? h('button', { class: 'name', title: 'Read it', 'data-k': `open-${n.key}`, onclick: () => openStory(n.story) }, inline(n.title)) : h('b', {}, inline(n.title));
  const row = h('li', {}, h('div', { class: 'txt' }, name, n.about ? h('p', { class: 'soft small' }, inline(n.about)) : ''), h(n.href ? 'a' : 'button', { class: `btn${first ? ' main' : ''}`, href: n.href, ...(n.away && { target: '_blank', rel: 'noreferrer' }), 'data-k': n.key, 'aria-label': `${n.verb}: ${n.title}`, onclick: n.press }, n.verb));
  return n.story ? opens(row, () => openStory(n.story)) : row;
};
function drawNeeds(o) {
  const all = needsOf(o), heard = o.decisions.filter((d) => d.answer), key = `${o.id}/heard`;
  parts.asks.hidden = !all.length && !heard.length;
  parts.asks.classList.toggle('some', all.length > 0);
  paint(parts.asks, [o.id, all, heard, alerts.offer, o.running, opened.has(`${o.id}/needs`), opened.has(key)], () => [
    all.length ? [h('h2', {}, 'Needs you ', h('span', { class: 'count num' }, String(all.length))), upTo(`${o.id}/needs`, all, 5, (rows) => h('ul', {}, rows.map((n) => needRow(n, o.running && n === all[0])))), alerts.offer ? alertsOffer() : ''] : '',
    heard.length ? fold(key, `${plural(heard.length, 'answer')} not read by the agents yet`, () => h('ul', { class: 'heard' }, heard.map((d) => h('li', {}, inShort(d.title, d.answer), h('button', { class: 'btn bare', 'data-k': `undo-${d.id}`, 'aria-label': `Take the answer back: ${d.title}`, onclick: () => act(() => call('/api/take-back', { project: o.id, id: d.id }), 'Answer taken back') }, 'Undo'))))) : '']);
}
// One line of what the run is at, and the two things to do with it
function drawTop(o) {
  const { live } = o, off = !live.talks;
  const send = (action, done) => act(() => call('/api/control', { project: o.id, action }), done);
  const rest = restOf(o), forUser = ['approve', 'stories', 'merge', 'login'].includes(rest?.cause), back = rest && goesOnAt(o, rest);
  if (o.setup) { paint(parts.top, [o.id, o.name, 'setup'], () => h('div', { class: 'what' }, h('h1', {}, `Set up ${o.name}`), h('p', { class: 'soft' }, 'Three questions, and the first story begins.'))); return; }
  paint(parts.top, [o.id, o.name, o.running, rest?.cause, back, live.began, live.pausing, live.talks, live.step, live.max_steps], () => {
    const says = !o.running ? ['Not running'] : live.pausing === 'stop' ? ['Stopping'] : live.pausing ? ['Pausing after this step'] : rest ? [forUser ? 'Waiting for you' : `Waiting until ${clock(back)}`] : live.began ? ['Running for ', timer(live.began), live.max_steps ? `, step ${live.step} of ${live.max_steps}` : ''] : ['Running'];
    const button = (key, sign, name, press, main) => h('button', { class: `btn${main ? ' main' : ''}`, disabled: off, 'data-k': key, onclick: press }, icon(sign), name);
    return [h('div', { class: 'what' }, h('h1', {}, o.name), h('p', { class: 'live' }, h('i', { class: `dot${!o.running ? '' : rest || live.pausing ? ' waits' : ' on'}` }), h('span', {}, says))),
      !o.running ? '' : h('div', { class: 'acts' }, rest && ['approve', 'stories'].includes(rest.cause) ? '' : rest ? button('now', 'i-again', 'Try now', () => send('resume', 'Trying again')) : live.pausing === 'pause' ? button('pause', 'i-play', 'Cancel pause', () => send('resume', 'Pause cancelled')) : h('button', { class: 'btn', disabled: off || Boolean(live.pausing), title: 'After this step', 'data-k': 'pause', onclick: () => send('pause', 'Pausing after this step') }, icon('i-pause'), 'Pause'),
        h('button', { class: 'btn to-run', 'aria-haspopup': 'dialog', 'data-k': 'run-settings', onclick: showRunSettings }, icon('i-sliders'), h('span', {}, 'Run settings')))];
  });
}
// How far something is, as its steps in a row, and the name of the one that is at work
function alongOf(o, byPull, at) {
  const stages = stagesOf(o, byPull).filter(([, , on]) => on), marks = marksOf(stages, at);
  const names = (...wanted) => stages.filter((_, i) => wanted.includes(marks[i])).map(([, label]) => label);
  const bad = names('bad'), busy = names('at'), label = bad.length ? `${bad[0]} failed` : listed(busy.length ? busy.map((name, i) => (i ? name.toLowerCase() : name)) : names('next').slice(0, 1));
  return h('div', { class: `along${bad.length ? ' failed' : ''}`, role: 'img', 'aria-label': `${label || 'Not begun'}, step ${Math.max(1, marks.findLastIndex(Boolean) + 1)} of ${stages.length}` }, h('span', { class: 'small' }, label), h('span', { class: 'segs' }, marks.map((mark) => h('i', { class: mark }))));
}
const signFor = (name, cls = '') => h('span', { class: `sign ${cls}` }, icon(name));
// Who is at it and since when. The stage tells the rest, so words are only there when nobody is.
function wayOf(o, s, byPull) {
  const { step, says, back, waits, check, since } = goingOf(o, s);
  const turn = turnsOf(o).find((w) => w.story === s.id), copy = copies(o).find((c) => c.story === s.id && c.state === 'running');
  const checks = copy || (!waits && step === 'verify' && o.live.phase === 'verify' && o.live.story === s.id && { on: '', since: o.live.since });
  const [sign, about] = turn ? [face(turn.provider, { role: turn.role, state: 'working' }), [`${nameOf(turn.provider)}, `, timer(turn.since)]]
    : back ? [signFor('i-again', 'warns'), says] : check === 'failed' ? [signFor('i-warn', 'warns'), says] : checks ? [signFor('i-test'), [`On ${checks.on || o.stories.here}, `, timer(checks.since || since)]]
      : [signFor({ verify: 'i-test', ci: 'i-ci', merge: 'i-merge' }[step] || 'i-clock', waits ? 'waits' : ''), says];
  return opens(h('li', { class: 'way' }, sign, h('div', { class: 'txt' }, nameOfStory(o, s), h('p', { class: 'soft small' }, about)), alongOf(o, byPull, { at: step, waits, check })), () => readStory(o, s));
}
// A turn that is for no story: the planning, or a step of a run that has none
function turnRow(o, w) {
  const own = o.live.goal && o.live.goal !== o.default_goal && o.live.goal.length < 140 && w.role !== 'plan' ? o.live.goal : '';
  const does = inWords(w, true);
  return h('li', { class: 'way' }, face(w.provider, { role: w.role, state: 'working' }), h('div', { class: 'txt' }, h('a', { class: 'name', href: link(o.id, w.provider), 'data-k': `turn-${w.provider}` }, own || does[0].toUpperCase() + does.slice(1)), h('p', { class: 'soft small' }, `${nameOf(w.provider)}, `, timer(w.since))), w.role === 'plan' ? '' : alongOf(o, false, { at: stepOf(o, w) }));
}
// What the run waits for, or each of the agents that have a story of their own when all of them rest
const restOf = (o) => (!o.running ? null : o.live.phase === 'waiting' ? o.live : o.live.phase === 'agents' && o.works.length && o.works.every((w) => w.phase === 'waiting') ? o.works[0] : null);
// When it goes on. For quota that is when somebody is back who builds: `until` is only when it looks again
function goesOnAt(o, rest) {
  const known = rest.cause === 'quota' ? o.agents.filter((a) => a.state === 'resting' && o.team.jobs[a.name]?.build).map((a) => a.quota.back_at || a.no_builds_until).filter((at) => at > Date.now() / 1000) : [];
  return known.length ? Math.min(...known) : rest.until;
}
// Not everyone, when one that has some left was chosen not to build
function outOfQuota(o) {
  const builds = (a) => o.team.jobs[a.name]?.build, here = o.agents.filter((a) => a.state !== 'gone'), out = here.filter(builds).map((a) => nameOf(a.name));
  return out.length && here.some((a) => !builds(a) && a.state !== 'resting') ? `${listed(out)} ${out.length === 1 ? 'is' : 'are'} out of quota, and nobody else builds` : 'Everyone is out of quota';
}
// Why nobody works, and what ends that
function pauseOf(o) {
  const live = restOf(o);
  if (!live) return null;
  const broke = live.cause === 'quota' || live.detail === 'nobody has quota to work now';
  const locked = (live.cause === 'login' || / a new login, and nobody else can work now$/.test(live.detail || '')) && o.agents.filter((a) => a.login).map((a) => nameOf(a.name));
  if (locked) return [locked.length ? `${listed(locked)} ${locked.length === 1 ? 'needs' : 'need'} a new login.` : 'Trying again.', `Nobody else can work now. Without you, it tries again at ${clock(live.until)}.`];
  if (HELD[live.cause]) return HELD[live.cause](live);
  if (o.agents.every((a) => a.state === 'gone')) return [GONE[look].all, ''];
  if (broke) return [`${outOfQuota(o)}.`, `It ${goesOnAt(o, live) === live.until ? 'looks again' : 'goes on by itself'} at ${clock(goesOnAt(o, live))}.`];
  return needsOf(o).length ? ['It waits for your answers.', `It goes on as soon as you answer. Otherwise it tries again at ${clock(live.until)}.`] : ['Two rounds without a commit, so Overseer takes a break.', `It tries again at ${clock(live.until)}, or sooner if you send a message.`];
}
// Why agents have no work although stories are left. The run tells it, because it knows whether one can begin on top of another
function heldUp(o, shown) {
  const { count, by } = o.live.held || {};
  if (!count) return '';
  const here = shown.filter((s) => by.includes(s.id)), others = by.filter((id) => !here.some((s) => s.id === id)).map((id) => o.stories.stories.find((s) => s.id === id));
  const these = here.length === shown.length && here.length ? [here.length === 1 ? 'this one' : here.length === 2 ? 'these two' : `these ${here.length}`] : here.map((s) => `“${s.title}”`);
  const goes = others.filter((s) => s?.status === 'doing' || s?.status === 'todo');
  const you = others.length > goes.length ? ['you'] : [];
  return `${plural(count, `${shown.length ? 'more ' : ''}story waits`, `${shown.length ? 'more ' : ''}stories wait`)} for ${listed([...these, ...goes.map((s) => `“${s.title}”`), ...you])}, so nothing else can begin.`;
}
function underWayRows(o) {
  const { live } = o, byPull = o.stories.deliver === 'pr' && Boolean(live.stories);
  const stories = underWay(o), loners = turnsOf(o).filter((w) => !stories.some((s) => s.id === w.story));
  const rows = [...stories.map((s) => wayOf(o, s, byPull)), ...loners.map((w) => turnRow(o, w))];
  if (!stories.length && live.phase === 'verify') rows.push(h('li', { class: 'way' }, signFor('i-test'), h('div', { class: 'txt' }, h('b', { class: 'name' }, 'The checks of the project'), h('p', { class: 'soft small' }, `On ${o.stories.here}, `, timer(live.since))), alongOf(o, byPull, { at: 'verify' })));
  const pause = live.cause === 'review' && stories.some((s) => s.id === live.story) ? null : pauseOf(o), next = live.always && o.stories.stories.find((s) => s.next && !stories.includes(s));
  const idle = !pause && !turnsOf(o).length, held = pause ? '' : heldUp(o, stories);
  const after = idle && (live.phase === 'verify' || live.phase === 'ci') ? (live.place === 'first' ? 'The agents go on once these checks pass. It is their first time in a copy.' : inCopy(o) || live.phase === 'ci' ? held || 'No other story can be built until then.' : 'The agents go on once the checks have passed.') : held || (next ? ['Next: ', inline(next.title)] : idle && !rows.length ? 'Choosing who goes next.' : '');
  return [h('h2', {}, 'Under way'), rows.length ? h('ul', {}, rows) : '', pause ? h('div', { class: 'pause' }, inShort(pause[0], pause[1])) : '', after ? h('p', { class: `soft small${rows.length ? ' follows' : ''}` }, after) : ''];
}
const isToday = (at) => new Date(at * 1000).toDateString() === new Date().toDateString();
// What came of it, the last things only. All of it is on a page of its own
function drawMade(o) {
  const { finished } = o.stories, byStory = finished.last.length && (o.running ? o.live.stories : o.stories.way === STORIES);
  const list = byStory ? finished.last : o.commits.slice(0, 3);
  const n = byStory ? finished.at.filter(isToday).length : o.commits.filter((c) => isToday(c.at)).length;
  parts.made.hidden = !list.length && !o.turns.length;
  paint(parts.made, [o.id, list, n, byStory, new Date().toDateString()], () => {
    const did = byStory ? merges(o) : 'committed';
    const row = (sign, name, at) => h('li', {}, icon(sign), name, h('span', { class: 't num soft small' }, clock(at)));
    return [h('header', {}, h('h2', {}, !list.length ? 'Activity' : n ? [`${did[0].toUpperCase()}${did.slice(1)} today `, h('span', { class: 'count num' }, String(n))] : `Last ${did}`), h('a', { class: 'onward', href: link(o.id, ACTIVITY), 'data-k': 'activity' }, 'See all activity')),
      list.length ? h('ul', { class: 'lines' }, list.slice(0, n ? Math.min(3, n) : 3).map((x) => (byStory ? row(x.merged ? 'i-merge' : 'i-ok', h(storyNow(o, x.id) ? 'button' : 'a', { class: 'name', href: storyNow(o, x.id) ? null : link(o.id, STORIES, EPIC, String(x.epic || 0)), 'data-k': `made-${x.id}`, onclick: () => openStory(x.id) }, inline(x.title)), x.ended)
        : row('i-commit', h('button', { class: 'name', 'data-k': x.sha, onclick: () => showCommit(o, x) }, x.subject), x.at)))) : ''];
  });
}
// How much of each limit is used. Those of 5 hours and of the week are always there, that of the month once it is reached.
const WINDOWS = [['five_hour', '5 hours'], ['weekly', 'Week'], ['monthly', 'Month']];
const SHORT = { '5h': '5 hours', '1d': 'Day' };  // the shortest window of most, and that of Devin
const nameOfWindow = (key, name, window) => (key === 'five_hour' && window ? SHORT[window.label] || window.label : name);
function windowsOf(quota, limits) {
  return WINDOWS.some(([key]) => quota[key]) ? WINDOWS.filter(([key]) => key !== 'monthly' || quota[key]?.used >= limits[key]).map(([key, name]) => [key, nameOfWindow(key, name, quota[key]), quota[key]]) : [];
}
const barOf = (used, cls = '', ...marks) => h('span', { class: `bar ${cls}` }, h('i', { vars: { width: `${Math.min(100, Math.max(0, used))}%` } }), marks);
function drawCrew(o) {
  paint(parts.crew, [o.id, o.agents.map((a) => [a.name, a.state, a.role, a.login, a.quota, a.next]), o.limits, look], () => [h('h2', {}, h('a', { href: link(o.id, TEAM), 'data-k': 'crew' }, 'Agents')), h('ul', {}, o.agents.map((a) => {
    const all = a.state === 'gone' || a.state === 'away' ? [] : windowsOf(a.quota, o.limits), at = a.quota.back_at;
    const says = a.state === 'gone' ? GONE[look].sign : a.login ? 'Needs a login' : a.state === 'resting' ? (at ? (isNear(at) ? `Back at ${clock(at)}` : `Back on ${dateOf(at)}`) : 'At its limit') : a.state === 'away' ? 'Not available' : a.state === 'left_out' ? 'Not in use' : all.length ? '' : a.quota.free ? 'Its model is free' : a.quota.untold ? 'Does not tell its limit' : 'Not known yet';
    return h('li', {}, h('a', { class: `one-agent ${ownOf(a.name)} is-${a.state}`, href: link(o.id, a.name), 'data-k': a.name }, face(a.name, { role: a.state === 'working' ? a.role : '', state: stateOf(a.state, a.login) }), h('b', {}, nameOf(a.name)), says ? h('span', { class: 'num small' }, says) : '', all.length ? h('span', { class: 'wins' }, all.map(([key, name, w]) => h('span', { class: 'win' }, h('span', {}, name), h('span', { class: 'num' }, w ? `${w.used.toFixed(0)}%` : 'Not known'), barOf(w ? w.used : 0, w && w.used >= o.limits[key] ? 'full' : '')))) : ''));
  }))]);
}
function drawLinksOf(o) {
  paint(parts.links, [o.id, o.home, o.links, o.pages], () => [h('h2', {}, 'Links'), h('ul', { class: 'lines' }, linkList(o).map(({ url, name, sign, at }) => h('li', {}, icon(sign), h('a', { class: 'name', href: url, target: '_blank', rel: 'noopener noreferrer', title: at === '' ? '' : at || url, 'data-k': `link-${url}` }, name), icon('i-out'))),
    o.home || o.links.length || o.pages.length ? '' : h('li', {}, icon('i-plus'), h('button', { class: 'name', 'data-k': 'pages', onclick: () => choosePages(o.id) }, 'Add a page or a link')))]);
}
const linkList = (o) => [...(o.home ? [{ url: o.home.url, name: o.home.name, sign: 'i-repo' }] : []), ...o.links.map((l) => ({ url: l.url, name: l.name, sign: signOf(l.url) })), ...o.pages.filter((p) => p.at).map((p) => ({ url: p.url, name: p.name, sign: 'i-web', at: `${p.path}, from ${clock(p.at)}` }))];
function drawOverview(o) {
  const { live } = o, was = away.get(o.id);
  const worth = was && (was.built || was.approved || was.rejected || was.commits.length || was.ended);
  paint(parts.away, [worth ? was : null, opened.has(`${o.id}/back`)], () => (worth ? welcomeBack(o, was) : ''));
  drawTop(o);
  drawNeeds(o);
  const first = !o.setup && firstStory(o);
  parts.now.classList.toggle('card', !o.running && !first);
  parts.now.parentNode.parentNode.classList.toggle('new', Boolean(o.setup)); // then there is nothing else to show
  paint(parts.now, [o.id, o.running, look, o.works.map(({ now: _, ...w }) => w), copies(o), inCopy(o), o.gates, live.phase, live.since, live.until, live.always, live.cause, live.detail, live.story, live.goal, live.ahead, live.held, live.place, live.away, live.ended, live.talks, o.agents.map((a) => [a.state, Boolean(a.login)]), o.stories, needsOf(o).length, o.running ? null : [o.setup, asksOf(o), first && [o.turns.length, alerts.on], o.guide, o.goal, ...['way', 'always'].map((name) => drafts.get(`${o.id}/${name}`))]], () => (o.running ? underWayRows(o) : o.setup ? firstUse(o) : first ? firstDone(o, first) : starter(o)));
  drawMade(o);
  if (worth || first) parts.made.hidden = true; // the same is in what was done meanwhile
  drawCrew(o);
  drawLinksOf(o);
}
// A long list shows its first lines until somebody wants the rest
const some = (list, key, n) => (opened.has(key) ? list : list.slice(0, n));
function more(list, key, n) {
  if (list.length <= n) return '';
  const flip = () => { if (opened.has(key)) opened.delete(key); else opened.add(key); draw(); };
  return h('button', { class: 'btn bare more-of', 'aria-expanded': String(opened.has(key)), 'data-k': `more-${key}`, onclick: flip }, opened.has(key) ? 'Show less' : `Show ${list.length - n} more`);
}
// `sonnet/medium` and `effort=high` are how Overseer notes the model and the effort of a turn
const effortOf = (detail) => { const [, model, effort] = /^(?:(.*)\/|effort=)(\w+)$/.exec(detail) || []; return effort in EFFORTS ? `${model ? `${model}, ` : ''}${EFFORTS[effort].toLowerCase()} effort` : detail; };
// What Overseer wrote before 0.15, in plain words. It says what it does in such words by now, and `about` picks the sign.
const PLAIN = [
  [/^switching (\S+) → (\S+)/, (m) => `${nameOf(m[2])} takes over from ${nameOf(m[1])}`, 'i-agent'],
  [/^autonomous step (\d+)(?:\/(\d+))?$/, (m) => `Step ${m[1]}${m[2] ? ` of ${m[2]}` : ''} started`, 'i-play'],
  [/^running verify command: /, () => 'Running the checks', 'i-test'],
  [/^verify: PASS/, () => 'The checks passed', 'i-ok'],
  [/^verify: FAIL(?: \((.*)\))?/, (m) => `The checks failed${m[1] ? `: ${m[1]}` : ''}`, 'i-warn'],
  [/^local commit created: (\w+) \((.*)\)$/s, (m) => `Committed ${m[1]}: ${m[2]}`, 'i-commit'],
  [/^starting \w+ \(cross-review\) with (\S+)/, (m) => `${nameOf(m[1])} is reviewing`, 'i-search'],
  [/^starting \w+ with (\S+), in a new session/, (m) => `${nameOf(m[1])} is reviewing its own work: no one else can right now`, 'i-search'],
  [/^pushed: (\S+) (\w+):(\S+)$/, (m) => `Pushed ${m[2]} to ${m[1]}/${m[3]}`, 'i-push'],
  [/^(\d+) local commit\(s\) since \w+ have no approval yet/, (m) => `${plural(Number(m[1]), 'earlier commit')} will be in the next review`, 'i-note'],
  [/^paused by user request\.$/, () => 'You ended the run', 'i-stop'],
  [/^stopping active worker/, () => 'You pressed stop', 'i-stop'],
  [/^will pause after/, () => 'Pausing after this step', 'i-pause'],
  [/^pause cancelled/, () => 'Pause cancelled', 'i-play'],
  [/^paused: no eligible provider/, () => 'No agent can take the next turn', 'i-pause'],
  [/^paused: (.*)$/s, (m) => `Paused: ${m[1]}`, 'i-pause'],
  [/^goal completed/, () => 'The agent says the goal is done', 'i-ok'],
  [/^no `OVERSEER_NEXT/, () => 'The run ended: the agent didn’t say what comes next', 'i-stop'],
  [/^reached max steps/, () => 'All requested steps are done', 'i-ok'],
  [/^nobody has quota to work now: the next try is at ([\d:]+)/, (m) => `Everyone is out of quota. Next try at ${m[1]}`, 'i-clock'],
  [/^(.+) needs? a new login, and nobody else can work now: the next try is at ([\d:]+)/, (m) => `Waiting for you to log in to ${listed(m[1].split(' and ').map(nameOf))}. Next try at ${m[2]}`, 'i-pause'],
  [/^(\S+) hit (\w+); failing over to next provider/, (m) => (m[2] === 'AUTH_ERROR' ? `${nameOf(m[1])} is logged out` : m[2] === 'PLAN_ENDED' ? `The plan of ${nameOf(m[1])} ended` : `${nameOf(m[1])} hit its limit`), 'i-warn'],
  [/^handover (\S+) → (\S+)/, (m) => `${nameOf(m[2])} takes over from ${nameOf(m[1])}`, 'i-agent'],
  [/^two rounds in a row brought no commit: the next try is at ([\d:]+)/, (m) => `Two rounds without a commit. Next try at ${m[1]}`, 'i-clock'],
  [/^the loop goes on: another round/, () => 'A new round started', 'i-again'],
  [/^this round found nothing left to do/, () => 'Nothing left to do, so the run ended', 'i-ok'],
  [/^following `(.*?)`: each turn/, (m) => `Following ${m[1]}`, 'i-read'],
  [/^the goal kept for this project: (.*)$/s, (m) => `Goal: ${m[1]}`, 'i-play'],
  [/^(\d+) uncommitted path\(s\) that no agent touched(?: \((\d+) changed by the verify command or a hook\))? stay as they are/, (m) => `${plural(Number(m[1]), 'changed file')} of yours ${m[1] === '1' ? 'stays' : 'stay'} as ${m[1] === '1' ? 'it is' : 'they are'}, out of the commits`, 'i-note'],
  [/^(\d+) uncommitted path\(s\) left by earlier agent turns/, (m) => `${plural(Number(m[1]), 'file')} from earlier turns ${m[1] === '1' ? 'goes' : 'go'} into the next commit`, 'i-note'],
  [/^approved by (\w+), which wrote (?:it|part of it), and by no other provider/, (m) => `Approved by ${nameOf(m[1])}, which worked on it. No other agent reviewed it`, 'i-ok'],
  [/^the wait is over/, () => 'The run ended', 'i-stop'],
];
const SIGNS = { story: 'i-story', epic: 'i-epic', idea: 'i-idea', checks: 'i-ok', push: 'i-push', back: 'i-again', again: 'i-again', wait: 'i-clock', reset: 'i-again', commit: 'i-commit', read: 'i-read', agent: 'i-agent', step: 'i-play', reply: 'i-note' };
function plainly(event) {
  if (event.about !== undefined) return [event.text.split('\n')[0], SIGNS[event.about] || { ok: 'i-ok', warn: 'i-warn', error: 'i-warn' }[event.kind] || 'i-note'];
  for (const [form, words, sign] of PLAIN) {
    const found = form.exec(event.text);
    if (found) return [words(found), sign];
  }
  return [event.text.charAt(0).toUpperCase() + event.text.slice(1).replace(/(?<!\. .*)\.$/s, ''), { ok: 'i-ok', warn: 'i-warn', error: 'i-warn' }[event.kind] || 'i-note'];
}
// What runs in a copy can also run on another computer of the user, and move while it runs. A run that is older than that stays here.
const canMove = (o) => o.stories.deliver === 'pr' && o.stories.checkable && o.stories.checks === 'copy' && !o.stories.copy_fails && (!o.running || Boolean(o.live.moves));
const ALL = 'all'; // this computer and all the others, each with the checks of another story
const allOf = (o) => listed([o.stories.here, ...o.stories.computers.map(({ name }) => name)]);
async function moveChecks(o, on) {
  const { here, computers: others } = o.stories;
  if (!await change(o, 'computer', { text: on }, on === ALL ? `The checks run on ${allOf(o)} now, one story on each` : `The checks run on ${on || here} now`) || !on) return;
  for (const { name } of others.filter((one) => (on === ALL || one.name === on) && !one.rests_until)) await call('/api/computers', { action: 'ask', name }).catch((error) => { if (error.message !== 'gone') toast(`${sentence(error.message)} ${here} runs the checks until then.`, true); });
}
const whichComputer = (o, cls) => choice('Which computers run the checks', cls, [['', o.stories.here], ...o.stories.computers.map(({ name }) => [name, name]), [ALL, 'All']], o.stories.on, (on) => { if (on !== o.stories.on) moveChecks(o, on); });
// What is out of the usual with them, or what the choice does
function aboutComputers(o) {
  const { here, on, computers: others, fails_on: fails, copy_works: works } = o.stories;
  const [every, failed] = [on === ALL, listed(fails)];
  const rests = others.filter((one) => one.rests_until && (every || one.name === on));
  const off = o.running && o.live.away && (every || o.live.away.on === on) && o.live.away;
  return failed && (!on || every) ? `They failed on ${failed} and passed on ${here}, so something that they need may be missing there. Choose ${failed}${every ? ' and then All' : ''} to try again.`
    : rests.length ? `${listed(rests.map((one) => one.name))} ${rests.length > 1 ? 'are' : 'is'} left alone until ${clock(Math.min(...rests.map((one) => one.rests_until)))}, as you chose`
    : off ? `${off.on} could not run them at ${clock(off.at)}: ${sentence(off.why)} ${here} does it until ${off.on} answers.`
      : on && !works ? `The first ones run on ${here}, to see that they pass in a copy` : on && !every ? `${here} runs them when ${on} does not answer` : `With All, one story on each computer`;
}
// It is reached as from a terminal: `ssh` has the key and the address, and nothing of that is kept here
function addComputer(o) {
  const field = (props) => h('input', { autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false', required: true, ...props });
  const name = field({ placeholder: 'PC', maxLength: 24 }), address = field({ placeholder: 'me@my-pc', maxLength: 200 });
  const trouble = h('div', { role: 'alert' });
  const go = h('button', { class: 'btn main of-overseer' });
  const asks = (busy) => { go.disabled = busy; go.replaceChildren(icon(busy ? 'i-hourglass' : 'i-plus'), busy ? 'Asking it' : 'Add'); };
  asks(false);
  const save = async (event) => {
    event.preventDefault();
    trouble.replaceChildren();
    asks(true);
    try {
      const made = await call('/api/computers', { action: 'add', name: name.value, address: address.value });
      sheet.close();
      toast(`${made.name} answers`);
      await refresh(true);
    } catch (error) {
      asks(false);
      trouble.replaceChildren(h('p', { class: 'note' }, inline(error.message === 'gone' ? 'The panel is closed.' : sentence(error.message[0].toUpperCase() + error.message.slice(1)))));
    }
  };
  openSheet('Add a computer', h('form', { class: 'stack say plain write', onsubmit: save }, h('p', {}, 'It runs the checks of a story while the agents work here. Overseer goes there with ', h('code', {}, 'ssh'), ', so log in to it once from a terminal, with a key. No key or password is kept here.'),
    h('label', { class: 'small soft' }, 'Name', name), h('label', { class: 'small soft' }, 'What you type after ssh', address),
    h('details', {}, h('summary', {}, 'What it needs'), h('ul', { class: 'small soft bullets' }, h('li', {}, 'Git, and what the checks use: install it there once.'), h('li', {}, 'On Windows, Linux (', h('code', {}, 'wsl --install'), ') or Git for Windows.'), h('li', {}, 'Each commit goes there with its history. What Git ignores does not, such as ', h('code', {}, '.env'), '.'))),
    trouble, h('div', { class: 'acts' }, go, h('button', { class: 'btn bare', type: 'button', onclick: () => sheet.close() }, 'Cancel'))));
  name.focus();
}
// --- What the user sets. One row for each: its name, what it does in a few words, and the switch or the choice at the end.
const set = (title, about, control, cls = '', under = '') => h('div', { class: `set ${cls}` }, h('div', { class: 'txt' }, h('b', {}, title), about ? h('p', { class: 'soft small' }, about) : ''), control, under);
const flip = (name, key, on, press, off = false) => h('button', { class: 'job-switch of-overseer', role: 'switch', 'aria-checked': String(on), 'aria-label': name, disabled: off, 'data-k': key, onclick: press }, h('i'));
const change = (o, action, body, done) => act(() => call('/api/stories', { project: o.id, action, ...body }), done);
// How many build next to each other, each a story of its own. `alone` is why it is one after the other all the same
const SEVERAL = [1, 2, 3];
const whyAlone = (o, always) => (o.stories.merge !== 'overseer' ? 'One at a time until Overseer merges the pull requests' : o.stories.checkable && (o.stories.checks === 'here' || o.stories.checks === 'copy' && o.stories.copy_fails) ? 'One at a time until the checks run in a copy or in CI' : always ? '' : 'One at a time until it runs nonstop');
const howMany = (o, always) => set('Agents at the same time', o.stories.agents > 1 && whyAlone(o, always) || 'Each writes a story of its own', choice('Agents at the same time', 'seg', SEVERAL.map((n) => [n, String(n)]), o.stories.agents, (n) => change(o, 'agents', { id: n })));
// The same rows while it runs and before it begins
const runRows = (o, always, press) => [
  press ? set('Run nonstop', (o.running ? !o.live.stories : (drafts.get(`${o.id}/way`) ?? o.stories.way) !== STORIES) ? 'When nothing is left, it looks again, and waits for quota by itself' : 'When a story is done, the next one begins', flip('Run nonstop', 'always', always, press)) : '',
];
const storyRows = (o, always) => (o.stories.deliver !== 'pr' ? '' : [!o.running || 'hands' in o.live ? howMany(o, always) : '', canMove(o) && o.stories.computers.length ? set('Checks on', aboutComputers(o), whichComputer(o, 'seg')) : '']);
// It is drawn again while it is open, like the page under it
const runBox = h('div', { class: 'set-list' });
function showRunSettings() {
  painted.delete(runBox);
  openSheet('Run settings', runBox, 'low near');
  drawRunSettings(data.overview);
}
function drawRunSettings(o) {
  if (!sheet.open || !runBox.isConnected) return;
  if (!o.running) { sheet.close(); return; }
  const { live } = o, send = (action, done) => act(() => call('/api/control', { project: o.id, action }), done);
  const waits = live.phase === 'waiting';
  const press = !live.talks || !live.loop && !waits ? null : () => (waits ? send('always off', 'The run ends') : send(live.always ? 'always off' : 'always on', live.always ? 'It ends when this is done' : 'It goes on until you stop it'));
  paint(runBox, [o.id, live.always, live.talks, live.loop, waits, live.pausing, live.stories, 'hands' in live, live.moves, live.away, { ...o.stories, stories: 0, past: 0, epics: 0, ideas: 0, proposed: 0, finished: 0 }], () => [
    runRows(o, waits || Boolean(live.always), press), live.stories ? storyRows(o, waits || live.always) : '',
    h('div', { class: 'acts' }, h('button', { class: 'btn stop', disabled: !live.talks || live.pausing === 'stop', 'data-k': 'stop', onclick: () => stopNow(o) }, icon('i-stop'), live.pausing === 'stop' ? 'Stopping' : 'Stop now'))]);
}
// --- The first use of a project: three questions, one after the other, and the first story begins. An answer that was
// given is one line, and the questions that come later are only named.
const setUp = (o, action, body, done) => act(() => call('/api/setup', { project: o.id, action, ...body }), done);
const asksOf = (o) => ['question', 'command', 'first'].map((name) => drafts.get(`${o.id}/${name}`));
function firstUse(o) {
  const { setup: s } = o, ready = s.agents.filter((a) => a.state === 'ready').map((a) => a.name);
  const given = [s.seen && ready.length > 0, Boolean(s.command) || s.untested, false];
  const at = drafts.get(`${o.id}/question`) ?? given.indexOf(false);
  const goTo = (n) => { if (n === undefined) drafts.delete(`${o.id}/question`); else drafts.set(`${o.id}/question`, n); draw(); parts.now.querySelector('.at h2')?.focus(); };
  const tests = s.trial?.state === 'passed' && s.trial.command === s.command ? ', which passes now.' : '.';
  const questions = [
    ['Who works here?', 'The coding agents of this computer', `${names(ready)}. ${ready.length > 1 ? 'One writes, and another one reviews.' : 'It writes, and reviews that in a new session.'}`, () => whoWorks(o, ready, goTo)],
    ['How do you see that it works?', 'The command that runs the tests', s.command ? [h('code', {}, s.command), tests] : 'There are no tests yet, so only the review decides.', () => howItWorks(o, goTo)],
    ['What comes first?', 'One small thing, to see how it goes', '', () => whatFirst(o)],
  ];
  return h('ol', { class: 'setup' }, questions.map(([title, brief, answer, ask], n) => {
    const done = n !== at && given[n];
    return h('li', { class: n === at ? 'at' : done ? 'given' : '', 'aria-current': n === at ? 'step' : null }, h('span', { class: 'nr num' }, done ? icon('i-ok') : String(n + 1)),
      h('div', { class: 'txt' }, h('h2', { tabindex: '-1' }, title), n === at ? ask() : h('p', { class: 'soft' }, done ? answer : brief)),
      done ? h('button', { class: 'btn bare', 'data-k': `ask-${n}`, 'aria-label': `Change: ${title}`, onclick: () => goTo(n) }, 'Change') : '');
  }));
}
function whoWorks(o, ready, goTo) {
  const { agents } = o.setup;
  const says = { ready: (a) => (a.email ? `Ready, as ${a.email}` : 'Ready'), login: () => 'Installed, but no login was found. Type this once in a terminal:', missing: () => 'Not installed', off: () => 'Not used in this project' };
  const end = { ready: () => signFor('i-ok', 'good'), missing: (a) => h('a', { class: 'btn', href: a.link, target: '_blank', rel: 'noopener noreferrer', 'data-k': `get-${a.name}`, 'aria-label': `How to install ${nameOf(a.name)}` }, 'How to install', outside()), off: () => '',
    login: (a) => h('span', { class: 'type' }, h('code', {}, a.command), navigator.clipboard ? h('button', { class: 'btn bare', 'data-k': `copy-${a.name}`, 'aria-label': `Copy ${a.command}`, onclick: () => navigator.clipboard.writeText(a.command).then(() => toast('Copied'), () => toast('The browser did not let it be copied', true)) }, 'Copy') : '') };
  const again = h('button', { class: `btn ${ready.length ? 'bare' : 'main'}`, 'data-k': 'look-again', onclick: () => setUp(o, 'look', {}, 'Looked again') }, icon('i-again'), 'Look again');
  return [h('p', { class: 'soft' }, 'Overseer uses the coding agents of this computer, with your own subscriptions. One is enough. With two, each one reviews what the other wrote. They run commands in this project without asking you.'),
    agents.length ? h('div', { class: 'set-list' }, agents.map((a) => h('div', { class: 'set' }, face(a.name, { state: a.state === 'ready' ? '' : a.state === 'login' ? 'locked' : 'left_out' }), h('div', { class: 'txt' }, h('b', {}, nameOf(a.name)), h('p', { class: 'soft small' }, says[a.state](a))), end[a.state](a)))) : h('p', { class: 'soft tried' }, icon('i-hourglass'), 'Looking for them'),
    h('div', { class: 'acts' }, ready.length ? h('button', { class: 'btn main', 'data-k': 'go-on', onclick: async () => { if (await setUp(o, 'agents')) goTo(); } }, `Go on with ${ready.length > 2 ? `these ${ready.length}` : names(ready)}`) : '', again)];
}
function howItWorks(o, goTo) {
  const { command, found, trial } = o.setup, key = `${o.id}/command`;
  const field = h('input', { type: 'text', class: 'mono', 'aria-label': 'Command that runs the tests', placeholder: 'npm test', maxLength: 2000, spellcheck: false, autocapitalize: 'off', autocomplete: 'off', 'data-k': 'command', oninput: () => { drafts.set(key, field.value); show(); } });
  field.value = drafts.get(key) ?? (command || trial?.command || found.command);
  const from = h('p', { class: 'soft' }), result = h('div'), acts = h('div', { class: 'acts' });
  const attempt = () => setUp(o, 'try', { command: field.value });
  const use = async () => { if (await setUp(o, 'use', { command: field.value }, ({ file }) => `Kept in ${file}. Commit it with the project.`)) { drafts.delete(key); goTo(); } };
  const none = async () => { if (await setUp(o, 'untested')) { drafts.delete(key); goTo(); } };
  const button = (name, words, press, cls = '', sign = '') => h('button', { class: `btn ${cls}`, 'data-k': name, disabled: name !== 'no-tests' && !field.value.trim(), onclick: press }, sign ? icon(sign) : '', words);
  const line = (cls, sign, ...words) => h('p', { class: `tried ${cls}`, role: 'status' }, icon(sign), h('span', {}, words));
  const show = () => {
    const text = field.value.trim(), its = trial?.command === text ? trial.state : '', took = trial?.seconds >= 1 ? span(trial.seconds) : '';
    const said = trial?.said.length ? h('pre', { class: 'cmd', tabindex: '0', 'aria-label': 'The end of what it said' }, trial.said.join('\n')) : '';
    from.replaceChildren('Overseer runs this command after each change, and nothing counts as done before it passes.', ...(text && text === found.command ? [' This one comes from ', h('code', {}, found.file), '.'] : []));
    result.replaceChildren(...[{ running: line('soft', 'i-hourglass', 'It runs now, ', timer(trial?.since)), passed: line('good', 'i-ok', `It passes now${took && `, in ${took}`}`), stopped: line('soft', 'i-stop', 'Stopped'),
      failed: [line('bad', 'i-warn', `It fails now${took && `, after ${took}`}. If you use it, the first story has to make it pass too.`), said], slow: [line('bad', 'i-warn', `It had not ended after ${took}, so it was stopped`), said] }[its] || ''].flat().filter(Boolean));
    acts.replaceChildren(...(its === 'running' ? [button('stop-try', 'Stop', () => setUp(o, 'stop'), '', 'i-stop')]
      : its === 'passed' ? [button('use', 'Use it', use, 'main'), button('try', 'Try it again', attempt)]
        : [button('try', its ? 'Try it again' : 'Try it', attempt, 'main'), its === 'failed' ? button('use', 'Use it anyway', use) : '', button('no-tests', 'There are no tests yet', none, 'bare')]).filter(Boolean));
  };
  show();
  return [from, field, result, acts];
}
function whatFirst(o) {
  const key = `${o.id}/first`, main = o.stories.deliver !== 'pr';
  const words = h('textarea', { 'aria-label': 'What comes first', placeholder: 'A search field above the list. It finds things by name.', maxLength: 4000, 'data-k': 'first', oninput: () => { drafts.set(key, words.value); start.disabled = !words.value.trim() && !o.guide.there; } });
  words.value = drafts.get(key) || '';
  const begin = async () => { if (await setUp(o, 'start', { text: words.value }, 'Started')) drafts.delete(key); };
  const start = h('button', { class: 'btn main', 'data-k': 'start', disabled: !words.value.trim() && !o.guide.there, onclick: begin }, icon('i-play'), 'Start');
  return [h('p', { class: 'soft' }, 'One small thing, to see how it goes. The large ones come after that.'), words,
    o.guide.there ? h('p', { class: 'soft small' }, 'Or leave it empty to follow ', h('button', { class: 'name', 'data-k': 'guide-read', onclick: () => readGuide(o) }, o.guide.path)) : '',
    h('div', { class: 'begin' }, h('p', { class: 'soft small' }, main ? ['It becomes a commit on ', h('b', {}, o.stories.base || 'the branch'), o.gates.push ? ', and is pushed. ' : ', on this computer. Nothing is pushed. '] : `${howDelivered(o)} `, h('a', { href: link(o.id, SETTINGS), 'data-k': 'to-settings' }, 'Change')), start)];
}
// The only story that was ever built here, until something else is planned or done
const firstStory = (o) => { const { stories: all, epics, proposed } = o.stories; return !o.running && all.length === 1 && all[0].status === 'done' && !epics.length && !proposed.length && o.turns.every((t) => t.story === all[0].title) ? all[0] : null; };
function firstDone(o, s) {
  const took = o.turns.filter((t) => t.ended && String(t.role).startsWith('implement')).reduce((sum, t) => sum + t.ended - t.began, 0);
  const did = (sign, ...words) => h('li', {}, sign, h('span', {}, words));
  const next = (sign, title, about, control) => h('div', { class: 'set' }, signFor(sign, 'waits'), h('div', { class: 'txt' }, h('b', {}, title), h('p', { class: 'soft small' }, about)), control);
  const button = (key, words, press, cls = '') => h('button', { class: `btn ${cls}`, 'data-k': key, onclick: press }, words);
  const docs = 'https://github.com/paulohvfs/overseer/blob/main/docs/panel.md#on-your-phone';
  return [h('div', { class: 'card first-done' }, h('header', {}, h('span', { class: 'nr ok' }, icon('i-ok')), h('div', { class: 'txt' }, h('h2', {}, 'Your first story is done'), h('p', { class: 'soft' }, inline(s.title))), s.sha ? button('changed', 'See what changed', () => showCommit(o, { sha: s.sha, at: s.ended })) : ''),
    h('ul', {}, s.built_by.length ? did(face(s.built_by[0]), `${names(s.built_by)} wrote it${took ? ` in ${span(took)}` : ''}`) : '', s.reviewed_by.length ? did(face(s.reviewed_by[0]), `${names(s.reviewed_by)} reviewed and approved it`) : '', o.gates.verify && o.gates.command ? did(signFor('i-test'), h('code', {}, o.gates.command), ' passes') : '')),
  h('h2', {}, 'What next?'), h('div', { class: 'set-list' },
    o.guide.there ? next('i-plan', 'Say what else you want', `It goes before what ${o.guide.path} has`, button('more', 'Add a story', () => writeStory(o))) : next('i-plan', 'Say what else you want', 'An agent writes a plan from a few words of yours, and you read it first', button('more', 'Write a plan', () => writeGuide(o, 'Write a plan'), 'main')),
    next('i-again', 'Let it go on by itself', `${o.guide.there ? 'When a story is done, the next one begins' : 'With a plan, the next story begins when one is done'}, also while you sleep`, o.guide.there ? button('nonstop', 'Run nonstop', () => act(() => call('/api/start', { project: o.id, way: STORIES, always: true }), 'Started'), 'main') : ''),
    onThisComputer ? next('i-bell', 'Follow it on your phone', 'It tells you there when something needs you', h('a', { class: 'btn', href: docs, target: '_blank', rel: 'noopener noreferrer', 'data-k': 'phone' }, 'How to', outside())) : alerts.on ? '' : next('i-bell', 'Know when it needs you', 'An alert on this device, also with this page closed', button('phone', 'Set up', openAlerts)))];
}
// Nothing runs here: what it takes to begin. How a story is delivered is a setting, so here one line tells it.
function starter(o) {
  const t = o.stories, nonstop = `${o.id}/always`;
  const way = drafts.get(`${o.id}/way`) ?? t.way;
  const always = drafts.get(nonstop) ?? Boolean(o.live.always);
  const turn = () => { drafts.set(nonstop, !always); draw(); };
  const head = [h('h2', {}, 'Start a run'), o.live.ended ? h('p', { class: 'soft small' }, `Last run: ${plainly(o.live.ended)[0].replace(/^[A-Z](?=[a-z])/, (c) => c.toLowerCase())}.`) : '',
    choice('How it goes on', 'ways', [[STORIES, 'Story by story', 'An agent divides each epic into stories, and each one is built and checked on its own.'], ['steps', 'Step by step', `It follows the ${o.guide.there ? 'guide' : 'goal'}, and ${o.gates.push ? 'pushes' : 'commits'} each step that passes.`]], way, (value) => { drafts.set(`${o.id}/way`, value); draw(); })];
  const begin = async (body) => { if (await act(() => call('/api/start', { project: o.id, way, always, ...body }), 'Started')) drafts.delete(`${o.id}/way`); };
  const start = (press) => h('button', { class: 'btn main', 'data-k': 'start', onclick: press }, icon('i-play'), 'Start');
  if (way === STORIES) {
    if (isBlank(o)) return [head, sayFirst(o)];
    const held = t.proposed.length && !t.changes && !t.stories.some((s) => s.status === 'doing' || s.next);
    return [head, !o.guide.there ? guide(o) : o.guide.fresh ? guideLine(o) : '', h('div', { class: 'set-list' }, runRows(o, always, turn), storyRows(o, always)),
      h('div', { class: 'begin' }, h('p', { class: 'soft small' }, `${howDelivered(o)} `, h('a', { href: link(o.id, SETTINGS), 'data-k': 'to-settings' }, 'Change')), held ? h('a', { class: 'btn main', href: link(o.id, STORIES), 'data-k': 'start' }, `See the ${plural(t.proposed.length, 'story', 'stories')} to approve`) : start(() => begin({})))];
  }
  const key = `${o.id}/goal`, keeping = `${o.id}/keep`;
  const goal = h('textarea', { placeholder: o.guide.there ? 'Leave it empty to follow the guide.' : 'Say what to build or fix.', 'aria-label': 'Goal', 'data-k': 'goal', maxLength: 20000, oninput: () => { drafts.set(key, goal.value); show(); } });
  // With a guide an empty goal is the usual one, so the last goal is offered and not filled in
  const last = o.live.goal && o.live.goal !== o.default_goal && o.live.goal !== o.goal ? o.live.goal : '';
  goal.value = drafts.get(key) ?? (o.goal || (o.guide.there ? '' : last));
  const again = last ? h('button', { class: 'btn bare last', 'data-k': 'last-goal', onclick: () => { goal.value = last; goal.dispatchEvent(new Event('input')); goal.focus(); } }, icon('i-again'), `Last time: ${last}`) : '';
  const kept = () => Boolean(goal.value.trim()) && (drafts.get(keeping) ?? Boolean(o.goal));
  const every = h('button', { class: 'job-switch of-overseer', role: 'switch', title: 'It becomes the goal of every run here that starts without another one', 'data-k': 'keep', onclick: () => { drafts.set(keeping, !kept()); show(); } }, h('i'), 'Use it every time');
  const steps = h('select', { 'aria-label': 'How long', 'data-k': 'steps' }, [['', 'Until it’s done'], ['1', 'One step'], ['3', '3 steps'], ['10', '10 steps']].map(([value, label]) => h('option', { value }, label)));
  const show = () => {
    every.setAttribute('aria-checked', String(kept()));
    every.hidden = !goal.value.trim();
    if (again) again.hidden = Boolean(goal.value.trim());
  };
  show();
  return [head, o.guide.there ? guideLine(o) : guide(o), h('div', { class: 'say plain of-overseer' }, h('label', { class: 'small soft' }, o.guide.there ? 'Anything specific this time? (optional)' : 'What should it work on?', goal), h('div', { class: 'row' }, every, again)),
    h('div', { class: 'set-list' }, runRows(o, always, turn), always ? '' : set('How long', '', steps)),
    h('div', { class: 'begin' }, h('p', { class: 'soft small' }, `${o.gates.commit ? 'Each step is committed.' : 'Nothing is committed.'} ${o.gates.push ? `What passes ${o.gates.review ? 'the review' : 'the checks'} is pushed.` : 'Nothing is pushed.'}`), start(() => begin({ goal: goal.value, steps: !always && steps.value ? Number(steps.value) : null, keep: kept() })))];
}
const howDelivered = (o) => (o.stories.deliver !== 'pr' ? `Each story goes straight to ${o.stories.base || 'the branch'}.` : o.stories.merge === 'overseer' ? 'Each story gets a pull request, and Overseer merges it once it passes.' : 'Each story gets a pull request, and you merge it.');
// The document that says what is done and what comes next: every turn gets its beginning
const readGuide = (o) => showText(o, { title: 'Project guide', path: o.guide.file, shown: o.guide.path });
const isNew = (o) => (o.guide.fresh ? h('b', { class: 'tag' }, 'New. Read it before you start.') : '');
const guideLine = (o) => h('p', { class: 'guide-line small' }, icon('i-read'), h('span', {}, `It follows ${o.guide.path}. `, isNew(o)), h('button', { class: 'btn bare', 'data-k': 'guide-read', onclick: () => readGuide(o) }, 'Read it'));
const guide = (o) => h('div', { class: 'guide none' }, icon('i-read'), h('div', {}, h('b', {}, o.guide.path ? `The guide ${o.guide.path} says nothing yet` : 'This project has no guide yet'), h('p', { class: 'soft small' }, 'A guide says what is done and what comes next, so every agent knows where to pick up.')),
  o.guide.path ? '' : h('button', { class: 'btn', 'data-k': 'guide-write', onclick: () => writeGuide(o) }, icon('i-edit'), 'Write one'));
// Story by story, the guide or the user says what is wanted. An agent that found nothing would have to guess
const isBlank = (o) => !o.guide.there && !o.stories.epics.length && !o.stories.stories.some((s) => s.status !== 'dropped');
const sayFirst = (o) => h('div', { class: 'guide none' }, icon('i-read'), h('div', {}, h('b', {}, 'What should be built here?'), h('p', { class: 'soft small' }, 'Nothing says it yet. A guide has what you want, in its order, and each phase of it becomes an epic. An agent writes one from a few words of yours, and you read it before anything runs. Or begin with an epic of your own.'),
  h('div', { class: 'acts' }, h('button', { class: 'btn main of-overseer', 'data-k': 'guide-write', onclick: () => writeGuide(o) }, icon('i-edit'), 'Write the guide'), h('button', { class: 'btn', 'data-k': 'epic-first', onclick: () => writeEpic(o) }, icon('i-plus'), 'Add an epic'))));
function writeGuide(o, title = 'Write the project guide') {
  const key = `${o.id}/about`;
  const about = h('textarea', { placeholder: 'A shop for board games. The catalog works; next comes the cart, then payment.', 'aria-label': 'About the project', maxLength: 10000, oninput: () => drafts.set(key, about.value) });
  about.value = drafts.get(key) || '';
  const ask = async (event) => { event.preventDefault(); if (await act(() => call('/api/guide', { project: o.id, about: about.value }), (r) => `${nameOf(r.agent)} is writing it`)) { drafts.delete(key); sheet.close(); } };
  openSheet(title, h('form', { class: 'stack say plain', onsubmit: ask }, h('p', {}, `An agent reads the project and writes ${o.guide.new}: what it is, what to do now, and what comes later. You read it before anything runs with it.`),
    h('label', { class: 'small soft' }, 'What is it, and what do you want next? (optional)', about), h('div', { class: 'acts' }, h('button', { class: 'btn main' }, icon('i-edit'), 'Write it'))));
  about.focus();
}
// Each project has its own sign on its tab: its crest, with a light while it works
let signed = '';
function signTab(project, running) {
  const wanted = project ? `${project.id}${running}` : '';
  if (signed === wanted) return;
  signed = wanted;
  const tag = document.querySelector('link[rel="icon"]');
  if (!project) { tag.href = '/art/overseer.svg'; return; }
  const mark = crest(project);
  const drawn = document.querySelector(mark.querySelector('use').getAttribute('href'));
  const lines = [...drawn.childNodes].map((n) => new XMLSerializer().serializeToString(n)).join('');
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="9" fill="hsl(${mark.style.getPropertyValue('--hue')} 45% 34%)"/><g transform="translate(6 6)" fill="none" stroke="#fff" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${lines}</g>${running ? '<circle cx="25" cy="7" r="6" fill="#3ddc84" stroke="#0b1a20" stroke-width="2"/>' : ''}</svg>`;
  const old = tag.href;
  tag.href = URL.createObjectURL(new Blob([svg], { type: 'image/svg+xml' }));
  if (old.startsWith('blob:')) URL.revokeObjectURL(old);
}
// --- The stories: what the epics are divided into, and how far each one is
// A decision that is only on the branch of a story is answered through the story
const kept = (s) => (s.questions || []).map((d) => ({ ...d, id: `story-${s.id}-${d.question}`, story: s.id, more: s.questions.length - 1 }));
const askedIn = (o, s) => o.decisions.find((d) => !d.answer && s.decisions.includes(String(d.id))) || kept(s)[0];
// A decision that holds a story back is told with the story
const loose = (o) => o.decisions.filter((d) => !d.answer && !o.stories.stories.some((s) => s.status === 'waiting' && s.decisions.includes(String(d.id))));
const pullOf = (s, words) => (/^https?:/.test(s.pr?.url || '') ? h('a', { href: s.pr.url, target: '_blank', rel: 'noreferrer' }, words || (s.pr.number ? `Pull request ${s.pr.number}` : 'Its branch'), outside()) : '');
const sentence = (text) => (/[.!?…]$/.test(text) ? text : `${text}.`);
const names = (agents) => listed(agents.map(nameOf));
// Why a run that builds stories waits, and what ends the wait
const HELD = {
  approve: () => ['The plan waits for your approval.', 'It goes on as soon as you approve it.'],
  stories: (at) => [sentence(at.detail), `It goes on as soon as you answer. Otherwise it looks again at ${clock(at.until)}.`],
  failures: (at) => [sentence(at.detail), `It takes the next one at ${clock(at.until)}.`],
  merge: (at) => [sentence(at.detail), 'It goes on as soon as one is merged.'],
  network: (at) => [sentence(at.detail), `It tries again at ${clock(at.until)}. There is nothing you need to do.`],
  review: (at) => [sentence(at.detail), `It tries again at ${clock(at.until)}.`],
  plan: (at) => [sentence(at.detail), `It tries again at ${clock(at.until)}, or as soon as you change something in the plan.`],
};
// The stories that CI has while an agent builds another one, in the order in which they are merged
const aheadOf = (o) => (o.running ? [o.live.ahead || []].flat() : []).map((at) => ({ ...at, s: o.stories.stories.find((s) => s.id === at.story && s.status === 'doing') })).filter((at) => at.s);
// What works now, each on something of its own: the turn of the run, or the agents that build next to each other
const turnsOf = (o) => o.works.filter((w) => w.phase === 'turn');
const turnBy = (o, name) => turnsOf(o).find((w) => w.provider === name);
// What is told of the agent that has this story, or of the run
const workOn = (o, s) => o.works.find((w) => w.story === s.id) || o.live;
const inCi = (o, s) => aheadOf(o).find((at) => at.s === s || at.story === s.id);
// The checks that run in a copy of the project while the agents work, one story after the other
// Until they passed there once the agents wait for them, so it is as if they ran in the project
const inCopy = (o) => (o.running ? o.live.place === 'copy' : o.stories.way === STORIES && o.stories.deliver === 'pr' && o.stories.checkable && o.stories.checks === 'copy' && !o.stories.copy_fails);
const copies = (o) => (o.running && o.live.copies) || [];
const runsOn = (o, { on }) => (on ? ` on ${on}` : o.stories.on === ALL && o.live.moves ? ` on ${o.stories.here}` : o.live.away ? ` on ${o.stories.here}, because ${o.live.away.on} cannot run them now` : o.stories.on && o.live.moves ? ` on ${o.stories.here}` : '');
function checkOf(o, s) {
  const one = copies(o).find((c) => c.story === s.id);
  return one && { is: one.state, since: one.state === 'running' && one.since, says: `Its checks ${{ waiting: 'wait for their turn', running: `are running${runsOn(o, one)}`, passed: 'passed', failed: 'failed', stopped: 'begin again once the story under it is fixed' }[one.state]}` };
}
function checksOf(o, at) {
  const line = aheadOf(o);
  const last = line[line.findIndex((other) => other.story === at.story) - 1];
  if (!at.pull) {
    const check = checkOf(o, at.s);
    return check?.is === 'passed' ? `Its checks passed. Its pull request ${last && !last.pull ? `opens after that of “${last.s.title}”` : o.live.phase === 'turn' ? `opens when ${nameOf(o.live.provider)} is done with its step` : 'is about to open'}` : check?.says || 'Its checks are about to begin';
  }
  if (at.silent) return 'GitHub does not answer. It is asked again every few minutes';
  if (!o.stories.ci) return last ? `It is merged after ${last.pull ? `PR ${last.pull}` : `“${last.s.title}”`}` : 'It is about to be merged';
  const before = o.stories.merge === 'overseer' && at.done === at.of && last;
  if (!at.of) return before && at.waits ? `CI begins once PR ${before.pull} is merged` : 'CI is about to begin';
  return `${at.done} of ${plural(at.of, 'check')} finished${before ? `, and PR ${before.pull} goes first` : ''}`;
}
// The stories of the run that are not done, the one that is merged next at the top
function underWay(o) {
  if (!o.running) return [];
  const line = aheadOf(o).map((at) => at.s);
  const later = o.stories.stories.filter((s) => s.status === 'doing' && s.stage === 'later' && !line.includes(s));
  const now = o.stories.stories.filter((s) => workOn(o, s).story === s.id && s.status === 'doing' && !line.includes(s) && !later.includes(s));
  const before = now.filter((mine) => mine.pr?.number && line.some((s) => mine.pr.number < s.pr?.number)); // an agent went back to one that others are on top of
  return [...before, ...line, ...later, ...now.filter((s) => !before.includes(s))];
}
// What a story goes through. In a copy the checks run during the review and the next story, so they are not before the review
function stagesOf(o, byPull) {
  const check = ['verify', 'Check', o.gates.verify, 'i-test'], after = byPull && inCopy(o);
  return [['write', 'Write', true, 'i-code'], !after && check, ['review', 'Review', o.gates.review, 'i-eye'], after && check, ...(byPull ? [o.stories.ci && ['ci', 'CI', true, 'i-ci'], ['merge', 'Merge', true, 'i-merge']] : [['push', 'Push', o.gates.push, 'i-push']])].filter(Boolean);
}
// How far each of these is: `past`, `at` work, `next`, or `bad`. `waits` is when nothing happens in the step `at` yet, and `check` is what the checks in a copy are at
function marksOf(stages, { at, waits, check }) {
  const here = stages.findIndex(([key]) => key === at);
  return stages.map(([key], i) => (key === 'verify' && check && (at === 'review' || at === 'verify') ? { running: 'at', passed: 'past', failed: 'bad' }[check] || 'next' : i === here ? (waits ? 'next' : 'at') : i < here ? 'past' : ''));
}
// Where the work is between writing and the end
function stepOf(o, live = o.live) {
  if (live.phase === 'verify' || live.phase === 'ci') return live.phase;
  if (live.phase === 'turn') return live.role === 'plan' ? '' : /review|mediate/.test(live.role || '') ? 'review' : 'write';
  return o.running && live.story && o.stories.stories.some((s) => s.id === live.story && s.stage === 'merge') ? 'merge' : '';
}
const epicOf = (o, id) => o.stories.epics.find((e) => e.id === id);
const toEpic = (o, e) => h('a', { href: link(o.id, STORIES, EPIC, String(e.id)), 'data-k': `epic-${e.id}`, onclick: () => sheet.close() }, e.title);
// Each epic has a color, which is none of those that say how far a story is
const HUES = [222, 322, 186, 262, 350, 292];
const hueOf = (e) => ({ '--hue': String(HUES[e.id % HUES.length]) });
const tagOf = (o, e) => h('span', { class: 'of-epic', vars: hueOf(e) }, h('i'), toEpic(o, e));
const isPlanning = (o) => o.live.role === 'plan' && o.live.phase === 'turn';
const phone = matchMedia('(max-width: 820px)');
const touch = matchMedia('(pointer: coarse)');
const wide = matchMedia('(min-width: 1100px)');
wide.addEventListener('change', () => draw());
function kinds(o) {
  const kind = (tab, sign, what, at) => h('a', { href: link(o.id, STORIES, tab), 'aria-current': at && 'page', 'data-k': `kind-${what}` }, icon(sign), what);
  return h('nav', { class: 'seg kinds', 'aria-label': 'What to show' }, kind('', 'i-story', 'Stories', route.tab !== EPICS), kind(EPICS, 'i-epic', 'Epics', route.tab === EPICS));
}
// A list says how much more there is and opens on a press. It stays open while the page draws it again.
function fold(key, says, build) {
  return h('details', { class: 'fold', open: opened.has(key), ontoggle: (e) => { if (e.target.open) opened.add(key); else opened.delete(key); } }, h('summary', { 'data-k': `fold-${key}` }, h('span', { class: 'to-open' }, says), h('span', { class: 'to-shut' }, 'Show less')), build());
}
const upTo = (key, items, most, build, more = (n) => `Show ${n} more`) => (items.length <= most + 1 ? build(items) : [most ? build(items.slice(0, most)) : '', fold(key, more(items.length - most), () => build(items.slice(most)))]);
// The columns, and what it means to be in each
const LANES = [['backlog', 'Backlog', 'For later'], ['planned', 'Planned', 'Waits for another story'], ['todo', 'To do', 'Can start now'], ['working', 'Working', 'Being built'], ['hold', 'On hold', 'Needs you'], ['done', 'Done', '']];
const laneOf = (key) => LANES.find(([name]) => name === key);
const column = (state, title, n, ...body) => h('section', { class: `card column is-${state}` }, h('header', {}, icon(`i-${state}`), h('h2', {}, title), h('span', { class: 'num soft' }, String(n))), body);
const merges = (o) => (o.stories.deliver === 'pr' ? 'merged' : 'finished');
const inTurn = (rows, key) => rows.filter((s) => s.column === key).sort((a, b) => (key === 'done' ? b.ended - a.ended : Number(b.next) - Number(a.next) || Number(Boolean(b.branch)) - Number(Boolean(a.branch))));
// On the page of an epic, under each other and in the order in which they matter to the user
function columnsOf(o, rows) {
  const list = (stories) => h('ul', {}, stories.map((s) => opens(storyCard(o, s, false), () => readStory(o, s))));
  return ['hold', 'working', 'todo', 'planned', 'backlog', 'done'].map((key) => {
    const mine = inTurn(rows, key);
    if (!mine.length) return '';
    return column(key, laneOf(key)[1], mine.length, upTo(`${o.id}/${route.log}/${key}`, mine, key === 'done' ? 0 : key === 'hold' ? mine.length : 7, list, key === 'done' ? (n) => `${plural(n, 'story', 'stories')}, the last one ${merges(o)} ${clock(mine[0].ended)}` : undefined));
  });
}
// --- The board. The columns are next to each other, and each can be folded. An empty one is, until a story comes. On a phone
// one that is open fills the page.
const filters = new Map(); // project -> the epic whose stories are shown, or '' for all
const showOnly = (o, epic) => { filters.set(o.id, epic); laneAt = ''; draw(); };
const LANE_WIDTH = [205, 46, 10]; // open, folded, and between two
const peeked = new Set(); // the empty ones that somebody opened, until something is in them
function foldedLanes(counts) {
  const chosen = JSON.parse(remembered('overseer-lanes') || '{}');
  for (const key of peeked) if (counts[key]) peeked.delete(key);
  const folded = LANES.map(([key]) => key).filter((key) => (counts[key] ? chosen[key] === 'folded' : !peeked.has(key)));
  if (!wide.matches) return folded;
  const [open, shut, gap] = LANE_WIDTH;
  const needs = () => (LANES.length - folded.length) * open + folded.length * shut + (LANES.length - 1) * gap;
  // Where not all of them fit, those that matter least now
  for (const key of ['backlog', 'done', 'planned']) if (!chosen[key] && !folded.includes(key) && needs() > parts.list.clientWidth) folded.push(key);
  return folded;
}
function foldLane(key, n, open) {
  if (n) remembered('overseer-lanes', JSON.stringify({ ...JSON.parse(remembered('overseer-lanes') || '{}'), [key]: open ? 'open' : 'folded' }));
  else if (open) peeked.add(key);
  else peeked.delete(key);
  if (open) laneAt = key;
  draw();
  document.querySelector(`[data-k="fold-${key}"]`)?.focus({ preventScroll: true });
}
let resized = 0;
addEventListener('resize', () => { clearTimeout(resized); resized = setTimeout(() => { if (route.agent === STORIES) draw(); }, 150); });
// Which column the phone shows. It begins with what needs the user, or else with what is being built.
let laneAt = '';
let shut = ''; // the folded ones, as they were drawn last
function markLane(key) {
  laneAt = key;
  for (const tab of parts.lanes.children) tab.setAttribute('aria-current', String(tab.dataset.k === `lane-${key}`));
}
function toLane(key, how = 'smooth') {
  const lane = parts.list.querySelector(`[data-lane="${key}"]`);
  if (lane) parts.list.scrollTo({ left: lane.offsetLeft - parts.list.firstElementChild.offsetLeft, behavior: how });
  markLane(key);
}
function followSwipe() {
  let still = 0;
  parts.list.addEventListener('scroll', () => {
    if (wide.matches) return;
    clearTimeout(still);
    still = setTimeout(() => {
      const from = parts.list.firstElementChild?.offsetLeft;
      const near = [...parts.list.querySelectorAll('.lane:not(.folded)')].map((lane) => [Math.abs(lane.offsetLeft - from - parts.list.scrollLeft), lane.dataset.lane]).sort(([a], [b]) => a - b)[0];
      if (!near?.[1] || near[1] === laneAt) return;
      markLane(near[1]);
      if (parts.lanes.getBoundingClientRect().top <= parseFloat(getComputedStyle(parts.lanes).top)) parts.list.scrollIntoView({ block: 'start' }); // or a short column is out of sight
    }, 90);
  }, { passive: true });
}
const epicCard = (o, e) => h('li', { class: 'item opens', onclick: (event) => { if (!event.target.closest('a, button')) location.hash = link(o.id, STORIES, EPIC, String(e.id)); } },
  h('p', { class: 'of-epic', vars: hueOf(e) }, h('i'), 'Epic'), h('a', { class: 'name', href: link(o.id, STORIES, EPIC, String(e.id)), 'data-k': `epic-card-${e.id}` }, e.title), e.goal ? h('p', {}, inline(e.goal)) : '',
  h('p', { class: 'foot' }, isPlanning(o) && (e.writing || o.stories.divided === e.id) ? stateOfEpic(o, e) : e.id === o.stories.divided ? chip('next', 'Up next') : heftOf(e), e.total ? ` · ${plural(e.total, 'story', 'stories')} so far` : ''));
// Where an idea can go: into a story that nobody has begun, as a task of it, or into the list. The agent says which.
const OWN = 'A story of its own';
const take = (o, s, into) => change(o, 'take', { id: s.id, into }, (made) => (made.id !== s.id ? `It is a task of “${titleOf(o, made.id)}” now` : into ? `“${titleOf(o, into)}” has begun already, so this is a story of its own` : 'Added to the end of the list'));
const titleOf = (o, id) => [...o.stories.stories, ...o.stories.past].find((s) => s.id === id)?.title || `#${id}`;
const ideasOf = (o, epic) => o.stories.ideas.filter((s) => !epic || String(s.epic) === String(epic));
const ideaCard = (o, s, tagged) => opens(h('li', { class: 'item' }, h('p', { class: 'small soft' }, `Idea${s.by ? ` from ${nameOf(s.by)}` : ''}`), nameOfStory(o, s), tagged && epicOf(o, s.epic) ? tagOf(o, epicOf(o, s.epic)) : '', h('p', {}, sentence(s.why)), s.part_of ? h('p', { class: 'who' }, `It belongs to #${s.part_of.id} “${s.part_of.title}”.`) : '',
  h('div', { class: 'acts' }, h('button', { class: 'btn', 'data-k': `take-${s.id}`, 'aria-label': `Add${s.part_of ? ` to ${s.part_of.title}` : ''}: ${s.title}`, onclick: () => take(o, s, s.part_of?.id || 0) }, icon('i-plus'), s.part_of ? `Add to #${s.part_of.id}` : 'Add'), s.part_of ? h('button', { class: 'btn', 'data-k': `own-${s.id}`, 'aria-label': `${OWN}: ${s.title}`, onclick: () => take(o, s, 0) }, 'Own story') : '', h('button', { class: 'btn bare', 'data-k': `drop-${s.id}`, 'aria-label': `Dismiss: ${s.title}`, onclick: () => change(o, 'remove', { id: s.id }) }, 'Dismiss'))), () => readStory(o, s));
const NOTHING = { backlog: 'No epics or ideas are left.', planned: 'No story waits for another one.', todo: 'Nothing is left to begin with.', working: 'Nobody builds anything now.', hold: 'Nothing waits for you.', done: 'Nothing yet.' };
function board(o, rows, only, folded) {
  const t = o.stories;
  return LANES.map(([key, title, about]) => {
    const cards = key === 'backlog' ? [...ideasOf(o, only).map((s) => ideaCard(o, s, true)), ...t.epics.filter((e) => e.state === 'later' && (!only || String(e.id) === only)).map((e) => epicCard(o, e))] : inTurn(rows, key).map((s) => opens(storyCard(o, s, true), () => readStory(o, s)));
    const n = String(cards.length);
    if (folded.includes(key)) return h('section', { class: `lane folded is-${key}`, 'data-lane': key }, h('button', { 'data-k': `fold-${key}`, title: `Open ${title}`, 'aria-expanded': 'false', onclick: () => foldLane(key, cards.length, true) }, icon(`i-${key}`), h('span', { class: 'num' }, n), h('span', { class: 'up' }, title)));
    const all = `${o.id}/lane/${key}`;
    const flip = () => { if (opened.has(all)) opened.delete(all); else opened.add(all); draw(); if (!opened.has(all) && parts.list.getBoundingClientRect().top < 0) parts.list.scrollIntoView({ block: 'start' }); };
    return h('section', { class: `lane is-${key}${opened.has(all) ? ' whole' : ''}`, 'data-lane': key, 'aria-label': title }, h('header', {}, icon(`i-${key}`), h('h2', {}, title), h('span', { class: 'num soft' }, n), h('button', { class: 'btn bare', 'data-k': `fold-${key}`, title: `Fold ${title}`, 'aria-label': `Fold ${title}`, 'aria-expanded': 'true', onclick: () => foldLane(key, cards.length, false) }, icon('i-fold')), h('p', {}, key === 'working' && t.deliver === 'pr' ? 'Being built or checked' : about || `${merges(o)[0].toUpperCase()}${merges(o).slice(1)}, the last one first`)),
      h('div', { class: 'in', 'data-scroll': `lane-${key}` }, cards.length ? h('ul', {}, cards) : h('p', { class: 'none' }, only ? 'Nothing of this epic.' : NOTHING[key])),
      h('button', { class: 'btn bare more-of', hidden: true, 'data-all': all, 'data-k': `more-${key}`, 'data-of': title, onclick: flip }));
  });
}
// A column shows the cards that fit on the screen, whole, and says how many more there are
function fitLanes() {
  const screen = document.documentElement.clientHeight;
  // What is above the columns. If that is much, the user scrolls to them, and then only the tabs of the phone are there.
  const above = parts.list.getBoundingClientRect().top + scrollY;
  parts.list.style.setProperty('--above', `${Math.round(above < screen / 2 ? above : 90)}px`);
  for (const button of parts.list.querySelectorAll('.lane > .more-of')) {
    const lane = button.parentElement;
    const cards = [...lane.querySelectorAll('ul > .item')];
    const whole = opened.has(button.dataset.all);
    const says = (words) => { button.textContent = words; button.setAttribute('aria-label', `${button.dataset.of}: ${words}`); button.setAttribute('aria-expanded', String(whole)); };
    lane.classList.toggle('whole', whole); // stays as long as it is while it is measured, or the page would lose its place
    for (const card of cards) card.hidden = false;
    button.hidden = !whole;
    if (whole) { says('Show less'); continue; }
    const box = lane.querySelector('.in');
    box.scrollTop = 0; // the cards are measured from the first one, wherever the user was when the column closed
    if (box.scrollHeight <= box.clientHeight + 1) continue;
    button.hidden = false;
    says('Show more'); // its height is part of what the cards have to leave free
    const end = box.getBoundingClientRect().bottom;
    const fit = Math.max(1, cards.filter((card) => card.getBoundingClientRect().bottom <= end).length);
    for (const card of cards.slice(fit)) card.hidden = true;
    says(`Show ${cards.length - fit} more`);
  }
}
// What the columns are drawn from, besides the stories
const around = (o) => [o.works.map(({ now: _, ...w }) => w), copies(o), inCopy(o), o.stories.ci, wide.matches, o.stories.epics, o.stories.divided, o.stories.epic, o.stories.proposed.length > 0, o.running && [o.live.phase, o.live.provider, o.live.role, o.live.story, o.live.until, o.live.cause, o.live.ahead, o.live.phase === 'ci' && o.live.detail], o.gates, o.stories.deliver, o.decisions.map((d) => [d.id, d.answer])];
function drawStories(o) {
  const t = o.stories;
  const { provider } = o.live;
  const planning = isPlanning(o);
  const epic = epicOf(o, t.epic);
  const next = epicOf(o, t.divided);
  const written = t.epics.filter((e) => e.writing).map((e) => `“${e.title}”`);
  const all = [...t.stories, ...t.past];
  const shown = t.epics.filter((e) => e.state === 'later' || all.some((s) => s.epic === e.id));
  if (!shown.some((e) => String(e.id) === filters.get(o.id))) filters.delete(o.id);
  const only = filters.get(o.id) || '';
  paint(parts.top, [o.id, shown.map((e) => [e.id, e.title]), only, o.talk], () => {
    const pick = h('select', { 'aria-label': 'Epic', 'data-k': 'only', onchange: () => showOnly(o, pick.value) }, h('option', { value: '' }, 'All epics'), shown.map((e) => h('option', { value: String(e.id) }, e.title)));
    pick.value = only;
    return [h('h1', {}, 'Plan'), kinds(o), askField(o), shown.length > 1 ? h('label', { class: `epic-pick${only ? ' on' : ''}`, title: 'Show one epic' }, icon('i-filter'), pick) : '', only ? h('p', { class: 'only' }, tagOf(o, epicOf(o, Number(only))), h('button', { class: 'btn bare', 'data-k': 'all', onclick: () => showOnly(o, '') }, 'Show all')) : ''];
  });
  parts.plan.hidden = !t.proposed.length && !planning;
  paint(parts.plan, [t.proposed, t.changes, t.planned_by, t.is_new, t.source, epic, next, planning && provider, written, o.running, o.live.talks], () => (planning ? h('p', { class: 'planning' }, icon('i-plan'), h('span', {}, h('b', {}, written.length ? `${nameOf(provider)} is writing ${listed(written)} out in full.` : next ? `${nameOf(provider)} is dividing “${next.title}” into stories.` : `${nameOf(provider)} is planning the next epic.`), h('span', { class: 'soft small' }, written.length ? 'It says all that there will be, so that the stories can be made from it. It changes no file.' : next?.written ? 'It goes by what the epic says, and changes no file.' : `It reads ${o.guide.there ? 'the guide and ' : ''}the code, and changes no file.`))) : toApprove(o)));
  const rows = all.filter((s) => !only || String(s.epic) === only);
  const empty = !all.length && !t.ideas.length && !t.epics.some((e) => e.state === 'later');
  parts.list.hidden = empty && (t.proposed.length > 0 || planning);
  parts.list.classList.toggle('board', !empty);
  parts.list.classList.remove('beside');
  parts.lanes.hidden = empty;
  if (empty) {
    paint(parts.list, [o.guide.there, o.running], () => h('section', { class: 'card stories' }, h('header', {}, h('h2', {}, 'No stories yet')), isBlank(o) ? sayFirst(o) : [h('p', { class: 'soft' }, `A run that goes story by story ${o.guide.there ? `makes the phases of ${o.guide.path} into epics, and divides the first one that is left into stories` : 'plans what to build first'}. You can also add your own.`), o.running ? '' : h('a', { class: 'btn', href: link(o.id), 'data-k': 'to-start', onclick: () => drafts.set(`${o.id}/way`, STORIES) }, icon('i-play'), 'Start a run')]));
    return;
  }
  const counts = Object.fromEntries(LANES.map(([key]) => [key, rows.filter((s) => s.column === key).length]));
  counts.backlog = t.epics.filter((e) => e.state === 'later' && (!only || String(e.id) === only)).length + ideasOf(o, only).length;
  const folded = foldedLanes(counts);
  if (!parts.list.children.length) followSwipe();
  const first = !parts.list.children.length || !laneAt;
  if (first && !counts[laneAt]) laneAt = ['hold', 'working', 'todo', 'planned', 'done', 'backlog'].filter((key) => counts[key]).sort((a, b) => folded.includes(a) - folded.includes(b))[0];
  paint(parts.lanes, [counts, laneAt, folded], () => LANES.map(([key, title]) => h('button', { class: `is-${key}${counts[key] ? '' : ' none'}`, 'aria-current': String(key === laneAt), 'data-k': `lane-${key}`, onclick: () => (folded.includes(key) ? foldLane(key, counts[key], true) : toLane(key)) }, h('span', {}, icon(`i-${key}`), h('b', { class: 'num' }, String(counts[key]))), title)));
  paint(parts.list, [rows, t.ideas, only, folded, around(o)], () => board(o, rows, only, folded));
  fitLanes();
  const moved = shut !== folded.join();
  shut = folded.join();
  if (wide.matches || !(first || moved)) return;
  // The phone stays with its column, or goes to the next one that is open when that one was folded
  const keys = LANES.map(([key]) => key), at = keys.indexOf(laneAt);
  toLane([...keys.slice(at), ...keys.slice(0, at).reverse()].find((key) => !folded.includes(key)) || laneAt, 'instant');
}
// --- The epics: what the guide and the user want, built one at a time in their order
const fromWhom = (o, e) => (e.by === 'user' ? 'You' : e.by === 'guide' ? o.stories.source || 'The guide' : nameOf(e.by));
const chip = (state, words, sign) => h('span', { class: `flag is-${state}` }, sign ? icon(sign) : '', words);
// All of its stories are done, and what the agents noticed in it still waits for the user
const leftToDecide = (e) => ['now', 'open'].includes(e.state) && e.ideas > 0 && e.done === e.total && !e.more;
function stateOfEpic(o, e) {
  const t = o.stories;
  if (isPlanning(o) && e.writing) return chip('next', `${nameOf(o.live.provider)} is writing it out`, 'i-plan');
  if (isPlanning(o) && t.divided === e.id && !t.epics.some((other) => other.writing)) return chip('next', `${nameOf(o.live.provider)} is dividing it`, 'i-plan');
  if (e.needs || (e.id === t.epic && t.proposed.length)) return chip('hold', e.needs ? `${e.needs} on hold` : 'To approve', 'i-hold');
  if (e.state === 'later') return e.id === t.divided ? chip('next', 'Up next') : chip('backlog', 'Backlog', 'i-backlog');
  if (leftToDecide(e)) return chip('done', `Built, ${plural(e.ideas, 'idea')} left`, 'i-idea');
  return e.state === 'done' ? chip('done', 'Done', 'i-done') : chip('working', 'Working', 'i-working');
}
// How much of an epic is there, in the colors of the columns
function farOf(e) {
  const shares = [['done', e.done, 'done'], ['working', e.doing, 'working'], ['hold', e.needs, 'on hold'], ['todo', e.todo, 'to do'], ['planned', e.planned, 'planned']].filter(([, n]) => n);
  if (!shares.length) return '';
  return h('div', { class: 'far' }, h('div', { class: 'segments', 'aria-hidden': 'true' }, shares.map(([state, n]) => h('i', { class: `is-${state}`, vars: { '--n': String(n) } }))), h('p', {}, shares.map(([state, n, words]) => h('span', { class: `is-${state}` }, icon(`i-${state}`), h('span', {}, h('b', {}, String(n)), ` ${words}`)))));
}
const firstOf = (text) => prose(text).find((node) => node.tagName === 'P') || '';
// What an epic says so far: all that there will be, or only a few sentences that an agent makes that of
const isBare = (e) => e.bare && e.by !== 'user';
const heftOf = (e) => (e.written ? 'Written out, not divided yet' : isBare(e) ? 'Only a summary so far' : 'Not divided yet');
const inTurnOf = (o) => (o.running && o.live.stories ? o.live.story || o.works.length ? 'after the story that is built now' : 'next' : 'when the next run of stories starts');
const writeOut = (o, e) => change(o, 'write epic', { id: e ? e.id : 0 }, `An agent writes ${e ? 'it' : 'them'} out ${inTurnOf(o)}`);
function when(o, e) {
  const t = o.stories;
  if (e.id === t.epic && t.proposed.length) return `${plural(t.proposed.length, 'story waits', 'stories wait')} for your approval`;
  if (e.state === 'later') {
    const now = epicOf(o, t.epic);
    const says = e.write && !e.writing ? `${isBare(e) ? 'Only a summary so far: an' : 'An'} agent writes it out ${inTurnOf(o)}` : isBare(e) || e.id !== t.divided || isPlanning(o) ? heftOf(e) : `An agent divides it into stories ${now && now.state !== 'done' ? `when “${now.title}” ends` : 'in the next run'}`;
    return [says, e.total && `${plural(e.total, 'story', 'stories')} so far`, e.by === 'user' && 'Yours'].filter(Boolean).join(' · ');
  }
  const last = o.stories.deliver === 'pr' ? 'last merge' : 'last one done';
  return [e.began && `${e.done || e.doing ? 'Started' : 'Divided'} ${clock(e.began)}`, e.ended ? `${last} ${clock(e.ended)}` : e.total && `nothing ${merges(o)} yet`, e.more && 'more stories to come', e.ideas > 0 && !leftToDecide(e) && `${plural(e.ideas, 'idea')} to add or dismiss`].filter(Boolean).join(' · ');
}
function drawEpics(o) {
  const t = o.stories;
  const of = (...states) => t.epics.filter((e) => states.includes(e.state));
  const [begun, later, past] = [of('open', 'now'), of('later'), of('done').reverse()];
  const bare = later.filter((e) => isBare(e) && !e.write && !e.writing);
  paint(parts.top, [o.id, o.talk], () => [h('h1', {}, 'Plan'), kinds(o), askField(o)]);
  const move = (e, way, sign, label, off) => h('button', { class: 'btn bare', disabled: off, title: label, 'aria-label': `${label}: ${e.title}`, 'data-k': `${way}-${e.id}`, onclick: () => change(o, `epic ${way}`, { id: e.id }) }, icon(sign));
  const row = (e) => {
    const at = later.indexOf(e);
    const says = e.goal ? h('p', {}, inline(e.goal)) : firstOf(e.about);
    const mark = stateOfEpic(o, e);
    return h('li', { class: 'opens', vars: hueOf(e), onclick: (event) => { if (!event.target.closest('a, button')) location.hash = link(o.id, STORIES, EPIC, String(e.id)); } }, h('div', { class: 'title' }, h('i'), h('a', { class: 'name', href: link(o.id, STORIES, EPIC, String(e.id)), 'data-k': `epic-${e.id}` }, e.title), /is-(hold|next)/.test(mark.className) || leftToDecide(e) ? mark : ''),
      at >= 0 && later.length > 1 ? h('span', { class: 'moves' }, move(e, 'up', 'i-up', 'Build it earlier', at === 0), move(e, 'down', 'i-down', 'Build it later', at === later.length - 1)) : '', says, e.state === 'later' || e.state === 'done' ? '' : farOf(e), h('p', { class: 'soft small' }, e.state === 'done' ? [e.total && plural(e.total, 'story', 'stories'), e.ended && `done ${clock(e.ended)}`].filter(Boolean).join(' · ') : when(o, e)));
  };
  const list = (epics) => h('ul', { class: 'epics' }, epics.map(row));
  parts.list.classList.toggle('beside', later.length > 0 && begun.length + past.length > 0);
  paint(parts.list, [t.epics, t.source, t.divided, t.epic, t.proposed.length, t.deliver, t.loose, isPlanning(o) && o.live.provider, o.running && [o.live.stories, o.live.story], o.guide.there], () => (t.epics.length ? [
    begun.length ? column('working', 'Working', begun.length, list(begun)) : '',
    later.length ? column('backlog', 'Backlog, in the order in which they are built', later.length, bare.length ? h('div', { class: 'offer-line' }, h('p', { class: 'soft small' }, `${bare.length === 1 ? 'The last one is' : `The last ${bare.length} are`} only a summary until ${bare.length === 1 ? 'its' : 'their'} turn is closer.`), h('button', { class: 'btn', 'data-k': 'write-all', onclick: () => writeOut(o) }, icon('i-plan'), bare.length === 1 ? 'Write it out now' : 'Write them out now')) : '', list(later)) : begun.length ? '' : h('section', { class: 'card' }, h('h2', {}, 'Everything is done'), h('p', { class: 'soft' }, `${o.guide.there ? 'When the guide has nothing left either, an' : 'An'} agent proposes the next one and asks you first. Or add one of yours.`)),
    past.length ? column('done', 'Done', past.length, upTo(`${o.id}/past`, past, 0, list, (n) => `${plural(n, 'epic')}, the last one ${past[0].title}`)) : '',
  ] : [h('section', { class: 'card' }, h('h2', {}, 'No epics yet'), h('p', { class: 'soft' }, `An epic is a larger result, such as “People can pay online”. An agent writes it out in full long before its turn, and divides it into stories when it comes.${o.guide.there ? ` The phases of ${o.guide.path} become epics when the first run plans.` : ''}`), isBlank(o) ? sayFirst(o) : '')]).concat(t.loose.total ? h('p', { class: 'soft small' }, h('a', { href: link(o.id, STORIES, EPIC, '0'), 'data-k': 'epic-0' }, `${plural(t.loose.total, 'story is', 'stories are')} in no epic`), t.loose.done ? `, and ${t.loose.done === t.loose.total ? 'done' : `${t.loose.done} of them ${t.loose.done === 1 ? 'is' : 'are'} done`}.` : '.') : []));
}
const checks = (lines) => h('ul', { class: 'checks' }, lines.map(([line, met]) => h('li', { class: met ? 'yes' : '' }, met ? icon('i-ok') : h('i'), h('span', {}, inline(line)))));
const counted = (agents) => Object.entries(agents).map(([name, n]) => `${nameOf(name)} ${n}`).join(', ');
const dayOf = (at) => { const [date, today] = [new Date(at * 1000), new Date()]; const days = Math.round((today.setHours(0, 0, 0, 0) - new Date(date).setHours(0, 0, 0, 0)) / 864e5); return days === 0 ? 'Today' : days === 1 ? 'Yesterday' : date.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' }); };
const timeOf = (at) => new Date(at * 1000).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
const HAPPENED = {
  divided: (e) => `${nameOf(e.by)} divided it into stories`, merged: ([title]) => `“${title}” was merged`, done: ([title]) => `“${title}” was finished`, added: ([title]) => `You added “${title}”`,
  answered: (titles) => (titles.length === 1 ? `You answered “${titles[0]}”` : `You answered ${titles.length} stories`),
};
// An epic that does not say everything yet, and who does something about it
function toWrite(o, e) {
  if (e.state === 'done' || (e.written && !e.write && !e.writing)) return '';
  const note = (sign, says, ...rest) => h('div', { class: 'note calm stuck' }, icon(sign), h('p', {}, says), rest);
  if (e.writing && isPlanning(o)) return note('i-plan', `${nameOf(o.live.provider)} is writing it out in full.`);
  if (e.write) return note('i-clock', `An agent writes it out in full ${inTurnOf(o)}.`);
  const says = isBare(e) ? 'This is only a summary. An agent writes out all that there will be when its turn is closer.' : 'An agent can write out all that there will be. What it says already stays in it.';
  return note('i-plan', says, h('div', { class: 'acts' }, h('button', { class: 'btn', 'data-k': 'write-out', onclick: () => writeOut(o, e) }, isBare(e) ? 'Write it out now' : 'Write it out')));
}
// One epic: what it says, how much of it is there, its stories and what came of them. 0 has the stories that are in none.
function drawEpic(o) {
  const t = o.stories;
  const id = Number(route.log);
  const e = epicOf(o, id);
  const page = data.epic?.project === o.id && data.epic.id === id ? data.epic : null;
  const crumb = () => h('p', { class: 'crumb' }, h('a', { href: link(o.id, STORIES) }, 'Plan'), h('i', {}, '/'), h('a', { href: link(o.id, STORIES, EPICS) }, 'Epics'));
  const shows = (name, there) => { parts[name].hidden = !there; return there; };
  if (!e && id) {
    paint(parts.top, ['gone'], () => h('div', { class: 'what' }, crumb(), h('h1', {}, 'This epic is gone')));
    for (const name of ['far', 'what', 'list', 'facts', 'decided', 'history']) shows(name, false);
    return;
  }
  const open = !e || e.state !== 'done' || e.id === t.epic;
  const later = t.epics.filter((other) => other.state === 'later');
  const at = later.indexOf(e);
  paint(parts.top, [o.id, e, open], () => [h('div', { class: 'what' }, crumb(), h('h1', {}, e ? e.title : 'Stories in no epic'), e ? '' : h('p', {}, 'They are built before the ones that the agents planned.')),
    open ? h('span', { class: 'acts' }, h('button', { class: 'btn', 'data-k': 'story-add', onclick: () => writeStory(o, null, id) }, icon('i-plus'), 'Add a story'), e ? h('button', { class: 'btn', 'data-k': 'epic-edit', onclick: () => writeEpic(o, e) }, icon('i-edit'), 'Edit') : '') : '']);
  const waits = Boolean(e) && e.id === t.epic && t.proposed.length;
  if (shows('far', Boolean(e?.total || waits))) {
    paint(parts.far, [e, waits], () => [e.total ? [h('h2', {}, `${e.done} of ${plural(e.total, 'story', 'stories')} done${e.more ? ', and more to come' : ''}`), farOf(e)] : '', waits ? h('p', { class: 'note calm' }, h('a', { href: link(o.id, STORIES), 'data-k': 'to-approve' }, `${plural(waits, 'story waits', 'stories wait')} for your approval`)) : '']);
  }
  if (shows('what', Boolean(e))) {
    paint(parts.what, [e, page?.criteria, isPlanning(o) && o.live.provider, o.running && [o.live.stories, o.live.story]], () => [toWrite(o, e), e.goal || e.about || e.done_when ? [h('div', { class: 'prose' }, e.goal ? [h('h3', {}, 'Goal'), h('p', {}, inline(e.goal))] : '', prose(e.about)), page?.criteria.length ? [h('h3', {}, 'Done when'), checks(page.criteria.map((one) => [one.text, one.met]))] : ''] : h('p', { class: 'soft' }, 'It does not say yet what it is about.', '')]);
  }
  shows('list', Boolean(page));
  paint(parts.list, [page?.stories, id, e?.state, waits, o.stories.ideas, around(o)], () => {
    const ideas = id ? ideasOf(o, id) : [];
    const says = e?.state === 'later' ? `When its turn comes, an agent divides it into stories by what it says here.${page?.stories.length ? '' : ' You can add some yourself before that.'}` : !page?.stories.length && !waits ? 'There are no stories.' : '';
    return [ideas.length ? h('section', { class: 'card column is-backlog' }, h('header', {}, icon('i-idea'), h('h2', {}, 'Ideas from the agents'), h('span', { class: 'num soft' }, String(ideas.length))), h('p', { class: 'soft small' }, `${e && leftToDecide(e) ? 'Every story of this epic is done. ' : ''}The agents noticed ${ideas.length === 1 ? 'this' : 'these'} on the way. ${ideas.length === 1 ? 'Add it as a story, or dismiss it' : 'Add each as a story, or dismiss it'}: the epic closes once nothing is left here.`), h('ul', {}, ideas.map((s) => ideaCard(o, s)))) : '', columnsOf(o, page?.stories || []), says ? h('p', { class: 'soft small' }, says) : ''];
  });
  if (shows('facts', Boolean(e && page))) {
    const begun = page.stories.some((s) => ['doing', 'ready', 'done'].includes(s.status) || s.branch);
    const out = async () => {
      if (!confirm(`Remove “${e.title}”?${e.total ? ` ${e.total === 1 ? 'Its story goes' : `Its ${e.total} stories go`} with it.` : ''}${e.by === 'guide' ? ' It does not come back from the guide.' : ''}`)) return;
      if (await change(o, 'remove epic', { id: e.id }, 'Removed')) location.hash = link(o.id, STORIES, EPICS);
    };
    const on = (moment) => `${dayOf(moment)}, ${timeOf(moment)}`;
    const { merged, open: left } = page.pulls;
    const facts = [['State', stateOfEpic(o, e)], ['Order', `${e.number} of ${t.epics.length}`], e.state !== 'later' && e.began && ['Started', on(e.began)], e.ended && [t.deliver === 'pr' ? 'Last merge' : 'Last one done', on(e.ended)], (merged || left) && ['Pull requests', [merged && `${merged} merged`, left && `${left} open`].filter(Boolean).join(', ')], counted(page.built) && ['Built by', counted(page.built)], counted(page.reviewed) && ['Reviewed by', counted(page.reviewed)], ['From', fromWhom(o, e)]].filter(Boolean);
    paint(parts.facts, [e, open, at, later.length, begun, page.pulls, page.built, page.reviewed, t.source, t.epics.length, t.divided, t.epic, waits, isPlanning(o) && o.live.provider, dayOf(now())], () => [h('header', {}, h('h2', {}, 'Details')), h('dl', { class: 'facts-list' }, facts.map(([name, what]) => [h('dt', {}, name), h('dd', {}, what)])),
      open && (at >= 0 || !begun) ? h('div', { class: 'acts' }, at >= 0 && later.length > 1 ? [h('button', { class: 'btn', disabled: at === 0, 'data-k': 'up', onclick: () => change(o, 'epic up', { id: e.id }) }, icon('i-up'), 'Earlier'), h('button', { class: 'btn', disabled: at === later.length - 1, 'data-k': 'down', onclick: () => change(o, 'epic down', { id: e.id }) }, icon('i-down'), 'Later')] : '', begun ? '' : h('button', { class: 'btn stop', 'data-k': 'epic-remove', onclick: out }, 'Remove')) : '']);
  }
  if (shows('decided', page?.decided.length)) {
    const list = (ones) => h('ul', { class: 'rows' }, ones.map((one) => h('li', {}, h('button', { class: 'name', title: 'Read the story', onclick: () => readStory(o, page.stories.find((s) => s.id === one.story)) }, inline(one.asked)), h('p', { class: 'chosen' }, one.answer))));
    paint(parts.decided, [page.decided, page.stories], () => [h('header', {}, h('h2', {}, 'What you decided'), h('span', { class: 'num soft' }, String(page.decided.length))), upTo(`${o.id}/${id}/decided`, page.decided, 3, list)]);
  }
  if (shows('history', page?.history.length)) {
    const list = (events) => h('ul', { class: 'events' }, events.map((event, i) => [i && dayOf(events[i - 1].at) === dayOf(event.at) ? '' : h('li', { class: 'day' }, dayOf(event.at)), h('li', {}, h('span', { class: 'num soft' }, timeOf(event.at)), h('p', {}, HAPPENED[event.what](event.what === 'divided' ? event : event.stories)))]));
    paint(parts.history, [page.history, dayOf(now())], () => [h('header', {}, h('h2', {}, 'History')), upTo(`${o.id}/${id}/history`, page.history, 5, list)]);
  }
}
function writeEpic(o, e) {
  const key = `${o.id}/epic-${e ? e.id : 'new'}`;
  const later = o.stories.epics.filter((other) => other.state === 'later');
  const own = later.slice(0, later.findIndex((other) => other.by !== 'user') < 0 ? later.length : later.findIndex((other) => other.by !== 'user'));
  const kept = drafts.get(key);
  const was = kept ? JSON.parse(kept) : [e?.title || '', e?.about || '', String(own.at(-1)?.id || 0), e?.goal || '', e?.done_when || ''];
  const keep = () => drafts.set(key, JSON.stringify([title.value, about.value, after.value, goal.value, done.value]));
  const title = h('input', { type: 'text', placeholder: 'People can pay online', maxLength: 140, required: true, oninput: keep });
  const goal = h('textarea', { placeholder: 'Whoever finds a game can buy it at once', maxLength: 600, oninput: keep });
  const about = h('textarea', { class: 'long', placeholder: '## Why now\n\n## What there will be\n\n## What is decided\n\n## What is still to decide\n\n## What is not in it', maxLength: 12000, oninput: keep });
  const done = h('textarea', { placeholder: 'A card is charged once\nThe buyer gets a receipt', maxLength: 12000, oninput: keep });
  const after = h('select', { onchange: keep }, h('option', { value: '0' }, later.length ? 'Next, before the others' : 'Next'), later.map((other) => h('option', { value: String(other.id) }, `After “${other.title}”`)));
  [title.value, about.value, after.value, goal.value, done.value] = was.map((text) => text ?? '');
  if (after.selectedIndex < 0) after.value = '0';
  const said = () => ({ title: title.value, goal: goal.value, about: about.value, done_when: done.value });
  const optional = e ? '' : ' (optional)';
  const save = async (event) => {
    event.preventDefault();
    if (await (e ? change(o, 'edit epic', { id: e.id, ...said() }, 'Saved') : change(o, 'add epic', { ...said(), after: Number(after.value) }, 'Added'))) { drafts.delete(key); sheet.close(); }
  };
  openSheet(e ? 'Change the epic' : 'Add an epic', h('form', { class: 'stack say plain write', onsubmit: save }, h('label', { class: 'small soft' }, 'Title', title), h('label', { class: 'small soft' }, `Goal, in one sentence${optional}`, goal), h('label', { class: 'small soft' }, `All that there will be, without code${optional}`, about), h('label', { class: 'small soft' }, `Done when, one thing in each line${optional}`, done), !e && later.length ? h('label', { class: 'small soft' }, 'When it is built', after) : '',
    h('p', { class: 'soft small' }, e && e.state !== 'later' ? 'The stories that are planned from now on go by this.' : 'When its turn comes, an agent divides it into stories by what it says here. What you leave out is written for you.'), h('div', { class: 'acts' }, h('button', { class: 'btn main of-overseer' }, e ? 'Save' : 'Add epic'))));
  title.focus();
}
const nameOfStory = (o, s) => h('button', { class: 'name', title: 'Read it', 'data-k': `story-${s.id}`, onclick: () => readStory(o, s) }, inline(s.title));
// The whole row opens the story, around what else can be pressed in it
function opens(row, open) {
  row.classList.add('opens');
  row.addEventListener('click', (event) => { if (!event.target.closest('a, button')) open(); });
  return row;
}
// One that passed and that only the user can merge
const webOf = (s) => /^https?:/.test(s.pr?.url || '') && s.pr.url;
const openPull = (s) => (s.pr.number ? 'Open pull request' : 'Open a pull request');
const readyOf = (s) => `${s.why ? `${sentence(s.why)} ` : ''}${s.pr?.number ? 'It passed, and waits for you to merge it.' : `It passed, and is on the branch ${s.branch}.`}`;
const mergeActs = (o, s) => h('div', { class: 'acts' }, webOf(s) ? h('a', { class: 'btn', href: webOf(s), target: '_blank', rel: 'noreferrer', 'data-k': `pull-${s.id}` }, openPull(s)) : '',
  s.pr?.number ? '' : h('button', { class: 'btn', 'data-k': `merged-${s.id}`, onclick: async () => { if (await change(o, 'merged', { id: s.id }, 'Done') && sheet.open) sheet.close(); } }, 'It’s merged'));
const doneWhen = (s) => s.done_when.split('\n').filter(Boolean);
// What stands at the foot of a card: its number, its pull request, and who works or worked on it
function footOf(o, s, agents, ...more) {
  const pull = /^https?:/.test(s.pr?.url || '') && s.pr.number ? h('a', { href: s.pr.url, target: '_blank', rel: 'noreferrer', title: `Pull request ${s.pr.number}${s.status === 'done' ? ', merged' : ''}` }, icon(s.status === 'done' ? 'i-merge' : 'i-pull'), `PR ${s.pr.number}`) : '';
  return h('div', { class: 'foot' }, h('span', { class: 'num' }, `#${s.id}`), pull, more, s.by === 'user' ? h('span', {}, 'Yours') : '', s.tasks?.length ? h('span', { title: s.tasks.map((task) => task.title).join('\n') }, plural(s.tasks.length, 'task')) : '', s.comments ? h('span', { class: 'talked', title: plural(s.comments, 'comment') }, icon('i-note'), h('span', { class: 'num' }, String(s.comments))) : '', agents.length ? h('span', { class: 'by' }, agents.map(([agent, says]) => h('span', { title: says }, face(agent, { tiny: true })))) : '');
}
// Of a story in the list that an agent has worked on
const goesOn = (s) => (s.said ? 'It goes on with your answer' : 'It goes on where it stopped');
const builders = (s) => [...s.built_by.map((a) => [a, `Built by ${nameOf(a)}`]), ...s.reviewed_by.filter((a) => !s.built_by.includes(a)).map((a) => [a, `Reviewed by ${nameOf(a)}`])];
// Where a story that has begun is, and that in words
function goingOf(o, s) {
  const live = workOn(o, s);
  const at = inCi(o, s);
  const check = checkOf(o, s);
  if (at) return { mine: true, back: at.back, check: check?.is, since: !at.back && !at.pull && check?.since, waits: Boolean(at.back) || (at.pull && !o.stories.ci), step: !at.pull ? 'verify' : s.stage === 'merge' || !o.stories.ci ? 'merge' : 'ci',
    says: at.back ? `${at.back}. ${at.agent === false ? (o.stories.ci ? 'It goes to CI again' : 'Its checks run again') : 'An agent goes back to it'}${o.live.goal ? ` after “${o.live.goal}”` : ''}.` : at.of && o.stories.ci ? `In CI: ${checksOf(o, at)}` : checksOf(o, at) };
  if (o.live.hands && s.stage === 'later' && !aheadOf(o).length) return { mine: false, waits: true, step: 'verify', says: 'It is built. Its checks come next.' };
  const first = o.running && s.stage === 'later' && (aheadOf(o)[0]?.s || o.stories.stories.find((other) => other.status === 'doing' && other.id !== s.id));
  if (first) return { mine: false, waits: true, check: check?.is, step: check && check.is !== 'passed' ? 'verify' : o.stories.ci ? 'ci' : 'merge', says: `It is built. It goes next, once ${o.stories.merge === 'overseer' ? `“${first.title}” is merged` : `CI is through with “${first.title}”`}.` };
  const mine = o.running && live.story === s.id;
  if (mine && live.phase === 'waiting' && live.cause === 'review') return { mine, waits: true, step: 'review', says: HELD.review(live).join(' '), check: check?.is };
  const step = mine ? stepOf(o, live) : '';
  const who = nameOf(live.provider);
  const says = !mine ? 'It is not finished. The next run goes on with it.' : step === 'write' ? `${who} is building it` : step === 'review' ? `${who} is reviewing it${check ? `. ${check.says}` : ''}` : step === 'verify' ? 'The project’s checks are running' : step === 'ci' ? (live.detail ? `In CI: ${live.detail}` : 'CI is running') : step === 'merge' ? 'It is being merged'
    : live.phase === 'waiting' ? (live.cause === 'quota' ? 'It waits for quota.' : `It tries again at ${clock(live.until)}.`) : s.built_by.length ? '' : 'It begins now';
  return { mine, step, says, check: check?.is, since: step === 'verify' && check?.since };
}
function storyCard(o, s, tagged) {
  const live = workOn(o, s);
  const epic = tagged && epicOf(o, s.epic);
  const make = (agents, foot, ...rest) => h('li', { class: `item is-${s.column}` }, nameOfStory(o, s), epic ? tagOf(o, epic) : '', rest, footOf(o, s, agents, foot));
  const card = (...rest) => make(builders(s), '', ...rest);
  if (s.status === 'waiting') {
    const d = heldBy(o, s);
    const again = failed(o, s);
    return card(h('p', {}, inline(d.title)), h('div', { class: 'acts' }, h('button', { class: 'btn', 'data-k': `answer-${s.id}`, onclick: () => (again ? reply(o, s.id, '') : readStory(o, s)) }, again ? 'Try again' : 'Answer')));
  }
  if (s.status === 'ready') return card(h('p', {}, readyOf(s)), mergeActs(o, s));
  if (s.with) return card(h('p', {}, `Goes with “${s.with.title}”`));
  if (s.status === 'todo') return card(s.next || s.branch ? h('p', { class: 'flags' }, s.next ? chip('next', 'Next') : '', s.branch ? chip('working', 'Started') : '') : '', s.branch ? h('p', {}, goesOn(s)) : '', s.after.length ? h('p', {}, `After ${listed(s.after.map((title) => `“${title}”`))}`) : '');
  if (s.status === 'done') return make(builders(s), [h('span', { class: 'num' }, `${s.pr?.number ? 'Merged ' : ''}${clock(s.ended)}`), s.pr?.number || !s.sha ? '' : h('code', {}, s.sha.slice(0, 7))]);
  // It is being built, or was when the run ended
  const { mine, step, says, waits, check } = goingOf(o, s);
  const stages = stagesOf(o, o.stories.deliver === 'pr').filter(([, , on]) => on);
  const marks = marksOf(stages, { at: step, waits, check });
  const agent = !waits && (step === 'write' || step === 'review');
  return make(mine && agent ? [[live.provider, says]] : builders(s), '', mine ? h('ol', { class: 'bars', 'aria-label': 'How far it is' }, stages.map(([, label], i) => h('li', { class: marks[i], title: label, 'aria-current': marks[i] === 'at' && 'step' }, h('span', {}, label)))) : '',
    says ? h('p', { class: mine ? 'at-work' : '' }, says) : '');
}
// A plan that the user reads before anything of it is built
function toApprove(o) {
  const t = o.stories;
  const epic = epicOf(o, t.epic);
  const key = `${o.id}/changes`;
  const text = h('textarea', { placeholder: 'Ask for changes, or for another story', 'aria-label': 'What to change in the plan', 'data-k': 'plan-changes', maxLength: 4000, oninput: () => { drafts.set(key, text.value); show(); } });
  text.value = drafts.get(key) || '';
  const deaf = o.running && !o.live.talks;
  const always = drafts.get(`${o.id}/always`) ?? Boolean(o.live.always);
  // The run that made the plan may still be there, waiting for this
  const goOn = async (action, body, done) => {
    const sent = await act(async () => { await call('/api/stories', { project: o.id, action, ...body }); if (!o.running) await call('/api/start', { project: o.id, way: STORIES, deliver: t.deliver, merge: t.merge, always }); return true; }, done);
    if (sent) { drafts.delete(key); text.value = ''; }
  };
  const send = h('button', { class: 'btn', 'data-k': 'plan-send', disabled: deaf, onclick: () => goOn('change', { text: text.value }, 'An agent plans it again') }, icon('i-send'), 'Send changes');
  const approve = h('button', { class: 'btn main of-overseer', 'data-k': 'plan-approve', disabled: deaf, onclick: () => goOn('approve', {}, 'Approved') }, icon('i-ok'), o.running ? 'Approve' : 'Approve and start');
  const show = () => { send.disabled = deaf || !text.value.trim(); };
  show();
  return [h('header', {}, h('h2', {}, `${plural(t.proposed.length, 'story', 'stories')} to approve`), h('span', { class: 'soft small' }, t.is_new ? `Proposed by ${nameOf(t.planned_by)}${t.source ? ': the guide has nothing left' : ''}` : `Planned by ${nameOf(t.planned_by)}${t.source ? ` from ${t.source}` : ''}`)),
    epic ? tagOf(o, epic) : '', epic && t.is_new && (epic.goal || epic.about) ? h('div', { class: 'prose' }, epic.goal ? h('p', {}, inline(epic.goal)) : '', prose(epic.about)) : '',
    h('ol', {}, t.proposed.map((s, i) => opens(h('li', {}, h('span', { class: 'n' }, String(i + 1)), nameOfStory(o, s), h('span', { class: 'end' }, h('button', { class: 'btn', title: 'Change it', 'aria-label': `Change ${s.title}`, 'data-k': `edit-${s.id}`, onclick: () => writeStory(o, s) }, icon('i-edit')), h('button', { class: 'btn', title: 'Remove it', 'aria-label': `Remove ${s.title}`, 'data-k': `remove-${s.id}`, onclick: () => change(o, 'remove', { id: s.id }) }, icon('i-remove'))),
      doneWhen(s).length > 1 ? h('p', {}, `${plural(doneWhen(s).length, 'thing')} to be true when it is done`) : h('p', {}, `Done when: ${sentence(s.done_when)}`), s.after.length ? h('p', {}, `After ${s.after.length === 1 ? 'story' : 'stories'} ${listed(s.after.map(String))}`) : '', s.asks ? h('p', { class: 'tag' }, icon('i-warn'), ` Needs you: ${s.asks}`) : ''), () => readStory(o, s)))),
    t.changes ? h('p', { class: 'note calm' }, `Your changes go to the planner${o.running ? '' : ' when a run starts'}: ${t.changes}`) : '', h('div', { class: 'say plain' }, text, h('div', { class: 'acts' }, t.changes ? '' : approve, send))];
}
// All of a story: what it is about, when it is done, and what came of it
function readStory(o, s) {
  const proposed = o.stories.proposed.includes(s);
  const status = proposed ? 'proposed' : s.status;
  const after = proposed ? s.after.map((n) => o.stories.proposed[n - 1]?.title).filter(Boolean) : s.after;
  const d = status === 'waiting' && heldBy(o, s);
  const says = { proposed: 'Waits for your approval', waiting: 'Needs you', ready: 'Waits for you to merge it', doing: goingOf(o, s).says || 'Being built', todo: s.with ? 'Done together with another story' : after.length ? 'Waits for another story' : s.branch ? `Started. ${goesOn(s)}.` : s.next ? 'Next' : 'Can start now', idea: 'An idea, until you add it', done: `${s.pr?.number ? 'Merged' : 'Done'} ${clock(s.ended)}` }[status];
  const by = status === 'idea' ? '' : s.by === 'user' ? 'Written by you' : s.by ? `Written by ${nameOf(s.by)}` : '';
  const epic = proposed ? epicOf(o, o.stories.epic) : epicOf(o, s.epic);
  const lane = laneOf(proposed ? 'planned' : s.column || 'backlog');
  const facts = [['State', h('span', { class: `in-lane is-${lane[0]}` }, icon(`i-${lane[0]}`), h('span', {}, h('b', {}, lane[1]), h('span', { class: 'soft small' }, says)))], o.stories.epics.length > 0 && ['Epic', epic ? tagOf(o, epic) : 'None'], after.length && ['After', listed(after.map((title) => `“${title}”`))], s.with && ['Goes with', `“${s.with.title}”`], s.built_by?.length && ['Built by', names(s.built_by)], s.reviewed_by?.length && ['Reviewed by', names(s.reviewed_by)], s.pr?.number && ['Pull request', pullOf(s, `#${s.pr.number}`)], s.sha && ['Commit', h('code', {}, s.sha.slice(0, 7))], by && ['Written by', s.by === 'user' ? 'You' : nameOf(s.by)]].filter(Boolean);
  const known = (some) => (some.length ? h('dl', {}, some.map(([name, what]) => h('div', {}, h('dt', {}, name), h('dd', {}, what)))) : '');
  const mayChange = ['proposed', 'waiting', 'todo', 'idea'].includes(status);
  const task = (one) => h('li', { class: status === 'done' ? 'yes' : '' }, status === 'done' ? icon('i-ok') : h('i'), h('div', {}, h('b', {}, inline(one.title)), one.about ? h('div', { class: 'prose' }, prose(one.about)) : '', h('p', { class: 'soft small' }, one.by ? `Noticed by ${nameOf(one.by)}` : '', mayChange ? h('button', { class: 'btn bare', 'aria-label': `Take out: ${one.title}`, onclick: async () => { if (await change(o, 'take out', { id: s.id, title: one.title }, 'It is an idea again, in Backlog')) sheet.close(); } }, 'Take out') : '')));
  const goes = h('select', {}, h('option', { value: '0' }, OWN), o.stories.stories.filter((other) => ['todo', 'waiting'].includes(other.status)).map((other) => h('option', { value: String(other.id) }, `#${other.id} ${other.title}`)));
  goes.value = String(status === 'idea' && s.part_of ? s.part_of.id : 0);
  openSheet([h('span', { class: 'soft num' }, `#${s.id} `), inline(s.title)], h('div', { class: 'read' }, known(facts.slice(0, 2)), h('div', { class: 'says' },
    status === 'idea' && s.why ? h('p', {}, sentence(s.why)) : '',
    d ? h('div', { class: 'note asks' }, h('h3', {}, icon('i-hold'), h('span', {}, inline(d.title))), question(o, d, true)) : '',
    status === 'ready' ? h('div', { class: 'note asks' }, h('p', {}, readyOf(s)), mergeActs(o, s)) : '',
    proposed && s.asks ? h('div', { class: 'note' }, h('p', {}, s.asks), s.options.length ? h('ul', {}, s.options.map((option) => h('li', option.id === s.recommended ? { class: 'best', title: 'Recommended' } : {}, option.text))) : '') : '',
    s.about ? h('div', { class: 'prose' }, prose(s.about)) : h('p', { class: 'soft' }, 'It has no description.'),
    s.tasks?.length ? [h('h3', {}, 'Tasks'), h('ul', { class: 'checks tasks' }, s.tasks.map(task))] : '',
    status === 'idea' && !doneWhen(s).length ? '' : [h('h3', {}, 'Done when'), doneWhen(s).length ? checks(doneWhen(s).map((line) => [line, status === 'done'])) : h('p', { class: 'soft' }, 'The agent that builds it decides that first.')],
    s.answers?.length ? [h('h3', {}, 'What you said'), h('ul', { class: 'answers' }, s.answers.map((a) => h('li', {}, a.asked === s.title ? '' : h('p', { class: 'soft small' }, inline(a.asked)), h('div', { class: 'prose' }, prose(a.answer)))))] : '',
    status === 'idea' ? h('form', { class: 'say plain into', onsubmit: async (event) => { event.preventDefault(); if (await take(o, s, Number(goes.value))) sheet.close(); } }, h('label', { class: 'small soft' }, 'Where it goes', goes), h('button', { class: 'btn main of-overseer' }, icon('i-plus'), 'Add')) : '',
    mayChange ? h('div', { class: 'acts' }, h('button', { class: 'btn', onclick: () => writeStory(o, s) }, icon('i-edit'), 'Edit'), h('button', { class: 'btn stop', onclick: async () => { if (await change(o, 'remove', { id: s.id }, 'Removed')) sheet.close(); } }, 'Remove')) : '', status === 'proposed' || status === 'idea' ? '' : commentsOf(o, s)), known(facts.slice(2))));
  if (status !== 'proposed' && status !== 'idea') askComments().then(() => drawComments(o), () => {});
}
// --- What is said about a story, at the end of its window: by the user, by the agents that reviewed it, and by those that
// built another one. It goes on while the window is open.
let reading = null; // whose comments the window shows
const askComments = (ask = call) => { const it = reading; return ask(query('/api/comments', { project: it.project, id: it.id })).then((got) => { it.said = got.comments; }); };
const storyNow = (o, id) => [...o.stories.stories, ...o.stories.past, ...(data.epic?.stories || [])].find((s) => s.id === id);
function commentsOf(o, s) {
  const key = `${o.id}/comment-${s.id}`;
  const ready = () => { send.disabled = tooOld(data.overview || o) || !box.value.trim(); };
  const box = h('textarea', { rows: 1, placeholder: 'Write a comment', 'aria-label': `Comment on “${s.title}”`, 'aria-describedby': 'comment-help', 'data-k': 'comment', maxLength: 4000, oninput: () => { drafts.set(key, box.value); ready(); } });
  const say = async () => {
    const text = box.value;
    if (!text.trim() || send.disabled) return;
    send.disabled = true;
    if (await change(o, 'comment', { id: s.id, text })) { drafts.delete(key); box.value = ''; }
    ready();
  };
  const send = h('button', { class: 'btn', title: touch.matches ? '' : 'Ctrl or ⌘ + Enter', 'data-k': 'comment-send', onclick: say }, icon('i-send'), 'Comment');
  box.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.isComposing && (e.metaKey || e.ctrlKey)) { e.preventDefault(); say(); } });
  box.value = drafts.get(key) || '';
  ready();
  reading = { project: o.id, id: s.id, story: s, key, said: null, list: h('div', { class: 'comments' }), help: h('span', { class: 'small soft', id: 'comment-help' }), box, ready };
  return [reading.list, h('div', { class: 'say plain' }, box, h('div', { class: 'row' }, reading.help, send))];
}
// Whether the agent that works now is on this story, and takes in what is written while it works
const listensTo = (o, s) => turnsOf(o).find((w) => w.story === s.id && w.listens)?.provider || '';
// A run that began before there were comments would lose them
const tooOld = (o) => o.running && !o.live.comments;
function whoReads(o, s) {
  if (tooOld(o)) return 'The run that goes on here began with an older Overseer, which has no comments. Write it when a run begins with this one.';
  const agent = listensTo(o, s);
  if (s.status === 'done') return 'It is done, so a comment only stays here. To have something changed, add a story.';
  if (s.status === 'ready') return 'It is ready to merge. An agent goes back to it when you comment.';
  if (s.status === 'waiting') return failed(o, s) ? 'An agent tries it again when you comment.' : 'It waits for your answer. An agent reads this with it.';
  if (agent) return `${nameOf(agent)} reads it as soon as its command ends.`;
  if (o.running && workOn(o, s).story === s.id) return 'An agent reads it in the next step, before the story is delivered.';
  const at = inCi(o, s);
  if (at) return `${!at.pull ? 'Its checks are not over' : o.stories.ci ? 'It is in CI' : 'Its pull request is open'}. An agent goes back to it with your comment before it is merged, after the story that is built now.`;
  return s.status === 'doing' || s.branch ? 'The agent that goes on with it reads it first.' : 'The agent that builds it reads it before it begins.';
}
function drawComments(o) {
  if (!reading || reading.project !== o.id || !reading.said) return;
  const s = storyNow(o, reading.id) || reading.story, { said } = reading;
  const canChange = (c) => c.by === 'user' && !(c.state === 'handed' && o.running) && !(c.state === 'read' && c.reader);
  for (const c of said) {
    if (!edits.has(c.id) || canChange(c)) continue;
    // It was read while it was being changed: what was written goes to the field for a new one
    const text = edits.get(c.id);
    edits.delete(c.id);
    if (!text.trim() || text.trim() === c.text) continue;
    if (!reading.box.value.trim()) { reading.box.value = text; drafts.set(reading.key, text); reading.ready(); }
    toast(`${nameOf(c.reader || workOn(o, s).provider)} read it before you saved. ${reading.box.value === text ? 'Your new text is in the field for a new comment.' : `This was your new text: ${text}`}`);
  }
  reading.help.textContent = whoReads(o, s);
  reading.ready();
  const count = said.length + said.filter((c) => c.reply).length;
  const agent = listensTo(o, s), from = (c) => { const other = storyNow(o, c.from.id); return ['left this while it built ', other ? h('button', { class: 'name', 'data-k': `from-${c.id}`, onclick: () => readStory(o, other) }, inline(c.from.title)) : `“${c.from.title}”`]; };
  const line = (who, what, at, ...rest) => h('li', { class: 'comment' }, who ? face(who, { tiny: true }) : h('span', { class: 'you', 'aria-hidden': 'true' }, 'You'), h('div', {}, h('p', { class: 'whose' }, h('b', {}, who ? nameOf(who) : 'You'), h('span', { class: 'soft small' }, what, what ? ' · ' : '', h('span', { class: 'num' }, clock(at)))), rest));
  const finding = (f, i) => h('li', {}, h('span', { class: 'num soft' }, String(i + 1)), h('div', {}, h('p', {}, inline(f.text)), f.did ? h('p', { class: `small outcome is-${f.did}` }, icon(f.did === 'fixed' ? 'i-ok' : 'i-minus'), h('span', {}, h('b', {}, f.did === 'fixed' ? 'Fixed.' : 'Not changed.'), ' ', inline(f.said))) : ''));
  const stand = (c) => {
    if (c.reply) return '';
    if (c.state === 'read') return c.reader ? standing({ state: 'answered' }, ['i-done', `${nameOf(c.reader)} read it ${c.meanwhile ? 'while it worked' : 'before it began'}`]) : '';
    if (s.status === 'done') return standing({ state: 'dropped' }, ['i-warn', 'The story was done before an agent read it']);
    return standing(c, ['i-clock', agent && (c.state === 'handed' || now() - c.at < 8) ? `${nameOf(agent)} reads it as soon as its command ends` : 'Not read yet']);
  };
  const button = (c, action, sign, label, onclick) => h('button', { class: 'btn bare', 'data-k': `message-${action}-${c.id}`, onclick }, icon(sign), label);
  const mine = (c) => (edits.has(c.id) ? rewrite(o, c, (text) => change(o, 'edit comment', { id: s.id, comment: c.id, text }, 'Saved')) : [h('p', { class: 'words' }, c.text), stand(c), canChange(c) ? h('div', { class: 'acts' }, button(c, 'edit', 'i-edit', 'Edit', () => { edits.set(c.id, c.text); draw(); document.querySelector(`[data-k="message-text-${c.id}"]`)?.focus(); }), button(c, 'remove', 'i-remove', 'Remove', () => change(o, 'remove comment', { id: s.id, comment: c.id }, 'Removed. No agent gets it.'))) : '']);
  paint(reading.list, [said, s.status, agent, o.running, said.map((c) => [edits.has(c.id), c.state === 'waits' && now() - c.at < 8, c.from && Boolean(storyNow(o, c.from.id))]), dayOf(now())], () => [h('h3', {}, 'Comments', count ? h('span', { class: 'num soft' }, String(count)) : ''), count ? h('ul', {}, said.map((c) => [
    c.by === 'user' ? line('', '', c.at, mine(c)) : line(c.by, c.kind === 'review' ? 'reviewed it and sent it back' : c.kind === 'look' ? LOOKED[c.choice] || LOOKED.go_on : c.from ? from(c) : 'left a note', c.at, c.text ? h('div', { class: 'prose' }, prose(c.text)) : '', c.how ? h('div', { class: 'prose' }, prose(c.how)) : '', c.later.map((title) => h('p', { class: 'small' }, 'Now an idea of its own: ', h('b', {}, inline(title)))), c.found.length ? h('ol', { class: 'findings' }, c.found.map(finding)) : ''),
    c.reply ? line(c.reader, 'answered you', c.replied, h('div', { class: 'prose' }, prose(c.reply))) : '',
  ])) : '']);
}
function writeStory(o, s, into) {
  const key = `${o.id}/story-${s ? s.id : 'new'}`;
  const kept = drafts.get(key);
  const { epics, epic: current, proposed } = o.stories;
  // A story of a plan stays with it, and an idea is of the epic that it came up in
  const places = epics.length && !proposed.includes(s) && s?.status !== 'idea' ? epics.filter((e) => e.state !== 'done' || e.id === current || e.id === s?.epic) : [];
  const usual = s ? s.epic || 0 : into ?? (epics.find((e) => e.id === current && e.state !== 'done')?.id || 0);
  const was = kept ? JSON.parse(kept) : [s?.title || '', s?.about || '', s?.done_when || '', String(usual)];
  if (!s && into !== undefined) was[3] = String(into);
  const keep = () => drafts.set(key, JSON.stringify([title.value, about.value, done.value, epic.value]));
  const where = h('p', { class: 'soft small' });
  const tell = () => { const e = epics.find((other) => other.id === Number(epic.value)); where.textContent = e?.state === 'later' ? `It is built when the turn of “${e.title}” comes.` : s ? '' : 'It goes before the stories that the agents planned.'; };
  const epic = h('select', { onchange: () => { keep(); tell(); } }, places.map((e) => h('option', { value: String(e.id) }, `${e.title}${e.id === current ? ' (now)' : ''}`)), h('option', { value: '0' }, 'None'));
  const title = h('input', { type: 'text', placeholder: 'Search the catalog by name', maxLength: 140, required: true, oninput: keep });
  const about = h('textarea', { class: 'long', placeholder: 'Why it is worth doing, what there will be, and what is not part of it', maxLength: 4000, oninput: keep });
  const done = h('textarea', { placeholder: 'Typing part of a name shows the games that have it', maxLength: 6000, oninput: keep });
  [title.value, about.value, done.value, epic.value] = was;
  if (epic.selectedIndex < 0) epic.value = String(usual);
  tell();
  const to = places.length ? { epic: Number(epic.value) } : {};
  epic.addEventListener('change', () => { to.epic = Number(epic.value); });
  const close = () => { drafts.delete(key); sheet.close(); };
  const save = async (event) => {
    event.preventDefault();
    if (await (s ? change(o, 'edit', { id: s.id, title: title.value, about: about.value, done_when: done.value, ...to }, 'Saved') : change(o, 'add', { text: title.value, about: about.value, done_when: done.value, ...to }, 'Added'))) close();
  };
  const drop = async () => { if (await change(o, 'remove', { id: s.id }, 'Removed')) close(); };
  openSheet(s ? 'Change the story' : 'Add a story', h('form', { class: 'stack say plain write', onsubmit: save }, h('label', { class: 'small soft' }, 'Title', title), h('label', { class: 'small soft' }, 'Description', s ? '' : ' (optional)', about), h('label', { class: 'small soft' }, 'Done when, one thing in each line', s ? '' : ' (optional)', done),
    places.length ? h('label', { class: 'small soft' }, 'Epic', epic) : '', where, h('div', { class: 'acts' }, s ? h('button', { class: 'btn stop', type: 'button', onclick: drop }, 'Remove') : '', h('button', { class: 'btn main of-overseer' }, s ? 'Save' : 'Add story'))));
  title.focus();
}
const reply = (o, id, text, option = '', d = {}) => act(() => call('/api/stories', { project: o.id, action: 'reply', id, text, option, question: d.more === undefined ? '' : d.question }).then((r) => settle(o, { ...d, story: id }, text || option, r)), d.more ? 'Saved. The story has another question for you' : o.running ? 'It goes on' : 'The next run goes on with it');
// An answer counts from the moment it is saved. What the panel was asked before that may still have the question, so it is
// taken out here, until a reply comes that was asked for after it.
const settled = new Set();
function settle(o, d, said, reply) {
  settled.add({ at: Date.now(), project: o.id, d, said });
  if (data.overview) withoutSettled(data.overview, 0);
  draw();
  return reply;
}
function withoutSettled(o, asked) {
  for (const one of settled) {
    const { at, project, d, said } = one;
    if (asked > at) { settled.delete(one); continue; }
    if (project !== o.id) continue;
    const loose = o.decisions.find((each) => !d.story && String(each.id) === String(d.id));
    if (loose) loose.answer ||= said;
    for (const s of o.stories.stories.filter((each) => each.status === 'waiting' && (each.id === d.story || loose && each.decisions.includes(String(d.id))))) {
      s.questions = d.more === undefined ? [] : s.questions.filter((q) => q.question !== d.question);
      if (!s.questions.length && !askedIn(o, s)) { Object.assign(s, { status: 'todo', column: 'todo', why: '' }); o.stories.needs -= 1; }
    }
  }
  return o;
}
// Whether it is there only because something went wrong, with nothing to answer
const failed = (o, s) => s.status === 'waiting' && Boolean(heldBy(o, s).retry) && !/\?$/.test(s.why || '');
// What a story on hold asks, whatever it comes from: a decision, a question of its plan, or something that did not work
function heldBy(o, s) {
  const d = askedIn(o, s);
  if (d) return d;
  const retry = !s.options.length && s.began > 0;
  return { ...s, id: `story-${s.id}`, story: s.id, title: sentence(s.why), context: '', why: '', question: s.why, retry, recommended: retry ? null : s.recommended, options: retry ? [{ id: '', text: 'Try again as it is' }] : s.options };
}
// One of a few. The arrows go from one to the next, as in any group of radio buttons.
function choice(label, cls, options, value, pick) {
  const turn = (event) => {
    const way = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
    if (!way) return;
    event.preventDefault();
    const [next] = options[(options.findIndex(([key]) => key === value) + way + options.length) % options.length];
    pick(next);
    document.querySelector(`[data-k="${cls}-${next}"]`)?.focus();
  };
  return h('div', { class: cls, role: 'radiogroup', 'aria-label': label, onkeydown: turn }, options.map(([key, name, about]) => h('button', { role: 'radio', 'aria-checked': String(key === value), tabindex: key === value ? '0' : '-1', 'data-k': `${cls}-${key}`, onclick: () => pick(key) }, about ? [h('i'), h('b', {}, name), h('span', { class: 'soft small' }, about)] : name)));
}

// --- The agents: what each one is at, how much it has left, and what it may do
const chooseTeam = (o, body, done) => act(() => call('/api/team', { project: o.id, ...body }), done);
const aliveIn = (o) => o.agents.filter((a) => !a.plan).map((a) => a.name);
const isAlone = (o, name) => aliveIn(o).every((n) => Object.values(o.team.jobs[n]).every((takes) => takes === (n === name)));
function turnReview(o) {
  const t = o.team;
  const warning = t.verify ? 'Commits will be pushed when the checks pass, with no agent reading them first.' : 'Commits will be pushed right away: this project has no checks either.';
  if (t.review && t.push && !confirm(`Turn cross-review off? ${warning}`)) return;
  chooseTeam(o, { review: !t.review }, t.review ? 'Cross-review is off' : 'Cross-review is on');
}
// What it is at in a word, and on what, or what it waits for
function saysOf(o, a) {
  const turn = turnBy(o, a.name), story = turn && storyNow(o, turn.story);
  if (a.state === 'gone') return [GONE[look].sign, `${look === 'pro' ? '' : `${GONE[look].words(a.name)} `}${obituary(a)}`];
  if (a.state === 'working') return [DOING[a.role] || 'Working', story ? inline(story.title) : ''];
  if (a.state === 'resting') return ['At its limit', a.quota.back_at ? `Back at ${clock(a.quota.back_at)}` : ''];
  if (a.login) return ['Needs a login', 'It gets no work until then'];
  return [a.state === 'away' ? 'Not available' : a.state === 'left_out' ? 'Not in use' : waitsFor(o, a) ? 'Waiting' : 'Ready', a.state === 'ready' && !a.next && !a.no_builds_until && !waitsFor(o, a) ? '' : idleOf(o, a)];
}
function agentCard(o, a) {
  const t = o.team, [state, about] = saysOf(o, a);
  const job = (key, label, off) => h('button', { class: `job-switch of-overseer${key === 'build' && a.no_builds_until ? ' waits' : ''}`, role: 'switch', 'aria-checked': String(t.jobs[a.name][key]), 'aria-label': `${nameOf(a.name)} ${label.toLowerCase()}`, disabled: off, title: off ? 'Cross-review is off' : '', 'data-k': `${a.name}-${key}`, onclick: () => chooseTeam(o, { jobs: { [a.name]: { [key]: !t.jobs[a.name][key] } } }) }, h('i'), label);
  return [h('header', {}, mascot(a.name, { role: a.state === 'working' ? a.role : '', state: stateOf(a.state, a.login) }), h('div', { class: 'txt' }, h('h2', {}, h('a', { href: link(o.id, a.name), 'data-k': `${a.name}-open` }, nameOf(a.name))), h('p', { class: `at is-${a.state}` }, state), about ? h('p', { class: 'soft' }, about) : '')),
    a.state === 'gone' ? revive(o, a) : a.login ? loginOf(o, a) : h('div', { class: 'lims' }, limitRows(a.quota, o.limits),
      a.resets?.count ? h('a', { class: 'small', href: link(o.id, a.name), 'data-k': `${a.name}-free` }, `${resetsOf(a.resets)}${a.resets.ends[0] ? `, ${a.resets.count === 1 ? 'until' : 'the first until'} ${clock(a.resets.ends[0])}` : ''}`) : '',
      a.no_builds_until && t.jobs[a.name].build ? h('p', { class: 'small warns', title: `A story usually takes more than ${nameOf(a.name)} has left. Your choice stays: it writes again after the reset, or if nobody else can.` }, `Writes again at ${clock(a.no_builds_until)}`) : ''),
    a.state === 'gone' ? '' : h('footer', {}, job('build', 'Writes'), job('review', 'Reviews', !t.review))];
}
function drawTeam(o) {
  const t = o.team, old = o.running && !o.live.talks;
  paint(parts.top, [o.id, t.review, t.fixed], () => [h('div', { class: 'what' }, h('h1', {}, 'Agents'), h('p', { class: 'soft' }, 'Who works on this project, and how much each has left')),
    h('button', { class: 'job-switch of-overseer', role: 'switch', 'aria-checked': String(t.review), disabled: t.fixed, title: t.fixed ? 'This run was started with --no-review' : 'Another agent reads what one wrote before it goes on', 'data-k': 'cross-review', onclick: () => turnReview(o) }, h('i'), 'Cross-review')]);
  paintList(parts.list, o.agents.map((a) => [a.name, `card agent ${ownOf(a.name)} is-${a.state}`, [o.id, a, t.jobs[a.name], t.review, o.limits, o.live.phase, turnBy(o, a.name)?.story, look, Math.floor(now() / 60)], () => agentCard(o, a)]));
  paint(parts.foot, [o.id, t.fixed, old, t.chosen], () => (t.fixed || old || t.chosen ? h('p', { class: 'soft small' }, t.fixed ? 'This run was started with --no-review, so cross-review stays off until the next one. ' : old ? 'What you change here applies after you start Overseer again. ' : '', t.chosen ? h('button', { class: 'text-button', 'data-k': 'team-reset', onclick: () => chooseTeam(o, { reset: true }, 'The agents are as in overseer.json') }, 'Reset to overseer.json') : '') : ''));
}
// How much of each window is used, where even use would be by now, and when it ends. Only what is out of the usual gets words.
function limitRows(quota, limits) {
  const all = WINDOWS.filter(([key]) => quota[key]);
  if (!all.length) return h('p', { class: 'soft small' }, quota.free ? 'Its model is free, so it has no limit of 5 hours or week' : quota.untold ? (quota.status === 'cooldown' ? 'Its plan is used up' : 'It does not tell what its plan has left. Once that is used up, the others take over') : quota.status === 'no_data' ? 'What it has left is not known yet' : quota.reason || 'What it has left is not known');
  return all.map(([key, name], i) => {
    const w = quota[key], limit = limits[key], full = w.used >= limit, even = evenness(w, limit);
    const ends = !full && w.pace?.limit_at, step = ends && ends - now() < 12 * 3600 ? 300 : 3600;
    const note = full ? h('span', { class: 'warns' }, w.used >= 100 ? 'Used up' : `At its limit of ${limit}%`) : ends ? h('span', { class: 'bad' }, `Runs out at about ${clock(Math.round(ends / step) * step)}`) : quota.stale && !i ? h('span', { title: 'Last read a while ago. The next turn reads it again.' }, 'May be out of date') : '';
    return h('div', { class: 'lim', title: [`At ${limit}% it gets no more work.`, even?.title, w.pace && `Lately it used ${w.pace.per_hour.toFixed(w.pace.per_hour < 1 ? 2 : 1)}% per hour, and this changes with the work.`].filter(Boolean).join(' ') }, h('p', {}, h('span', {}, nameOfWindow(key, name, w)), h('b', { class: 'num' }, `${w.used.toFixed(0)}%`)),
      barOf(w.used, full ? 'full' : '', even ? h('s', { class: even.over ? 'over' : '', vars: { left: `${Math.min(100, w.even)}%` } }) : ''), h('p', { class: 'soft small num' }, h('span', {}, `${w.resets_at * 1000 > Date.now() ? 'Resets' : 'Renewed'} ${clock(w.resets_at)}`), note));
  });
}
// Where the use would be by now if it were spent evenly, up to the limit at the reset
function evenness(w, limit) {
  if (w.even == null || w.used >= limit) return null;
  const gap = Math.round(w.used - w.even);
  return { over: gap > 2, title: `Spent evenly, to reach ${limit}% at the reset, it would be at ${Math.round(w.even)}% now: ${Math.abs(gap) <= 2 ? 'it is on pace' : gap > 0 ? `${gap}% too much` : `${-gap}% in reserve`}.` };
}
// --- The settings: what is chosen once and then left alone. What changes while it runs is in the run settings.
const settingsOf = (title, about, ...rows) => h('section', {}, h('h2', {}, title), about ? h('p', { class: 'soft small' }, about) : '', h('div', { class: 'set-list' }, rows));
function deliveryRows(o) {
  const t = o.stories, runs = o.running, picked = t.checks === 'ci' && !t.ci ? 'here' : t.checks, fails = picked === 'copy' && t.copy_fails;
  const pick = (action) => (text) => change(o, action, { text });
  const locked = (node) => { if (runs) for (const button of node.querySelectorAll('button')) button.disabled = true; return node; };
  const checks = (text) => change(o, 'checks', { text }, runs ? 'It applies from the next checks on' : '');
  return [
    set('Deliver each story', '', locked(choice('Deliver each story', 'seg', [['main', `Straight to ${t.base || 'the branch'}`], ['pr', 'As a pull request']], t.deliver, pick('deliver')))),
    t.deliver === 'pr' ? set('Who merges it', 'Overseer merges what passed the checks and the review', locked(choice('Who merges it', 'seg', [['you', 'You'], ['overseer', 'Overseer']], t.merge, pick('merge')))) : '',
    t.deliver === 'pr' && t.checkable && (!runs || 'checks' in o.live) ? set('Where the checks run', {
      here: 'The agents wait while they run', copy: fails ? ['They failed in a copy and passed in the project, so they run in the project. ', h('button', { class: 'text-button', 'data-k': 'copy-again', onclick: () => checks('copy') }, 'Try a copy again')] : 'The agents go on meanwhile',
      ci: 'The agents go on, and a mistake shows up later' }[picked], choice('Where the checks run', 'seg', [['here', 'In the project'], !runs || 'place' in o.live ? ['copy', 'In a copy'] : '', t.ci ? ['ci', 'Only in CI'] : ''].filter(Boolean), picked, checks)) : '',
  ];
}
// What each computer has free. It is asked only while somebody looks, and written into the page without drawing the rows again
const ASK_AGAIN_MS = 15000;
const resources = new Map(); // by the name of the computer, and '' is this one
const free = (what, unit) => { const [left, all] = what.map((bytes) => bytes / unit); return `${left < 9.5 ? left.toFixed(1) : Math.round(left)} of ${Math.round(all)} GB`; };
const resourcesOf = (name) => h('div', { class: 'has', 'data-has': name });
function showResources() {
  for (const node of parts.list.querySelectorAll('.has')) {
    const { found, error } = resources.get(node.dataset.has) || {};
    const part = (what, value) => h('span', {}, h('span', { class: 'soft small' }, what), h('span', { class: 'num' }, value || '–'));
    paint(node, [found, error], () => (error ? h('p', { class: 'soft small' }, sentence(error[0].toUpperCase() + error.slice(1)))
      : [part('CPU in use', found?.cores && `${found.busy == null ? '' : `${found.busy}% of `}${found.cores} cores`), part('Memory free', found?.memory && free(found.memory, 2 ** 30)), part('Storage free', found?.disk && free(found.disk, 1e9))]));
  }
}
function askResources(o) {
  for (const name of document.hidden ? [] : ['', ...o.stories.computers.map((one) => one.name)]) {
    const had = resources.get(name) || {};
    if (Date.now() - (had.at || 0) < ASK_AGAIN_MS) continue;
    const keep = (what) => { resources.set(name, { at: Date.now(), ...what }); showResources(); };
    resources.set(name, { ...had, at: Infinity });
    call(query('/api/resources', { name })).then((found) => keep({ found }), ({ message }) => keep(message === 'gone' ? { found: had.found } : { error: message }));
  }
}
function drawSettings(o) {
  const { guide: g, stories: t } = o, names = linkList(o).filter((l) => l.sign !== 'i-repo').map((l) => l.name);
  const button = (key, words, press) => h('button', { class: 'btn', 'data-k': key, onclick: press }, words);
  paint(parts.top, [o.name], () => h('div', { class: 'what' }, h('h1', {}, 'Settings'), h('p', { class: 'soft' }, `Of ${o.name}, and of this browser`)));
  paint(parts.list, [o.id, o.running, 'checks' in o.live, 'place' in o.live, t.deliver, t.merge, t.checks, t.ci, t.base, t.checkable, t.copy_fails, t.computers, t.here, g, names, look, alerts.on, alerts.able, Boolean(install), data.version], () => [
    settingsOf('Stories', o.running ? 'How they are delivered can change once this run has ended.' : '', deliveryRows(o)),
    settingsOf('Project', '', set('Guide', !g.there ? 'It says what is done and what comes next. This project has none yet.' : [`${g.path}${g.configured ? '' : ', found by its name'}. `, isNew(o)], g.there ? button('guide-read', 'Read it', () => readGuide(o)) : g.path ? '' : button('guide-write', 'Write one', () => writeGuide(o))),
      set('Pages and links', names.length ? listed(names) : 'A gallery, the docs, the file in Figma', button('pages', names.length ? 'Change' : 'Add one', () => choosePages(o.id)))),
    settingsOf('Computers for the checks', 'They check stories while the agents work here, in every project of yours.', set(t.here, 'This one', resourcesOf('')), t.computers.map((one) => [computerRow(o, one), hoursRow(one)]), h('button', { class: 'text-button', 'data-k': 'computer-add', onclick: () => addComputer(o) }, icon('i-plus'), 'Add a computer')),
    settingsOf('This browser', '', set('Look', LOOKS[look].name, button('look', 'Change', showLooks)), set('Alerts', alerts.on ? 'On' : alerts.able ? 'A nudge when something needs you, also with this page closed' : 'Not with this address', button('alerts-of', alerts.on ? 'Change' : 'Set up', openAlerts)),
      install ? set('App', 'Its own icon and window, without the bars of the browser', button('install', 'Install', () => install.prompt())) : ''),
    h('p', { class: 'soft small' }, `Overseer ${data.version}`)]);
  showResources();
  askResources(o);
}
// The user may need that computer for something else on workdays
const HOURS = '08:00-20:00';
function hoursRow(one) {
  const { name, hours } = one;
  const choose = (what, done) => act(() => call('/api/computers', { action: 'hours', name, hours: what }), done);
  const [from, to] = hours.split('-');
  const at = (which, value) => h('input', { type: 'time', required: true, value, 'aria-label': `${name} is left alone ${which}`, 'data-k': `${name}-${which}`, onchange: (e) => { const what = which === 'from' ? `${e.target.value}-${to}` : `${from}-${e.target.value}`; if (e.target.value && what !== hours) choose(what, `${name} is left alone ${what.replace('-', ' to ')}`); } });
  return set(`Leave ${name} alone while you work`, hours ? ['Monday to Friday. The checks run on the others then.', h('span', { class: 'hours' }, at('from', from), 'to', at('to', to))] : 'For when you need it for something else',
    flip(`Leave ${name} alone while you work`, `${name}-hours`, Boolean(hours), () => choose(hours ? '' : HOURS, hours ? `Checks go to ${name} at any time` : `${name} is left alone ${HOURS.replace('-', ' to ')}`)), 'of-above');
}
function computerRow(o, one) {
  const ask = () => act(() => call('/api/computers', { action: 'ask', name: one.name }), `${one.name} answers`);
  const drop = () => { if (confirm(`Remove ${one.name}? The checks run on ${o.stories.here} then, in every project. Its folder .overseer-checks stays there.`)) act(() => call('/api/computers', { action: 'remove', name: one.name }), `${one.name} is off the list`); };
  return set(one.name, [h('span', { class: 'mono' }, one.address), one.kind ? `, ${one.kind}` : ''], h('div', { class: 'acts' }, h('button', { class: 'btn', 'data-k': `${one.name}-ask`, 'aria-label': `Test ${one.name}`, onclick: ask }, 'Test'), h('button', { class: 'btn bare', 'data-k': `${one.name}-drop`, title: 'Remove', 'aria-label': `Remove ${one.name}`, onclick: drop }, icon('i-remove'))), '', resourcesOf(one.name));
}

// --- All that happened, the last thing first: the turns, the commits and what the run said
const KINDS_OF_NEWS = [['', 'All'], ['turns', 'Turns'], ['commits', 'Commits'], ['run', 'Run']];
const TOLD_TWICE = ['i-agent', 'i-play', 'i-commit']; // a turn and a commit have a row of their own
const PASSING = /^Waiting for |^The checks of .* are not over/; // what comes next says how it ended
let only = '';
function happened(o) {
  const at = turnsOf(o).map((w) => w.log);
  const rows = [
    ...o.turns.map((t) => ({ kind: 'turns', at: t.began, key: t.log, build: () => [face(t.provider, { role: t.role, tiny: true }), h('div', { class: 'txt' }, h('a', { class: 'name', href: link(o.id, t.provider, 'story', t.log), 'data-k': t.log }, `${nameOf(t.provider)}, ${(ROLES[t.role] || t.role).toLowerCase()}`), h('p', { class: 'soft small' }, at.includes(t.log) ? 'Working on it' : inline(t.first || 'Stopped before answering')), t.verdict ? h('p', { class: `small ${t.verdict === 'APPROVED' ? 'plus' : 'minus'}` }, t.verdict === 'APPROVED' ? 'Approved' : 'Sent back') : '')] })),
    ...o.commits.map((c) => ({ kind: 'commits', at: c.at, key: c.sha, build: () => [signFor('i-commit'), h('div', { class: 'txt' }, h('button', { class: 'name', 'data-k': c.sha, onclick: () => showCommit(o, c) }, c.subject), c.waiting || c.pushed === false ? h('p', { class: 'soft small' }, c.waiting ? 'To review' : 'Not pushed') : '')] })),
    ...(o.live.events || []).map((e, n) => { const [text, sign] = plainly(e), address = /^(.+): (https?:\/\/\S+)$/.exec(text); return { kind: 'run', at: e.at, key: `${e.at}-${n}`, twice: TOLD_TWICE.includes(sign) || PASSING.test(text), build: () => [signFor(sign, e.kind === 'error' ? 'failed' : ''), h('div', { class: 'txt' }, address ? h('a', { class: 'name', href: address[2], target: '_blank', rel: 'noreferrer' }, address[1], outside()) : h('p', {}, text))] }; }),
  ];
  return rows.filter((r) => (only ? r.kind === only : !r.twice)).sort((a, b) => b.at - a.at);
}
function drawActivity(o) {
  paint(parts.top, [o.id, only], () => [h('div', { class: 'what' }, h('p', { class: 'crumb' }, h('a', { href: link(o.id), 'data-k': 'back' }, 'Overview')), h('h1', {}, 'Activity')), choice('What to show', 'seg', KINDS_OF_NEWS, only, (kind) => { only = kind; draw(); })]);
  lateEdits(o);
  parts.told.hidden = !o.messages.length || Boolean(only);
  paint(parts.told, [o.id, o.messages, whileTheyWait(o), opened.has('told'), [...edits.keys()]], () => [h('h2', {}, 'Your messages'), upTo('told', o.messages, 3, (some) => h('ul', { class: 'messages' }, some.map((m) => messageRow(o, m))))]);
  parts.fresh.hidden = !o.assets.length || Boolean(only);
  paint(parts.fresh, [o.assets], () => [h('h2', {}, 'New assets'), h('div', { class: 'strip', 'data-scroll': 'fresh' }, o.assets.map((a) => asset(o, a)))]);
  const rows = happened(o), key = `${o.id}/happened`;
  paint(parts.list, [o.id, only, rows, opened.has(key), look, new Date().toDateString()], () => {
    let day = '';
    return [rows.length ? '' : h('p', { class: 'soft' }, 'Nothing yet.'), h('ol', {}, some(rows, key, 40).map((r) => {
      const date = new Date(r.at * 1000), name = isToday(r.at) ? 'Today' : isToday(r.at + 86400) ? 'Yesterday' : date.toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long' });
      const head = name === day ? '' : h('li', { class: 'day' }, h('h2', {}, name));
      day = name;
      return [head, h('li', { class: 'way' }, r.build(), h('span', { class: 'num soft small' }, date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })))];
    })), more(rows, key, 40)];
  });
}
// What the agents reach through MCP. Each CLI is asked when the window is open, and does the rest itself: it has the list and
// the logins, and nothing of that is kept here.
const KNOWN_SERVICES = [['Figma', 'https://mcp.figma.com/mcp'], ['Linear', 'https://mcp.linear.app/mcp'], ['Notion', 'https://mcp.notion.com/mcp'], ['Sentry', 'https://mcp.sentry.dev/mcp'], ['Context7', 'https://mcp.context7.com/mcp']];
const LOGS_IN = ['claude', 'codex'];
const onThisComputer = ['127.0.0.1', 'localhost'].includes(location.hostname);
const links = { of: '', told: {}, logins: {}, at: 0 };
const askedOf = (o) => [...new Set(o.agents.filter((a) => !a.plan).map((a) => cliOf(a.name)))];
async function askService(o, name) {
  const came = await call(`/api/connections?project=${o.id}&agent=${name}`).catch((error) => ({ services: [], trouble: error.message === 'gone' ? 'The panel is closed.' : error.message }));
  if (links.of === o.id) { links.told[name] = came; draw(); }
}
// Asking starts the services, so it is done when somebody comes to look, and not again within a minute
function askServices(o, again) {
  if (links.of !== o.id) Object.assign(links, { of: o.id, told: {}, logins: {}, at: 0 });
  if (again) links.told = {};
  else if (Date.now() - links.at < 60000 && askedOf(o).every((name) => links.told[name])) return;
  links.at = Date.now();
  for (const name of askedOf(o)) askService(o, name);
}
const changeService = (o, name, action, service, body = {}) => call('/api/connections', { project: o.id, agent: name, action, name: service, ...body });
// One service has another name where a plugin or the account brought it. What the user added gives the name and the address.
function servicesOf(o) {
  const names = askedOf(o);
  const told = links.of === o.id ? links.told : {};
  const all = [...new Map(names.flatMap((name) => told[name]?.services || []).sort((a, b) => b.fixed - a.fixed).map((s) => [s.called.toLowerCase(), s])).values()].sort((a, b) => a.called.localeCompare(b.called));
  const has = (s) => names.flatMap((name) => { const mine = (told[name]?.services || []).filter((one) => one.called.toLowerCase() === s.called.toLowerCase()); return mine.length ? mine.map((one) => [name, one]) : [[name, undefined]]; });
  return { names, told, all, has, own: all.filter((s) => !s.fixed) };
}
function drawLinks(o) {
  const { names, told, all, has, own } = servicesOf(o);
  const waits = names.filter((name) => !told[name]);
  const card = (s) => h('section', { class: 'card service' }, h('h2', {}, s.called), h('p', { class: 'soft small mono' }, s.where), h('ul', {}, has(s).filter(([name, one]) => one || (told[name] && s.name !== 'codex_apps')).map(([name, one]) => serviceRow(o, name, s, one, has(s).filter(([, its]) => its).map(([n]) => n)))));
  paint(parts.top, [o.id, waits.length > 0], () => [h('div', { class: 'what' }, h('h1', {}, 'Connections'), h('p', {}, 'What the agents reach besides the project. Each has its own list and logins, and Overseer keeps none of them.')),
    h('div', { class: 'acts' }, h('button', { class: 'btn', 'data-k': 'service-again', disabled: waits.length > 0, onclick: () => { askServices(o, true); draw(); } }, icon('i-again'), 'Look again'), h('button', { class: 'btn main of-overseer', 'data-k': 'service-add', onclick: () => addService(o) }, icon('i-plus'), 'Connect a service'))]);
  paint(parts.list, [o.id, told, links.logins, names], () => [
    names.filter((name) => told[name]?.trouble).map((name) => h('p', { class: 'note', role: 'alert' }, `${nameOf(name)}: ${told[name].trouble}`)),
    waits.length ? h('p', { class: 'planning', role: 'status' }, icon('i-hourglass'), `Asking ${listed(waits.map(nameOf))}`) : '',
    own.length ? h('div', { class: 'cards' }, own.map(card)) : waits.length ? '' : h('section', { class: 'card' }, h('h2', {}, 'Nothing connected yet'), h('p', { class: 'soft' }, 'Connect a design tool, an issue tracker or the docs of a library, and the agents use it in their turns.')),
    all.length > own.length ? fold(`${o.id}/brought`, `Show ${all.length - own.length} more from accounts and plugins`, () => h('div', { class: 'cards' }, all.filter((s) => s.fixed).map(card))) : '',
  ]);
}
const HOW_IT_IS = { ready: ['i-ok', 'Ready'], login: ['i-key', 'Needs a login'], failed: ['i-warn', 'Does not answer'], off: ['i-off', 'Off'], asks: ['i-hold', 'Asks before each use'], there: ['i-ok', 'Added'] };
const broughtBy = (s) => (!s.fixed ? '' : s.name.startsWith('plugin:') ? ', from a plugin' : s.name.startsWith('claude.ai ') || s.name === 'codex_apps' ? ', from the account' : '');
function serviceRow(o, name, service, one, having) {
  const key = `${name}/${one ? one.name : service.called}`;
  const login = links.logins[key];
  const does = async (action, done) => { if (await act(() => changeService(o, name, action, one.name).then(() => true), done)) askService(o, name); };
  const [sign, word] = one ? HOW_IT_IS[one.state] : ['i-minus', 'Not connected'];
  const told = !one ? '' : one.state === 'failed' ? one.why : one.state === 'asks' ? 'Nobody can answer it in the middle of a run, so there it is refused.' : one.state === 'there' ? 'If it wants a login, open agy in this project, type /mcp, choose it and then Authenticate.' : one && !one.fixed && having.filter((n) => n === name).length > 1 ? 'It is here twice, so you can remove this one.' : '';
  const acts = [
    !one ? h('button', { class: 'btn', 'data-k': `${key}-add`, onclick: () => addService(o, service, [name], having) }, icon('i-plus'), 'Connect') : '',
    one && ['login', 'failed'].includes(one.state) && LOGS_IN.includes(name) && !login && /^https?:/.test(one.where) ? h('button', { class: `btn${one.state === 'login' ? ' main of-overseer' : ''}`, 'data-k': `${key}-login`, onclick: () => logInTo(o, name, one.name) }, icon('i-key'), 'Log in') : '',
    one?.state === 'asks' ? h('button', { class: 'btn', 'data-k': `${key}-allow`, onclick: () => does('allow', `${nameOf(name)} uses it without asking`) }, 'Allow') : '',
    one && !one.fixed ? h('button', { class: 'btn bare', 'data-k': `${key}-remove`, 'aria-label': `Remove ${service.called} from ${nameOf(name)}`, title: 'Remove', onclick: () => { if (confirm(`Remove ${service.called} from ${nameOf(name)}?${name === 'claude' ? '' : ` It goes from every project of ${accountOf(o.agents.find((a) => a.name === name))}.`}`)) does('remove', `${nameOf(name)} does not have it any more`); } }, icon('i-remove')) : '',
  ];
  return h('li', { class: ownOf(name) }, face(name, { tiny: true }), h('div', {}, h('b', {}, nameOf(name)), h('p', { class: `small how is-${one ? one.state : 'none'}` }, icon(sign), h('span', {}, word, one?.tools != null ? `, ${plural(one.tools, 'tool')}` : '', one ? broughtBy(one) : '')), told ? h('p', { class: 'small soft' }, told) : ''), h('div', { class: 'acts' }, acts), login ? loginSteps(o, name, one.name, login) : '');
}
// The login is on a page of the service. After it, the browser goes to an address of this computer, where the CLI waits.
function loginSteps(o, name, service, login) {
  const stop = h('button', { class: 'btn bare', onclick: () => { delete links.logins[`${name}/${service}`]; draw(); changeService(o, name, 'cancel', service).catch(() => 0); } }, 'Cancel');
  if (login.state === 'failed') return h('div', { class: 'login' }, h('p', { class: 'note', role: 'alert' }, `It did not work: ${login.why}`), h('div', { class: 'acts' }, h('button', { class: 'btn', onclick: () => logInTo(o, name, service) }, icon('i-again'), 'Try again'), stop));
  if (!login.link) return h('div', { class: 'login' }, h('p', { class: 'planning', role: 'status' }, icon('i-hourglass'), `${nameOf(name)} is asking for the login page`), stop);
  const address = h('input', { type: 'url', placeholder: 'http://localhost…', 'aria-label': 'Address of the last page', autocomplete: 'off', 'data-k': `${name}-${service}-address` });
  const bring = (event) => { event.preventDefault(); act(() => changeService(o, name, 'address', service, { address: address.value }).then(() => true)); };
  const elsewhere = h('form', { class: 'say plain', onsubmit: bring }, h('label', { class: 'small soft' }, 'The page after it opens only on the computer of Overseer. If your browser says that it cannot open it, copy its address and paste it here.', address), h('button', { class: 'btn' }, 'Done'));
  return h('div', { class: 'login' }, h('p', { class: 'small' }, `Log in as the account that ${nameOf(name)} should use here. This page sees by itself when it is done.`), h('div', { class: 'acts' }, h('a', { class: 'btn main of-overseer', href: login.link, target: '_blank', rel: 'noopener noreferrer', 'data-k': `${name}-${service}-page` }, 'Open the login page', icon('i-out')), stop),
    onThisComputer ? h('details', {}, h('summary', {}, 'The last page did not open?'), elsewhere) : elsewhere);
}
async function logInTo(o, name, service) {
  const key = `${name}/${service}`;
  const mine = links.logins[key] = { state: 'starting', link: '' };
  draw();
  try {
    await changeService(o, name, 'login', service);
    while (links.logins[key] === mine && !['done', 'failed'].includes(mine.state)) {
      await new Promise((then) => setTimeout(then, mine.link ? 1500 : 400));
      Object.assign(mine, await call(`/api/connections?project=${o.id}&agent=${name}&login=${encodeURIComponent(service)}`));
      draw();
    }
  } catch (error) { Object.assign(mine, { state: 'failed', why: error.message }); }
  if (links.logins[key] !== mine) return;
  if (mine.state === 'done') { delete links.logins[key]; toast(`${nameOf(name)} is logged in to ${service}`); await askService(o, name); }
  draw();
}
function addService(o, service, only, having = []) {
  const names = askedOf(o);
  const where = h('input', { value: service?.where || '', placeholder: 'https://mcp.example.com/mcp', 'aria-label': 'Address or command', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false', required: true, maxLength: 2000 });
  const name = h('input', { value: service?.called || '', placeholder: 'From its address', 'aria-label': 'Name', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false', maxLength: 40 });
  const keys = h('textarea', { placeholder: 'Authorization: Bearer …', 'aria-label': 'Keys', autocomplete: 'off', spellcheck: 'false' });
  const who = names.map((n) => [n, h('input', { type: 'checkbox', checked: having.includes(n) ? false : !only || only.includes(n), disabled: having.includes(n) })]);
  const trouble = h('div', { role: 'alert' });
  const says = (words) => trouble.replaceChildren(...(words ? [h('p', { class: 'note' }, inline(words))] : []));
  const go = h('button', { class: 'btn main of-overseer' }, icon('i-plus'), 'Connect');
  const save = async (event) => {
    event.preventDefault();
    const chosen = who.filter(([, box]) => box.checked).map(([n]) => n);
    if (!chosen.length) { says('Choose at least one agent.'); return; }
    says('');
    go.disabled = true;
    const came = await Promise.all(chosen.map((n) => changeService(o, n, 'add', name.value.trim(), { where: where.value, keys: keys.value }).then(() => '', (error) => (error.message === 'gone' ? 'the panel is closed' : error.message))));
    // What stops all of them is said once
    const troubles = [...new Set(came.filter(Boolean))].map((words) => { const who = chosen.filter((_, i) => came[i] === words); return sentence(who.length === chosen.length ? words.charAt(0).toUpperCase() + words.slice(1) : `${listed(who.map(nameOf))}: ${words}`); }).join(' ');
    if (came.every(Boolean)) { says(troubles); go.disabled = false; return; }
    if (troubles) toast(troubles, true);
    const went = chosen.filter((_, i) => !came[i]);
    sheet.close();
    toast(`Connected to ${listed(went.map(nameOf))}`);
    for (const n of went) askService(o, n);
  };
  openSheet('Connect a service', h('form', { class: 'stack say plain write', onsubmit: save },
    service ? '' : h('div', { class: 'known' }, h('span', { class: 'small soft' }, 'Often used'), h('div', { class: 'acts' }, KNOWN_SERVICES.map(([label, address]) => h('button', { class: 'btn', type: 'button', onclick: () => { where.value = address; name.value = label.toLowerCase(); } }, label)))),
    h('label', { class: 'small soft' }, 'Its address, or the command that starts it', where), h('label', { class: 'small soft' }, 'Name (optional)', name),
    h('fieldset', {}, h('legend', { class: 'small soft' }, 'Who gets it'), who.map(([n, box]) => h('label', { class: ownOf(n) }, box, face(n, { tiny: true }), h('span', {}, h('b', {}, nameOf(n)), h('span', { class: 'small soft' }, having.includes(n) ? 'Has it already' : n === 'claude' ? 'In this project only' : `In every project of ${accountOf(o.agents.find((a) => a.name === n))}`))))),
    h('details', {}, h('summary', {}, 'It needs a key, not a login'), h('label', { class: 'small soft' }, 'One in each line: a header for an address, or a variable for a command. It goes to the CLI of the agent, which keeps it in its own settings.', keys)),
    trouble, h('div', { class: 'acts' }, go, h('button', { class: 'btn bare', type: 'button', onclick: () => sheet.close() }, 'Cancel'))));
  if (!service) where.focus();
}
// An agent that the user does not pay for any more, and the way back
function bury(o, a) {
  const name = nameOf(a.name);
  const ask = `Retire ${name}? Do this when its plan ends. It gets no more work or messages in any project that uses ${accountOf(a)}. You can bring it back at any time.`;
  return h('button', { class: 'btn bare', 'data-k': `${a.name}-bury`, onclick: () => { if (confirm(ask)) act(() => call('/api/plan', { project: o.id, agent: a.name, paid: false }), a.state === 'working' ? `${name} finishes this turn, then retires` : GONE[look].bye(name)); } }, icon(look === 'pro' ? 'i-off' : 'i-ghost'), 'Retire');
}
function revive(o, a) {
  return h('button', { class: 'btn coin', title: `Bring ${nameOf(a.name)} back`, 'data-k': `${a.name}-revive`, onclick: () => act(() => call('/api/plan', { project: o.id, agent: a.name, paid: true }), GONE[look].back(nameOf(a.name))) }, look === 'pro' ? icon('i-again') : h('i'), GONE[look].button);
}
const EPITAPHS = { claude: 'It was absolutely right.', codex: 'It croaked.', antigravity: 'Gravity won.', opencode: 'It reached the end of the file.', devin: 'It closed its last ticket.', devin_plan: 'It closed its last ticket.' };
const GONE = {
  pro: { sign: 'Retired', rail: 'Retired', all: 'Every agent is retired. Bring one back to go on.', button: 'Bring back', bye: (name) => `${name} is retired`, back: (name) => `${name} is back`, words: (name) => `${nameOf(name)} is retired.` },
  playful: { sign: 'R.I.P.', rail: 'Rest in peace', all: 'Everyone is dead. Insert a coin to bring one back.', button: 'Insert coin', bye: (name) => `Rest in peace, ${name}`, back: (name) => `${name} is back from the dead`, words: (name) => `Here lies ${nameOf(name)}. ${EPITAPHS[name] || 'It ran out of lives.'}` },
};
// The bars tell when each window begins again. Only a pause that no bar shows needs its time told apart.
const backAt = ({ back_at: at, five_hour: hours, weekly, monthly }, words) => (at && ![hours, weekly, monthly].some((w) => w && Math.abs(w.resets_at - at) < 60) ? `${words} ${clock(at)}` : '');
const obituary = (a) => (a.plan.by_user ? `Retired ${new Date(a.plan.since * 1000).toDateString() === new Date().toDateString() ? 'today' : `on ${new Date(a.plan.since * 1000).toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric' })}`}.` : `Its CLI says the plan ended. Next check at ${clock(a.plan.again)}.`);
// Two accounts of the same CLI look the same but for this
const accountOf = (a) => a.email || `the account in ${a.account}`;
// What the project's own checks or CI are at, while no agent works
const machineAt = (o) => (o.running ? { verify: 'the checks', ci: 'CI' }[o.live.phase] || '' : '');
const waitsFor = (o, a) => (a.state === 'ready' && (o.live.phase === 'ci' || a.next || o.turns[0]?.provider === a.name) ? machineAt(o) : '');
// Why one that does not work now does not
const idleOf = (o, a) => (a.state === 'resting' ? `At its limit${backAt(a.quota, ', back at')}` : a.login ? 'Gets no work until you log in' : a.state === 'away' ? a.quota.reason : a.state === 'left_out' ? 'Only works when you message it'
  : a.no_builds_until && a.state === 'ready' ? `${o.team.review ? 'Only reviews' : 'No builds'} until ${clock(a.no_builds_until)}` : o.live.phase === 'verify' && o.turns[0]?.provider === a.name ? 'Did its part. The checks are running' : a.next ? `Up next: ${a.next === 'review' ? 'review' : 'build'}${waitsFor(o, a) ? `, after ${waitsFor(o, a)}` : ''}` : waitsFor(o, a) ? `Goes on after ${waitsFor(o, a)}` : 'Waiting for its turn');
// A free reset of the quota: Codex takes it from here, and the others only on their own screen
const OWN_RESETS = {
  claude: () => ['Claude gives a free reset now and then. If you have one, type ', h('code', {}, '/limit-reset'), ' in Claude Code, or use it in ', h('a', { href: 'https://claude.ai/settings/usage', target: '_blank', rel: 'noreferrer' }, 'its settings', outside()), '. Overseer notices.'],
  antigravity: () => ['Antigravity gives some accounts a free reset. If you have one, ', h('code', {}, '/usage'), ' in agy shows it. Overseer notices when you use it.'],
};
const resetsOf = ({ count }) => (count === 1 ? '1 free reset' : `${count} free resets`);
function freeReset(o, a) {
  const ask = (body, done) => act(() => call('/api/reset', { project: o.id, agent: a.name, ...body }), done);
  if (OWN_RESETS[a.name] && a.state === 'resting') return h('p', { class: 'soft small own-reset' }, icon('i-again'), h('span', {}, OWN_RESETS[a.name]()));
  if (!a.resets) return '';
  const { count, ends, auto, used_at: used, by_user: mine } = a.resets;
  const told = used ? h('p', { class: 'soft small' }, `${mine ? 'You used a free reset' : 'Overseer used a free reset that was about to expire'}, ${clock(used)}.`) : '';
  if (!count) return h('div', { class: 'free' }, told);
  const sure = `Use a free reset of ${nameOf(a.name)} now? Its 5 hours and its week begin again from zero. This cannot be undone.`;
  const until = ends.length ? `${count === 1 ? 'expires' : 'expire'} ${ends.map(clock).join(', ')}${ends.length < count ? `, ${count - ends.length} without an end` : ''}` : '';
  return h('div', { class: 'free' }, told, h('div', {}, h('p', { class: 'has' }, icon('i-again'), h('b', {}, resetsOf(a.resets)), until ? h('span', { class: ends[0] - now() < 86400 ? 'out' : 'soft' }, until) : ''), h('p', { class: 'soft small' }, 'It fills the 5 hours and the week again. OpenAI takes it only at a limit or near it.')),
    h('div', { class: 'row' }, h('button', { class: 'btn', 'data-k': `${a.name}-reset`, onclick: () => { if (confirm(sure)) ask({}, `${nameOf(a.name)} has its whole quota again`); } }, icon('i-again'), 'Use it now'),
      ends.length ? h('button', { class: 'job-switch', role: 'switch', 'aria-checked': String(auto), 'aria-describedby': 'reset-auto', 'data-k': `${a.name}-reset-auto`, onclick: () => ask({ auto: !auto }, auto ? 'Overseer leaves it to you' : 'Overseer uses it before it expires') }, h('i'), 'Use automatically') : ''),
    ends.length ? h('p', { class: 'soft small', id: 'reset-auto' }, auto ? 'If you forget it, Overseer uses it in the last 30 minutes before it expires, and tells you.' : 'Overseer leaves it to you. If you forget it, it expires.') : '');
}
// Only the user can log in, on the computer where the agents run
function loginOf(o, a) {
  return h('div', { class: 'login' }, h('p', { class: 'small' }, a.login.command ? 'Its login ran out. On the computer it runs on, type:' : 'Its login ran out. Log in again with its own CLI, on the computer it runs on.'), a.login.command ? h('code', {}, a.login.command) : '',
    h('button', { class: 'btn', title: 'Overseer gives it work again', 'data-k': `${a.name}-login`, onclick: () => act(() => call('/api/login', { project: o.id, agent: a.name }), `${nameOf(a.name)} gets work again`) }, 'I logged in'));
}
// --- What an agent does, in words
function story(told, since) {
  return h('div', { class: 'story' }, h('p', { class: 'lead' }, told.headline), told.sentences.map((s) => h('p', {}, s)), told.said ? h('div', { class: 'quote prose' }, prose(told.said)) : '', doingNow(told, since));
}
function doingNow({ now: at }, since) {
  return at ? h('div', { class: 'doing' }, icon(`i-${at.kind}`), h('span', {}, at.label, at.command ? h('code', {}, at.command.split('\n')[0]) : ''), timer(at.at || since)) : '';
}
function stepRow(e, key = '') {
  if (e.kind === 'say') return h('div', { class: 'step says' }, icon('i-agent'), h('span', {}, e.label), '');
  const time = e.running ? (e.at ? timer(e.at) : 'now') : e.seconds !== undefined ? (e.seconds < 1 ? '' : span(e.seconds)) : '';
  const body = [icon(`i-${e.kind}`), h('span', {}, e.label, e.ok === false ? h('b', { class: 'bad' }, e.exit ? ` · failed (${e.exit})` : ' · failed') : ''), h('span', { class: 't num' }, time)];
  const more = e.command || e.path || e.query;
  if (!key || !more) return h('div', { class: `step${e.ok === false ? ' bad' : ''}${e.running ? ' run' : ''}` }, body);
  const open = opened.has(key);
  const box = h('div', { class: 'cmd', hidden: !open }, more);
  const button = h('button', { class: `step${e.ok === false ? ' bad' : ''}${e.running ? ' run' : ''}`, 'aria-expanded': String(open), 'data-k': key, onclick: () => { if (opened.has(key)) opened.delete(key); else opened.add(key); box.hidden = !box.hidden; button.setAttribute('aria-expanded', String(!box.hidden)); } }, body);
  return [button, box];
}

// --- One agent
const inWords = (turn, live) => { const [doing, did, what] = TASKS[turn.gate === 'fix' ? 'fix' : turn.role] || ['working on', 'worked on', 'this']; return `${live ? doing : did}${what ? ` ${turn.story ? `“${turn.story}”` : what}` : ''}`; };
function drawAgent(o) {
  const agent = o.agents.find((a) => a.name === route.agent);
  const d = data.turn;
  if (!agent || !d) return;
  const turn = d.turn;
  const live = Boolean(turn?.running);
  const past = Boolean(turn) && turn.log !== d.turns[0].log;
  const gone = agent.state === 'gone';
  const working = agent.state === 'working';
  const latest = d.turns[0];
  paint(parts.who, [agent.state, agent.role, agent.detail, agent.next, agent.plan, agent.login, agent.email, agent.account, agent.no_builds_until, agent.quota, agent.resets, latest?.log, latest?.story, latest?.gate, o.limits, o.live.phase, o.live.why], () => {
    const states = { working: 'Working', ready: waitsFor(o, agent) ? 'Waiting' : 'Ready', resting: `Resting${backAt(agent.quota, ' until')}`, away: agent.login ? 'Logged out' : 'Away', left_out: 'Left out', gone: GONE[look].sign };
    const does = working && latest ? inWords(latest, true) : '';
    const why = working && o.live.why && o.live.provider === agent.name && !o.live.hands ? whyOf(o, agent.name, o.live.why, /review|mediate/.test(o.live.role || '') ? 'review' : 'build') : '';
    return [face(agent.name, { role: working ? agent.role : agent.next && o.running ? agent.next : '', state: stateOf(agent.state, agent.login) }),
      h('div', { class: 'names' }, h('p', { class: 'crumb small' }, h('a', { href: link(o.id, TEAM), 'data-k': 'back' }, 'Agents')), h('div', { class: 'row' }, h('h1', {}, nameOf(agent.name)), h('span', { class: `state ${agent.state}` }, states[agent.state])),
        h('p', { class: gone ? '' : 'soft' }, gone ? `${GONE[look].words(agent.name)} ${obituary(agent)}` : does ? `${does[0].toUpperCase()}${does.slice(1)}` : idleOf(o, agent)),
        h('p', { class: 'soft small whose' }, gone ? `It gets no turns, reviews or messages, in any project that uses ${accountOf(agent)}. What it did stays below.` : [working && agent.detail ? h('span', {}, effortOf(agent.detail)) : '', why ? h('span', {}, `Its turn because ${why}`) : '', agent.quota.status === 'unavailable' ? '' : h('span', {}, `Uses ${accountOf(agent)}`, agent.email && agent.account !== '~' ? `, in ${agent.account}` : '')])),
      gone ? revive(o, agent) : agent.login ? loginOf(o, agent) : h('div', { class: 'meters' }, limitRows(agent.quota, o.limits)), gone ? '' : freeReset(o, agent)];
  });
  const tabs = TABS.filter(([key]) => key !== 'roles' || !agent.plan);
  const about = ['roles', 'skills', 'instructions'].includes(route.tab);
  paint(parts.tabs, [route, tabs.length, d.turns.map((t) => [t.log, t.verdict]), d.assets?.length, d.story?.counts], () => [
    h('div', { 'data-scroll': 'tabs' }, tabs.map(([key, label]) => h('a', { href: link(o.id, agent.name, key, about || ['roles', 'skills', 'instructions'].includes(key) ? '' : route.log), 'aria-current': route.tab === key && 'page', 'data-k': key }, label,
      key === 'assets' && d.assets?.length ? ` ${d.assets.length}` : key === 'commands' && d.story?.counts.steps ? ` ${d.story.counts.steps}` : ''))),
    !about && d.turns.length > 1 ? h('select', { 'aria-label': 'Turn', 'data-k': 'turns', onchange: (e) => { location.hash = link(o.id, agent.name, route.tab, e.target.value); } }, d.turns.map((t, i) => h('option', { value: i ? t.log : '', selected: t.log === turn?.log }, `${i ? '' : 'Latest: '}${clock(t.began)}, ${(ROLES[t.role] || t.role).toLowerCase()}${t.verdict ? (t.verdict === 'APPROVED' ? ', approved' : ', sent back') : ''}`))) : '',
  ]);
  const talks = route.tab === 'story';
  parts.say.hidden = !talks || gone;
  if (parts.body.classList.contains('talk') !== talks) { parts.body.replaceChildren(); painted.delete(parts.body); parts.body.className = `${talks ? 'card talk ' : ''}${ownOf(agent.name)}`; if (!talks) { talkAt = ''; scrollTo(0, 0); } }
  if (!talks) { drawTab(o, agent, d); return; }
  if (!gone) drawSay(o, agent, past);
  drawTalk(o, agent, d, live, past);
}
// --- What the user told the agents: who has it, and what came of it
const edits = new Map(); // by message: what it is being changed into
const changeMessage = (o, m, action, done, text = '') => act(() => call('/api/messages', { project: o.id, action, id: m.id, text }), done);
// What the words about a message that waits depend on
const whileTheyWait = (o) => [o.running, turnsOf(o).map((w) => w.provider), o.agents.map((a) => [a.name, a.state]), o.messages.filter((m) => reads(o, m)).length];
// One that was sent a moment ago to the agent that works now, which takes messages in while it works
const reads = (o, m) => m.state === 'waits' && !m.why && Boolean(m.to && turnBy(o, m.to)?.listens) && now() - m.at < 8;
function standingOf(o, m) {
  const to = m.to && nameOf(m.to), has = m.turns.at(-1)?.provider, who = has && nameOf(has);
  const busy = (turnBy(o, m.to) || turnsOf(o)[0])?.provider;
  if (m.state === 'handed' || reads(o, m)) return ['i-clock', `${nameOf(busy) || 'The agent'} reads it as soon as its command ends`];
  if (m.state === 'taken') return ['i-working', `${who || 'An agent'} is working on it${to && has && has !== m.to ? `, because ${to} could not` : ''}`];
  if (m.state === 'answered') return ['i-done', m.reply ? `${who || 'The agent'} answered at ${clock(m.ended)}` : `${who || 'The agent'} finished with it at ${clock(m.ended)}, and left no answer`];
  if (m.state === 'dropped') return ['i-warn', `${who ? `${who} did not finish it` : 'Nobody got it'}: ${m.why}`];
  const as = ROLES[m.role] ? ` as ${ROLES[m.role].toLowerCase()}` : '';
  if (!o.running) return ['i-clock', `Waits for the next run${to ? `. ${to} gets it${as}` : ''}`];
  const away = m.to && !['working', 'ready'].includes(o.agents.find((a) => a.name === m.to)?.state);
  if (m.why) return ['i-clock', `${who || 'The agent'} read it, and leaves it to the next step`];
  return ['i-clock', `${to ? `${to} gets it${as} in` : 'It goes into'} the next step${busy ? `, when ${busy === m.to ? 'this one ends' : `${nameOf(busy)} is done`}` : ''}${away ? `. If ${to} still cannot work then, another agent gets it` : ''}`];
}
// One that stopped waiting while it was being changed: what was written goes to the message field
function lateEdits(o) {
  for (const [id, text] of edits) {
    const m = o.messages.find((one) => one.id === id);
    if (!m || m.state === 'waits') continue;
    edits.delete(id);
    const to = m.to || m.turns.at(-1)?.provider || route.agent, key = `${o.id}/${to}`;
    if (!text.trim() || text.trim() === m.text) continue;
    if (!drafts.get(key)) drafts.set(key, text);
    toast(`${m.turns.length ? `${nameOf(m.turns.at(-1).provider)} got it before you saved` : 'It stopped waiting before you saved'}. ${drafts.get(key) === text ? `Your new text is in the message field${to === route.agent ? '' : ` of ${nameOf(to)}`}.` : `This was your new text: ${text}`}`);
  }
}
function rewrite(o, m, keep = (text) => changeMessage(o, m, 'edit', 'Saved', text)) {
  const box = h('textarea', { 'aria-label': m.turns ? 'Your message' : 'Your comment', 'data-k': `message-text-${m.id}`, maxLength: 20000, oninput: () => edits.set(m.id, box.value) });
  box.value = edits.get(m.id);
  const close = () => { edits.delete(m.id); draw(); document.querySelector(`[data-k="message-edit-${m.id}"]`)?.focus({ preventScroll: true }); };
  const save = async () => { if (await keep(box.value)) close(); };
  box.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.preventDefault(); close(); } else if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); save(); } });
  return [box, h('div', { class: 'acts' }, h('button', { class: 'btn main', onclick: save, 'data-k': `message-save-${m.id}` }, 'Save'), h('button', { class: 'btn bare', onclick: close }, 'Cancel'))];
}
// What the user can still do with a message, or '' for nothing
function actsOf(o, m) {
  const button = (action, sign, label, onclick) => h('button', { class: 'btn bare', 'data-k': `message-${action}-${m.id}`, onclick }, icon(sign), label);
  if (!m.id || !['waits', 'dropped'].includes(m.state)) return '';
  return h('div', { class: 'acts' }, m.state === 'waits' ? [button('edit', 'i-edit', 'Edit', () => { edits.set(m.id, m.text); draw(); view.querySelector(`[data-k="message-text-${m.id}"]`)?.focus(); }), button('remove', 'i-remove', 'Remove', () => changeMessage(o, m, 'remove', 'Removed. No agent gets it.'))]
    : [button('again', 'i-again', 'Send again', () => changeMessage(o, m, 'again', 'Sent again')), button('remove', 'i-remove', 'Remove', () => changeMessage(o, m, 'remove', 'Removed'))]);
}
const standing = (m, [sign, words]) => h('p', { class: `small standing is-${m.state}` }, icon(sign), h('span', {}, `${words}.`));
const replyFrom = (agent, text) => h('div', { class: `reply prose ${ownOf(agent)}` }, prose(text));
function messageRow(o, m) {
  const last = m.turns.at(-1);
  if (edits.has(m.id)) return h('li', {}, rewrite(o, m));
  return h('li', {}, h('p', { class: 'said' }, m.text), standing(m, standingOf(o, m)), m.reply || m.why && m.state === 'waits' ? replyFrom(last?.provider || m.to, m.reply || m.why) : '', actsOf(o, m),
    last && ['taken', 'answered'].includes(m.state) ? h('div', { class: 'acts' }, onward(link(o.id, last.provider, 'story', last.log), `message-${m.id}`, m.state === 'taken' ? 'See what it does' : 'See all it did')) : '');
}

// --- The conversation with an agent: its last turns, with what the user said where the agent read it. It opens at its end,
// and stays there while more comes, unless the user scrolls away.
const EARLIER = 3; // turns before the latest one, in short
const PARTS = 40; // of the latest one, until the user wants all
const STEPS = 8;
let talkAt = '';
let atEnd = true;
const scroller = () => (phone.matches ? document.scrollingElement : parts.body);
const toEnd = () => { scroller().scrollTop = 1e9; };
const lookWhere = () => { if (talkAt) { const s = scroller(); atEnd = s.scrollHeight - s.scrollTop - s.clientHeight < 80; parts.say.classList.toggle('away', !atEnd); } };
addEventListener('scroll', lookWhere, { capture: true, passive: true });
addEventListener('resize', () => { if (talkAt && atEnd) toEnd(); });
// Opens or shuts something above what is on the screen, which stays where it is
function above(key) {
  const s = scroller(), left = s.scrollHeight - s.scrollTop;
  if (opened.has(key)) opened.delete(key); else opened.add(key);
  draw();
  s.scrollTop = s.scrollHeight - left;
}
const earlier = (key, words) => h('button', { class: 'btn bare more-of', 'aria-expanded': String(opened.has(key)), 'data-k': key, onclick: () => above(key) }, icon(opened.has(key) ? 'i-down' : 'i-up'), opened.has(key) ? 'Show less' : words);
function stepsIn(turn, c) {
  const rows = c.steps.map((e) => stepRow(e, `${turn.log}:${e.n}`));
  const key = `steps-${turn.log}:${c.n}`;
  if (rows.length <= STEPS + 2) return rows.length ? h('div', { class: 'steps' }, rows) : '';
  return h('div', { class: 'steps' }, earlier(key, `Show ${plural(rows.length - STEPS, 'earlier step')}`), opened.has(key) ? rows : rows.slice(-STEPS));
}
function drawTalk(o, agent, d, live, past) {
  const name = nameOf(agent.name), turn = d.turn, items = [];
  const place = `${o.id}/${agent.name}/${past ? turn.log : ''}`;
  if (talkAt !== place) { talkAt = place; atEnd = true; }
  lateEdits(o);
  const onItsWay = (m) => ['waits', 'handed', 'dropped'].includes(m.state);
  const said = (m, at, turnOf, key) => items.push([`you-${key}-${m.id}`, 'you', [m, at, whileTheyWait(o)], () => [h('p', { class: 'bubble' }, m.text), m.state === 'answered' && !m.reply || m.state === 'dropped' ? standing(m, standingOf(o, m)) : standing({ state: 'answered' }, ['i-done', `${name} read it at ${timeOf(at)}`])]]);
  const answer = (key, text) => items.push([`reply-${key}`, 'reply prose', text, () => prose(text)]);
  const inTurn = (t) => o.messages.filter((m) => !onItsWay(m) && m.turns.some((one) => one.log === t.log)).reverse(); // they come with the newest first
  const day = (t, now) => items.push([`day-${t.log}`, 'day', [t, now], () => h('p', {}, `${clock(t.began)}, `, now ? inWords(t, live) : h('a', { href: link(o.id, agent.name, 'story', t.log), 'data-k': `day-${t.log}`, title: 'See all it did' }, inWords(t)))]);
  const end = (t) => items.push([`end-${t.log}`, 'end small soft', t, () => [t.verdict ? h('span', { class: `stamp ${t.verdict}` }, t.verdict === 'APPROVED' ? 'Approved' : 'Sent back') : '', h('span', {}, [t.ended ? `Took ${span(t.ended - t.began)}` : 'It ended without an answer', t.detail ? effortOf(t.detail) : ''].filter(Boolean).join(' · '))]]);
  const shown = past || !turn ? [] : d.turns.slice(1, 1 + EARLIER).reverse();
  // What another agent got in place of this one stands between the turns
  const others = past || !turn ? [] : o.messages.filter((m) => m.to === agent.name && ['taken', 'answered'].includes(m.state) && m.turns.length && !m.turns.some((one) => one.provider === agent.name) && m.turns.at(-1).at >= (shown[0] || turn).began).reverse();
  const elsewhere = (until) => { while (others.length && others[0].turns.at(-1).at < until) { const m = others.shift(); items.push([`else-${m.id}`, 'you', [m, whileTheyWait(o)], () => [h('p', { class: 'bubble' }, m.text), standing(m, standingOf(o, m)), h('div', { class: 'acts' }, onward(link(o.id, m.turns.at(-1).provider, 'story', m.turns.at(-1).log), `else-${m.id}`, m.state === 'taken' ? 'See what it does' : 'See all it did'))]]); if (m.reply) items.push([`reply-${m.id}`, `reply prose ${ownOf(m.turns.at(-1).provider)}`, m.reply, () => prose(m.reply)]); } };
  for (const t of shown) {
    elsewhere(t.began);
    day(t);
    for (const m of inTurn(t)) { said(m, m.turns.find((one) => one.log === t.log).at, t, t.log); if (m.reply) answer(`${t.log}-${m.id}`, m.reply); }
    if (t.first) items.push([`first-${t.log}`, 'says prose', t.first, () => prose(t.first)]);
    end(t);
  }
  if (turn) {
    elsewhere(turn.began);
    day(turn, true);
    const mine = inTurn(turn), read = new Set(d.chapters.map((c) => c.id));
    for (const m of mine) if (!read.has(m.id)) said(m, m.turns.find((one) => one.log === turn.log).at, turn, turn.log);
    const from = items.length;
    for (const c of d.chapters) {
      const m = c.kind === 'you' && o.messages.find((one) => one.id === c.id);
      if (m && !onItsWay(m)) said(m, c.at || m.turns.at(-1)?.at, turn, turn.log);
      else if (c.kind === 'reply' && !(c.later && o.messages.some((one) => one.why === c.said))) answer(`${turn.log}-${c.n}`, c.said);
      else if (c.kind === 'say' && c.said) items.push([`says-${turn.log}-${c.n}`, 'says prose', c.said, () => prose(c.said)]);
      if (c.steps.length) items.push([`steps-${turn.log}-${c.n}`, 'work', [c.steps, opened.has(`steps-${turn.log}:${c.n}`)], () => stepsIn(turn, c)]);
    }
    const key = `all-${turn.log}`, over = items.length - from - PARTS;
    if (over > 0) items.splice(from, opened.has(key) ? 0 : over, [key, 'work', [over, opened.has(key)], () => earlier(key, 'Show it from the beginning')]);
    if (live && !d.chapters.at(-1)?.steps.at(-1)?.running) items.push(['thinks', 'thinks small soft', live, () => [h('i'), 'Thinking']]);
    if (d.closing) items.push([`closing-${turn.log}`, 'says prose', d.closing, () => prose(d.closing)]);
    for (const m of mine) if (m.reply && m.turns.at(-1).log === turn.log && !d.chapters.some((c) => c.kind === 'reply' && c.said === m.reply)) answer(`${turn.log}-${m.id}`, m.reply);
    if (!live) end(turn);
    elsewhere(Infinity);
  } else items.push(['none', 'soft', 0, () => h('p', {}, `${name} hasn’t worked in this project yet.`)]);
  if (!past) for (const m of o.messages.filter((one) => onItsWay(one) && (one.to === agent.name || !one.to || one.turns.at(-1)?.provider === agent.name)).reverse()) {
    items.push([`waits-${m.id || m.text}`, `you${edits.has(m.id) ? ' rewrites' : ''}`, [m, whileTheyWait(o), edits.has(m.id)], () => (edits.has(m.id) ? rewrite(o, m) : [h('p', { class: 'bubble' }, m.text), standing(m, standingOf(o, m)), actsOf(o, m)])]);
    if (m.why && m.state === 'waits') answer(`why-${m.id}`, m.why);
  }
  paintList(parts.body, items);
  if (atEnd) toEnd();
  lookWhere();
}
const sendsWithEnter = (box, send) => box.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.isComposing && (e.metaKey || e.ctrlKey || !e.shiftKey && !touch.matches)) { e.preventDefault(); send(); } });
const toLatest = (words) => h('button', { class: 'btn to-end', onclick: () => { atEnd = true; toEnd(); }, 'data-k': 'to-end' }, icon('i-down'), words);
const BY_ENTER = 'Enter. For a new line, Shift + Enter.';
function drawSay(o, agent, past) {
  const live = o.live, name = nameOf(agent.name);
  const deaf = o.running && !live.talks;
  const working = agent.state === 'working';
  const listens = working && Boolean(turnBy(o, agent.name)?.listens);
  paint(parts.say, [o.id, agent.name, o.running, deaf, working, agent.state, listens, past], () => {
    if (past) return h('div', { class: 'row' }, h('span', { class: 'small soft' }, 'This is an earlier turn.'), h('a', { class: 'btn', href: link(o.id, agent.name), 'data-k': 'now' }, icon('i-down'), working ? 'Back to what it does now' : 'Back to the latest'));
    const key = `${o.id}/${agent.name}`;
    const ready = () => { for (const button of parts.say.querySelectorAll('.row .btn')) button.disabled = deaf || !box.value.trim() || agent.state === 'away' || (!o.running && agent.state === 'resting'); };
    const box = h('textarea', { rows: 1, placeholder: `Message ${name}`, 'aria-label': `Message to ${name}`, 'aria-describedby': 'say-help', 'data-k': 'message', maxLength: 20000, disabled: deaf, oninput: () => { drafts.set(key, box.value); ready(); } });
    box.value = drafts.get(key) || '';
    const role = working ? '' : h('select', { 'aria-label': 'Role', 'data-k': 'role', disabled: deaf }, h('option', { value: '' }, 'Automatic role'), Object.entries(ROLES).map(([id, label]) => h('option', { value: id }, `As ${label.toLowerCase()}`)));
    const send = async (mode) => {
      if (!box.value.trim()) return;
      const sent = await act(() => call('/api/send', { project: o.id, agent: agent.name, role: role ? role.value : '', text: box.value, mode }));
      if (!sent) return;
      drafts.delete(key);
      box.value = '';
      ready();
      atEnd = true;
      toEnd();
      if (sent.result === 'steered') toast(`${name} stops what it does, to read your message`); // the others show in the conversation what becomes of them
    };
    sendsWithEnter(box, () => send('next'));
    const help = deaf ? 'Restart Overseer here to message its agents.' : listens ? `${name} reads it now, without stopping the work.` : working ? `${name} reads messages only when its step ends.` : o.running ? `${name} takes the next step, if it has quota.` : 'A one-off task. Changes stay uncommitted.';
    setTimeout(ready);
    return [toLatest(working ? 'Now' : 'Latest'), box, h('div', { class: 'row' }, h('span', { class: 'small soft', id: 'say-help' }, help), role,
      working ? h('button', { class: 'btn', title: `${name} stops what it does and begins again with your message. The changes that it made stay.`, onclick: () => send('now'), 'data-k': 'now' }, icon('i-stop'), 'Interrupt now') : '',
      h('button', { class: 'btn main', title: touch.matches ? '' : BY_ENTER, onclick: () => send('next'), 'data-k': 'send' }, icon('i-send'), o.running && !listens ? 'Queue for next step' : 'Send'))];
  });
}
function drawTab(o, agent, d) {
  const body = parts.body;
  const turn = d.turn;
  const at = [route.tab, turn?.log, agent.name];
  if (route.tab === 'roles' && agent.plan) { paint(body, [at, 'gone'], () => h('p', { class: 'empty' }, `${nameOf(agent.name)} is retired. Bring it back to change its settings.`)); return; }
  if (route.tab === 'roles') { const a = data.about; paint(body, [at, a?.provider === agent.name ? a.roles : null, a?.models, agent.role, o.live.talks, o.running], () => (a?.provider === agent.name ? roles(o, agent, a) : h('p', { class: 'empty' }, 'Reading the models'))); return; }
  if (route.tab === 'skills' || route.tab === 'instructions') {
    const a = data.about;
    paint(body, [at, a?.provider === agent.name ? [a[route.tab], a.extras] : null, d.prompt], () => {
      if (a?.provider !== agent.name) return h('p', { class: 'empty' }, 'Reading');
      const list = [...a[route.tab]];
      if (route.tab === 'instructions' && d.prompt) list.unshift({ title: 'Prompt of its latest turn', path: d.prompt, group: 'What Overseer sent', summary: 'Word for word, including the role and the project state.' });
      return h('section', { class: 'card' }, texts(o, list, route.tab === 'skills' ? `${nameOf(agent.name)} has no skills here.` : 'It has no instructions of its own here.', route.tab === 'skills' ? a.extras.map((x) => ({ ...x, press: () => leaveOut(o, agent, x) })) : []));
    });
    return;
  }
  if (!turn) { paint(body, at, () => ''); return; }
  if (route.tab === 'commands') {
    const steps = d.chapters.flatMap((c) => c.steps).reverse();
    const { counts, files, sentences } = d.story;
    paint(body, [at, steps, counts, files, sentences, opened.has('commands')], () => h('div', { class: 'two' },
      h('section', { class: 'card steps-of' }, sentences.length ? h('div', { class: 'story' }, sentences.map((s) => h('p', {}, s))) : '', h('div', { class: 'steps' }, steps.length ? some(steps, 'commands', 40).map((e) => stepRow(e, `${turn.log}:${e.n}`)) : h('p', { class: 'empty' }, 'No commands yet.')), more(steps, 'commands', 40)),
      steps.length ? h('div', { class: 'stack' }, h('section', { class: 'card' }, h('header', {}, h('h2', {}, 'In numbers')), h('div', { class: 'facts' }, Object.entries(KINDS).filter(([k]) => counts[k]).map(([k, label]) => h('span', {}, icon(`i-${k}`), ` ${label} ${counts[k]}×`)), counts.failed ? h('span', { class: 'bad' }, `${counts.failed} failed`) : '')),
        files.length ? h('section', { class: 'card' }, h('header', {}, h('h2', {}, 'Files it edited')), h('ul', { class: 'files small' }, files.map((f) => h('li', { class: 'mono' }, f.replace(`${o.path}/`, ''))))) : '') : ''));
  } else if (route.tab === 'assets') {
    paint(body, [at, d.assets], () => {
      const groups = [['Made or changed in this turn', d.assets.filter((a) => a.made)], ['Looked at', d.assets.filter((a) => !a.made)]].filter(([, list]) => list.length);
      return groups.length ? h('div', { class: 'stack' }, groups.map(([title, list]) => h('section', { class: 'card' }, h('header', {}, h('h2', {}, title), h('span', { class: 'soft small' }, String(list.length))), h('div', { class: 'assets' }, list.map((a) => asset(o, a)))))) : h('section', { class: 'card' }, h('p', { class: 'empty' }, 'No images or sounds in this turn.'));
    });
  }
}

// --- The conversation with Overseer: the user says what they want, and an agent answers or proposes stories. Nothing of
// that is in the plan until they add it.
const picked = new Map(); // of a proposal, which option the user took for an item, until it is added
const tellOverseer = (o, action, what, done) => act(() => call('/api/talk', { project: o.id, action, ...what }), done);
const focusOn = (key) => view.querySelector(`[data-k="${key}"]`)?.focus({ preventScroll: true });
const toField = () => { if (!touch.matches) focusOn('want'); }; // on a phone the keyboard would cover what was said
function openTalk(o) {
  location.hash = link(o.id, STORIES, TALK);
  readRoute();
  draw(); // now, so that the keyboard of a phone comes with the field
  if (o.talk.waits) toField(); else focusOn('want');
}
const askField = (o) => h('a', { class: `ask is-${o.talk.state || 'open'}`, href: link(o.id, STORIES, TALK), 'data-k': 'ask', onclick: (event) => { if (event.metaKey || event.ctrlKey || event.shiftKey) return; event.preventDefault(); openTalk(o); } },
  art.overseer.cloneNode(true), h('span', {}, { answering: 'Overseer is looking at what you said', failed: 'Overseer could not answer' }[o.talk.state] || 'Tell Overseer what you want'));
// What a proposal has, in a few words
function heap({ new: made, changed, epics }) {
  const fresh = [epics && 'a new epic', made && plural(made, epics ? 'story' : 'new story', epics ? 'stories' : 'new stories')].filter(Boolean);
  return fresh.length ? `${listed(fresh)}${changed ? `, ${changed} changed` : ''}` : `${plural(changed, 'story', 'stories')} changed`;
}
const heapOf = ({ items, new_epic: epic }) => { const changed = items.filter((item) => item.what === 'changed').length; return heap({ new: items.length - changed, changed, epics: epic ? 1 : 0 }); };
const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);
const quoted = (titles) => listed(titles.map((title) => `“${title}”`));
function placeOf(p) {
  if (!p.new_epic && p.items.every((item) => item.what === 'changed')) return '';
  const at = p.new_epic ? p.last ? 'The epic comes last' : 'The epic comes next' : p.epic ? `${p.last ? 'Last' : 'Next'} in “${p.epic}”` : p.last ? 'After all that is planned' : 'Before what the agents planned';
  return `${at}${p.after.length ? `, after ${quoted(p.after)}` : ''}`;
}
const ITEMS = { new: ['i-story', 'New'], from_backlog: ['i-idea', 'From Backlog'], changed: ['i-edit', 'Changed'], epic: ['i-epic', 'New epic'] };
function readItem(item) {
  const done = item.done_when.split('\n').filter(Boolean);
  openSheet(inline(item.title), h('div', { class: 'read' }, item.goal ? h('p', {}, inline(item.goal)) : '', item.about ? h('div', { class: 'prose' }, prose(item.about)) : h('p', { class: 'soft' }, 'It has no description.'), done.length ? [h('h3', {}, 'Done when'), checks(done.map((line) => [line, false]))] : ''));
}
function itemRow(item, key) {
  const [sign, kind] = ITEMS[item.what];
  return opens(h('li', {}, icon(sign), h('button', { class: 'name', title: 'Read it', 'data-k': `item-${key}`, onclick: () => readItem(item) }, inline(item.title)), h('span', { class: 'kind' }, kind), item.short ? h('p', {}, inline(item.short)) : ''), () => readItem(item));
}
function questionOf(one, item, n) {
  const took = picked.get(one.id)?.[n];
  const take = (option) => { picked.set(one.id, { ...picked.get(one.id), [n]: took === option ? undefined : option }); draw(); };
  return h('div', { class: 'which' }, h('p', {}, inline(item.asks)), h('div', { class: 'picks', role: 'group', 'aria-label': item.asks }, item.options.map(({ text }, i) => h('button', { class: `pick${item.recommended === i + 1 ? ' best' : ''}`, 'aria-pressed': String(took === i + 1), 'data-k': `pick-${n}-${i}`, onclick: () => take(i + 1) }, inline(text)))));
}
// One line of what became of it, or the whole of it while it waits
function proposalOf(o, one, asked) {
  const p = one.proposal, r = one.result;
  if (one.state === 'added' && r) {
    const did = [r.epic && 'The epic', r.added && plural(r.added, 'story', 'stories')].filter(Boolean);
    const says = did.length ? `${listed(did)} added${r.changed ? ` and ${r.changed} changed` : ''}` : `${plural(r.changed, 'story', 'stories')} changed`;
    return h('p', { class: 'was is-added' }, icon('i-ok'), h('span', {}, `${says} at ${clock(r.at)}. ${r.picked.map(({ asked, answer }) => `${asked} ${sentence(answer)} `).join('')}${r.waits ? `${plural(r.waits, 'story needs', 'stories need')} your answer first. ` : ''}`, h('a', { href: r.epic ? link(o.id, STORIES, EPIC, String(r.epic)) : link(o.id, STORIES), 'data-k': `see-${one.id}` }, r.added + r.changed > 1 ? 'See them in the plan' : 'See it in the plan')));
  }
  if (one.state !== 'open') return h('p', { class: 'was soft' }, icon('i-minus'), h('span', {}, `${capital(heapOf(p))}. ${one.state === 'left' ? 'You left it for now.' : 'A newer proposal took its place.'}`));
  const picks = Object.fromEntries(Object.entries(picked.get(one.id) || {}).filter(([, option]) => option));
  const add = async () => { if (!await tellOverseer(o, 'add', { id: one.id, picks })) return; picked.delete(one.id); focusOn(`see-${one.id}`); };
  const leave = async () => { if (await tellOverseer(o, 'leave', { id: one.id })) toField(); };
  const again = async () => { atEnd = true; if (await tellOverseer(o, 'say', { text: `Look at it again, because the plan went on: ${sentence(p.old)}` })) toField(); };
  const place = placeOf(p);
  return h('div', { class: 'plan-of' }, h('h3', {}, capital(heapOf(p))), place ? h('p', { class: 'soft small' }, place) : '',
    h('ol', { class: 'plans' }, p.new_epic ? itemRow({ ...p.new_epic, what: 'epic', short: p.new_epic.goal, goal: '' }, 'epic') : '', p.items.map((item, n) => itemRow(item, n))), p.old ? '' : p.items.map((item, n) => (item.asks ? questionOf(one, item, n) : '')),
    p.old ? h('p', { class: 'was is-old' }, icon('i-warn'), h('span', {}, `The plan went on meanwhile: ${sentence(p.old)}`)) : '',
    h('div', { class: 'acts' }, p.old ? !asked && h('button', { class: 'btn main of-overseer', 'data-k': 'look-again', onclick: again }, icon('i-again'), 'Look again') : h('button', { class: 'btn main of-overseer', 'data-k': 'add-plan', onclick: add }, icon('i-plus'), 'Add to the plan'),
      h('button', { class: 'btn bare', 'data-k': 'leave-plan', onclick: leave }, 'Not now')));
}
function drawOverseer(o) {
  const told = data.talk?.project === o.id ? data.talk : null, turn = told?.turn, items = [];
  if (talkAt !== `${o.id}/${TALK}`) { talkAt = `${o.id}/${TALK}`; atEnd = true; }
  paint(parts.top, [o.id], () => [h('div', { class: 'whom' }, face(''), h('div', {}, h('p', { class: 'crumb' }, h('a', { href: link(o.id, STORIES), 'data-k': 'to-plan' }, 'Plan')), h('h1', {}, 'Overseer'), h('p', { class: 'soft' }, 'Turns what you want into stories'))), h('button', { class: 'btn', 'aria-label': 'Write it yourself', 'data-k': 'by-hand', onclick: () => byHand(o) }, icon('i-edit'), h('span', {}, 'Write it yourself'))]);
  const works = () => {
    if (turn.steps.length) items.push(['steps', 'work', turn.steps, () => h('div', { class: 'steps' }, turn.steps.map((e) => stepRow(e, `${turn.log}:${e.n}`)))]);
    if (!turn.steps.at(-1)?.running) items.push(['thinks', 'thinks small soft', 0, () => [h('i'), 'Thinking']]);
  };
  const last = told?.said.findLastIndex((one) => one.state === 'taken');
  const asked = ['waits', 'taken'].includes(told?.said.at(-1)?.state); // something that has no answer yet
  told?.said.forEach((one, i) => {
    if (one.by === 'user') {
      items.push([`you-${one.id}`, 'you', [one.text, one.state, one.why, Boolean(turn)], () => [h('p', { class: 'bubble' }, one.text), one.state === 'failed' ? [standing({ state: 'dropped' }, ['i-warn', one.why.replace(/\.$/, '') || 'Nobody could answer']), h('div', { class: 'acts' }, h('button', { class: 'btn bare', 'data-k': `again-${one.id}`, onclick: () => tellOverseer(o, 'again', { id: one.id }) }, icon('i-again'), 'Try again'))]
        : one.state === 'waits' ? standing(one, ['i-clock', turn ? 'Overseer reads it after this answer' : 'On its way']) : '']]);
    } else {
      if (one.looked) items.push([`looked-${one.id}`, 'work', [one.looked, one.took], () => h('div', { class: 'steps' }, stepRow({ kind: 'read', label: one.looked, seconds: one.took }))]);
      items.push([`reply-${one.id}`, 'reply prose', [one, picked.get(one.id), one.proposal?.old && asked], () => [prose(one.text), one.proposal ? proposalOf(o, one, asked) : '']]);
    }
    if (turn && i === last) works();
  });
  if (told && !told.said.length) items.push(['none', 'soft', 0, () => h('p', {}, 'Say it in your own words, such as “The harbor looks empty when it rains”. Overseer looks at the guide, the documents and the plan, and answers or proposes stories. Nothing goes into the plan until you add it.')]);
  paintList(parts.body, items);
  drawAsk(o, Boolean(turn), Boolean(told?.waits));
  if (atEnd) toEnd();
  lookWhere();
}
function drawAsk(o, answers, waits) {
  paint(parts.say, [o.id, answers, waits, o.running], () => {
    const key = `${o.id}/${TALK}`;
    const send = async () => {
      if (!box.value.trim() || !await tellOverseer(o, 'say', { text: box.value })) return;
      drafts.delete(key);
      box.value = '';
      ready();
      atEnd = true;
      toEnd();
    };
    const button = h('button', { class: 'btn main', title: touch.matches ? '' : BY_ENTER, onclick: send, 'data-k': 'tell' }, icon('i-send'), 'Send');
    const ready = () => { button.disabled = !box.value.trim(); };
    const box = h('textarea', { rows: 1, placeholder: 'Tell Overseer what you want', 'aria-label': 'What you want', 'aria-describedby': 'say-help', 'data-k': 'want', maxLength: 20000, oninput: () => { drafts.set(key, box.value); ready(); } });
    box.value = drafts.get(key) || '';
    sendsWithEnter(box, send);
    ready();
    const help = answers ? 'What you add now is answered after this.' : waits ? 'Say what you want different, or something else.' : o.running ? 'It answers while the agents go on with their work.' : 'It answers also while nothing runs.';
    return [toLatest(answers ? 'Now' : 'Latest'), box, h('div', { class: 'row' }, h('span', { class: 'small soft', id: 'say-help' }, help), button)];
  });
}
const byHand = (o) => openSheet('Write it yourself', h('div', { class: 'set-list' }, set('A story', 'One result, built and checked by itself', h('button', { class: 'btn', 'data-k': 'story-add', onclick: () => writeStory(o) }, icon('i-plus'), 'Add a story')), set('An epic', 'A larger result, which an agent divides into stories', h('button', { class: 'btn', 'data-k': 'epic-add', onclick: () => writeEpic(o) }, icon('i-plus'), 'Add an epic'))), 'low');

// --- Roles, model and effort
function roles(o, agent, about) {
  const levels = about.efforts;
  const tune = (role, change) => call('/api/tune', { project: o.id, agent: agent.name, role, ...change });
  const again = async (work, done) => { await act(work, done); data.about = null; await refresh(); };
  const shift = (by) => again(async () => {
    for (const r of about.roles) {
      const able = about.models.find((m) => m.id === r.model)?.efforts || levels;
      const next = able[Math.min(able.length - 1, Math.max(0, able.indexOf(r.effort) + by))];
      if (next && next !== r.effort) await tune(r.role, { effort: next });
    }
  }, by > 0 ? 'Effort raised in every role' : 'Effort lowered in every role');
  const when = o.running && !o.live.talks ? 'Saved. It applies once you restart Overseer here.' : 'Changes apply from the next turn. Higher effort thinks longer and uses more quota. The underlined level is the default.';
  const takes = usualCost(agent.quota);
  const leave = h('section', { class: 'card' }, h('div', { class: 'set-list' }, aliveIn(o).length > 1 && !agent.plan ? set('Work alone', isAlone(o, agent.name) ? 'It writes and reviews all of this project now' : 'It writes and reviews all of this project, and the others get nothing', h('button', { class: 'btn', disabled: isAlone(o, agent.name), 'data-k': `${agent.name}-only`, onclick: () => chooseTeam(o, { jobs: Object.fromEntries(o.agents.map((a) => [a.name, { build: a.name === agent.name, review: a.name === agent.name }])) }, `Only ${nameOf(agent.name)} works now`) }, icon('i-solo'), `Use only ${nameOf(agent.name)}`)) : '',
    set('When its plan ends', `Retired, it gets no more work or messages in any project that uses ${accountOf(agent)}. You can bring it back at any time.`, bury(o, agent))));
  if (!about.models.length) return [h('section', { class: 'card' }, h('p', { class: 'empty' }, `The models of ${nameOf(agent.name)} couldn’t be read, so there is nothing to adjust.`)), leave];
  return [h('div', { class: 'row', vars: { 'margin-bottom': '16px', 'flex-wrap': 'wrap' } }, h('div', {}, h('p', { class: 'soft' }, when), takes ? h('p', { class: 'soft', title: 'The average of its last turns here and in your other projects. Overseer gives the work by it.' }, takes) : ''), h('div', { class: 'acts' }, h('button', { class: 'btn', onclick: () => shift(-1), 'data-k': 'less' }, 'Lower all'), h('button', { class: 'btn', onclick: () => shift(1), 'data-k': 'more' }, 'Raise all'),
    h('button', { class: 'btn bare', disabled: !about.roles.some((r) => r.tuned), 'data-k': 'back', onclick: () => again(() => tune('*', { model: '', effort: '' }), 'Back to the defaults') }, 'Reset to defaults'))),
  h('div', { class: 'roles' }, about.roles.map((r) => {
    const able = about.models.find((m) => m.id === r.model)?.efforts || levels;
    const known = about.models.some((m) => m.id === r.model);
    return h('section', { class: `card job${agent.role === r.role ? ' at' : ''}` }, look === 'pro' ? '' : h('div', { class: 'shelf' }, mascot(agent.name, { role: r.role, still: agent.role !== r.role, state: agent.role === r.role ? 'working' : 'ready' })),
      h('div', {}, h('div', { class: 'row' }, h('h2', {}, look === 'pro' ? icon(JOBS[r.role]) : '', ROLES[r.role]), h('span', { class: 'soft small' }, r.writes ? 'Can edit' : 'Read-only')), h('p', { class: 'soft small' }, ROLE_HELP[r.role]),
        h('div', {}, h('div', { class: 'row small' }, h('span', { class: 'soft' }, 'Effort'), h('b', {}, EFFORTS[r.effort] || r.effort, r.tuned && r.effort !== r.default.effort ? h('span', { class: 'soft' }, ` (was ${(EFFORTS[r.default.effort] || r.default.effort).toLowerCase()})`) : '')),
          h('div', { class: 'power', role: 'group', 'aria-label': `Effort as ${ROLES[r.role]}` }, levels.map((level, i) => h('button', { class: `${i <= levels.indexOf(r.effort) ? 'lit' : ''}${level === r.default.effort ? ' base' : ''}`, disabled: !able.includes(level), title: able.includes(level) ? EFFORTS[level] : `${EFFORTS[level]}: not with this model`, 'aria-label': EFFORTS[level], 'aria-pressed': String(level === r.effort), 'data-k': `${r.role}-${level}`, onclick: () => again(() => tune(r.role, { effort: level })) })))),
        h('label', { class: 'row small' }, h('span', { class: 'soft' }, 'Model'), h('select', { 'data-k': `${r.role}-model`, onchange: (e) => again(() => tune(r.role, { model: e.target.value })) }, known ? '' : h('option', { value: r.model, selected: true }, r.model), about.models.map((m) => h('option', { value: m.id, selected: m.id === r.model }, m.label))))));
  })), leave];
}

// What its turns take on average, as far as they were measured
function usualCost({ costs = {}, five_hour: short }) {
  const share = (value) => (value < 1 ? 'less than 1%' : `${Math.round(value)}%`);
  const said = ['build', 'review'].filter((job) => costs[job]).map((job) => {
    const { five_hour: hours, weekly } = costs[job];
    return `a ${job} takes ${[hours ? `${share(hours)} of its ${nameOfWindow('five_hour', '5 hours', short).toLowerCase()}` : '', weekly ? `${share(weekly)} of its week` : ''].filter(Boolean).join(' and ')}`;
  });
  return said.length ? `On average, ${said.join(', and ')}.` : '';
}

// --- Skills, instructions, assets, decisions
async function leaveOut(o, agent, x) {
  await act(() => call('/api/extra', { project: o.id, agent: agent.name, id: x.id, on: !x.on }), `${nameOf(agent.name)} works ${x.on ? 'without' : 'with'} it here from its next turn`);
  data.about = null;
  await refresh();
}
function texts(o, list, none, extras = []) {
  if (!list.length && !extras.length) return h('p', { class: 'empty' }, none);
  const groups = new Map();
  const extra = (group) => extras.find((x) => x.group === group);
  for (const item of list) if (!extra(item.group)) groups.set(item.group, [...(groups.get(item.group) || []), item]);
  for (const x of extras) groups.set(x.group, list.filter((item) => item.group === x.group)); // in the same place when it is off
  const title = (group, x = extra(group)) => (x ? h('header', {}, h('h2', {}, group), flip(group, `extra-${x.id}`, x.on, x.press)) : h('h2', {}, group));
  return h('div', { class: 'list' }, [...groups].map(([group, items]) => [title(group), items.length > 0 && h('ul', {}, items.map((t) => h('li', {}, h('button', { 'data-k': t.path, onclick: () => showText(o, t) }, h('b', {}, t.title), t.shown ? h('span', { class: 'soft small' }, ` ${t.shown.endsWith('SKILL.md') ? '' : `${t.shown}, ${size(t.bytes)}`}`) : '', t.summary ? h('p', { class: 'small' }, t.summary) : ''))))]));
}
async function showText(o, t) {
  const got = await call(query('/api/text', { project: o.id, path: t.path })).catch((error) => { toast(error.message, true); return null; });
  if (got) openSheet(t.title, h('div', { class: 'stack' }, h('p', { class: 'soft small mono' }, t.shown || t.path), h('div', { class: 'text' }, got.text || 'This file is empty.')));
}
const pictures = new Map();
function picture(o, a, before = false) {
  const key = `${a.path}|${a.at}|${a.bytes}|${before}`;
  if (!pictures.has(key)) {
    pictures.set(key, fetch(query('/api/file', { project: o.id, path: a.path, before: before ? '1' : '' }), { headers: { 'X-Overseer-Token': token } }).then(async (r) => (r.ok ? URL.createObjectURL(await r.blob()) : '')).catch(() => ''));
    if (pictures.size > 240) { const [oldest, url] = pictures.entries().next().value; pictures.delete(oldest); url.then((u) => u && URL.revokeObjectURL(u)); }
  }
  return pictures.get(key);
}
function filled(o, a, before) {
  const pic = h('div', { class: 'pic' });
  if (!a.type.startsWith('image/')) { pic.append(icon(a.type.startsWith('video/') ? 'i-play' : 'i-sound')); return pic; }
  const img = h('img', { alt: before ? `${a.name}, before` : a.name, decoding: 'async' });
  img.addEventListener('error', () => pic.replaceChildren(h('span', { class: 'soft small' }, 'Can’t be shown')));
  picture(o, a, before).then((url) => { if (url) { img.src = url; pic.append(img); } else pic.append(h('span', { class: 'soft small' }, before ? 'No earlier version' : 'No longer there')); });
  return pic;
}
function asset(o, a) {
  const change = { A: 'New', M: 'Changed', D: 'Deleted' }[a.change];
  return h('button', { class: 'asset', 'data-k': a.path, title: `${a.folder}/${a.name}`, onclick: () => showAsset(o, a) }, filled(o, a, false), h('b', {}, a.name), h('span', { class: 'soft small' }, [change, size(a.bytes)].filter(Boolean).join(' · ')));
}
async function showAsset(o, a) {
  const facts = h('p', { class: 'soft small' }, `${a.folder} · ${size(a.bytes)} · ${clock(a.at)}`);
  if (a.type.startsWith('video/')) { const clip = { ref: a.path, name: a.name }; watch(o, [clip], clip); return; }
  if (!a.type.startsWith('image/')) { const url = await picture(o, a); openSheet(a.name, h('div', { class: 'stack' }, facts, h('audio', { controls: true, src: url }))); return; }
  openSheet(a.name, h('div', { class: 'stack' }, facts, h('div', { class: 'compare' }, a.before ? h('figure', {}, h('figcaption', {}, 'Before'), filled(o, a, true)) : '', h('figure', {}, a.before ? h('figcaption', {}, 'After') : '', filled(o, a, false)))));
}
// The question after the one that was answered, as they stand in the overview. After the last one, the first of those that were passed over.
function asksNext(o, after) {
  const all = needsOf(o).filter((n) => n.verb === 'Answer');
  return all.find((n) => after.includes(n.key)) || all[0];
}
// A decision, or the question of a story, with what it is about in view. `whole` is in a window of its own, with every picture.
function question(o, d, whole) {
  const key = `ask/${o.id}/${d.id}`;
  const own = d.options.length && !d.story ? '' : h('button', { class: 'btn own', onclick: () => send('') }, icon('i-send'), d.options.length ? 'Send what I wrote' : 'Send');
  const wrote = () => { if (d.story) own.disabled = !note.value.trim(); };
  const note = h('textarea', { placeholder: d.story ? 'Add a note, or answer in your own words' : d.options.length ? 'Add a note (optional)' : 'Your answer', 'aria-label': `Note for ${d.title}`, 'data-k': `${key}-note`, maxLength: d.story ? 4000 : 10000, oninput: () => { drafts.set(key, note.value); wrote(); } });
  note.value = drafts.get(key) || '';
  wrote();
  const chosen = drafts.get(`${key}/pieces`) || new Map();
  const send = async (option) => {
    const both = (name, id) => (name === id || !name ? id : `${name} (${id})`);
    const pieces = [...chosen].map(([id, [name, version, label]]) => `${both(name, id)}: ${both(label, version)}`);
    const said = [note.value.trim(), pieces.length ? `Chosen: ${pieces.join('; ')}.` : ''].filter(Boolean).join('\n');
    const all = [own, ...picks].filter((button) => button && !button.disabled);
    for (const button of all) button.disabled = true; // one press is one answer
    const mine = d.story ? `story-${d.story}` : `ask-${d.id}`, before = needsOf(o).map((n) => n.key);
    const saved = await (d.story ? reply(o, d.story, said, option, d) : act(() => call('/api/answer', { project: o.id, id: d.id, option, note: said, question: d.question }).then((r) => settle(o, d, said || option, r)), (r) => r.warning || 'Saved. The next turn will see it.'));
    if (!saved) { for (const button of all) button.disabled = false; return; }
    drafts.delete(key);
    drafts.delete(`${key}/pieces`);
    hush();
    const now = data.overview?.id === o.id && data.overview;
    const next = now && sheet.open && ((d.more && needsOf(now).find((n) => n.key === mine)) || asksNext(now, before.slice(before.indexOf(mine))));
    if (!next) { sheet.close(); return; }
    next.press();
    const body = sheet.lastElementChild;
    body.inert = true; // a second tap was meant for the question before
    setTimeout(() => { body.inert = false; }, 700);
  };
  const pictures = h('div', { class: 'media' });
  const picks = d.options.map((option) => h('button', { class: d.recommended === option.id ? 'pick best' : 'pick', title: d.recommended === option.id && 'Recommended', 'data-k': `${key}-${option.id}`, onclick: () => send(option.id) }, !option.text ? h('b', {}, option.id) : /^[\p{L}\d]{1,2}$/u.test(option.id) ? h('b', {}, `${option.id}. `) : '', option.text));
  const choices = h('div', { class: 'choices' }, picks.map((button) => h('div', {}, button)));
  if (d.media) {
    pictures.append(h('p', { class: 'empty' }, 'Loading what it shows'));
    mediaOf(o, d).then((got) => {
      const count = got.groups.reduce((n, g) => n + g.pieces.length, 0);
      const gone = new Set(got.gone);
      const pick = (piece, version, label) => { if (chosen.get(piece.id)?.[1] === version) chosen.delete(piece.id); else chosen.set(piece.id, [piece.name || piece.id, version, label]); drafts.set(`${key}/pieces`, chosen); };
      if (!got.groups.length && !Object.keys(got.options).length) pictures.replaceChildren(h('p', { class: 'empty' }, 'What it shows can’t be found on this computer.'));
      else if (whole || count <= 1) pictures.replaceChildren(...got.groups.map((g) => group(o, g, gone, chosen, pick)));
      else {
        const [g] = got.groups;
        const look = () => openSheet(d.title, h('div', { class: 'whole' }, question(o, d, true)));
        const some = got.groups.flatMap((each) => each.pieces).filter((p) => p.versions.some((v) => v.image)).slice(0, 8);
        const clips = got.groups.some((each) => each.pieces.some((p) => p.versions.some((v) => v.video)));
        pictures.replaceChildren(some.length ? h('div', { class: 'strip', 'data-scroll': key }, some.map((p) => h('button', { class: 'asset', onclick: look }, still(o, p.versions.findLast((v) => v.image).image, p.name), h('b', {}, p.name)))) : group(o, { ...g, pieces: g.pieces.slice(0, 1) }, gone, chosen, pick),
          h('button', { class: 'btn', 'data-k': `${key}-look`, onclick: look }, icon(some.length ? 'i-search' : clips ? 'i-play' : 'i-sound'), some.length ? `Look at all ${count}, side by side` : `${clips ? 'Watch' : 'Hear'} all ${count}`));
      }
      // From the clip of one answer you go to that of another, and choose there
      const clips = d.options.flatMap((option) => (got.options[option.id] || []).filter((v) => v.video && !gone.has(v.video)).map((v) => {
        const short = /^[\p{L}\d]{1,2}$/u.test(option.id) || !option.text ? option.id : '';
        return { shown: v, ref: v.video, name: [short && option.text ? `${short}. ${option.text}` : option.text || short, v.label].filter(Boolean).join(' · '), mark: short || option.text, take: () => ({ text: short ? `Choose ${short}` : 'Choose this', press: () => { zoom.close(); send(option.id); } }) };
      }));
      picks.forEach((button, i) => { const shown = got.options[d.options[i].id]; if (shown) { choices.classList.add('pictured'); button.before(versions(o, { name: d.options[i].text || d.options[i].id, versions: shown }, gone, null, null, clips)); } });
    }).catch((error) => pictures.replaceChildren(h('p', { class: 'bad small' }, error.message === 'gone' ? 'The panel is closed.' : error.message)));
  }
  return [d.context ? h('p', { class: 'small' }, d.context) : '', pictures, h('div', { class: whole ? 'verdict' : '' }, d.why ? h('p', { class: 'small' }, `Why the recommendation: ${d.why}`) : '', h('div', { class: 'say plain' }, note), choices, own)].filter(Boolean);
}
const galleries = new Map();
function mediaOf(o, d) {
  const key = `${o.id}/${d.id}/${d.question}`;
  if (!galleries.has(key)) {
    galleries.set(key, call(query('/api/media', d.story ? { project: o.id, story: d.story, question: d.more === undefined ? '' : d.question } : { project: o.id, id: d.id })));
    galleries.get(key).catch(() => galleries.delete(key));
    setTimeout(() => galleries.delete(key), 120000); // the files may change while the question is open
  }
  return galleries.get(key);
}
function group(o, g, gone, chosen, pick) {
  return h('div', { class: 'group' }, g.title ? h('h3', {}, g.title) : '', g.now.length ? h('div', { class: 'piece' }, h('h4', {}, 'As it is now'), versions(o, { name: 'As it is now', versions: g.now }, gone)) : '',
    g.pieces.map((p) => h('div', { class: 'piece' }, p.name ? h('h4', {}, p.name) : '', p.text ? h('p', { class: 'small soft' }, p.text) : '', versions(o, p, gone, chosen, pick))));
}
// The versions of one thing next to each other, to compare them and, when it is a choice, to pick one
function versions(o, piece, gone, chosen, pick, clips) {
  const row = h('div', { class: 'versions' });
  const marks = [];
  clips ||= piece.versions.filter((v) => v.video && !gone.has(v.video)).map((v) => ({
    shown: v, ref: v.video, name: [piece.name, v.label].filter(Boolean).join(' · '), mark: v.label || v.id,
    take: !piece.choose || !pick ? null : () => { const on = chosen.get(piece.id)?.[1] === v.id; return { text: on ? 'Chosen' : 'Choose', on, press: () => { pick(piece, v.id, v.label); mark(); } }; },
  }));
  const mark = () => marks.forEach(([button, id]) => { const on = chosen.get(piece.id)?.[1] === id; button.setAttribute('aria-pressed', String(on)); button.lastChild.textContent = on ? 'Chosen' : id === piece.suggested ? 'Choose (suggested)' : 'Choose'; });
  for (const v of piece.versions) {
    const name = [piece.name, v.label].filter(Boolean).join(', ');
    const choose = piece.choose && pick ? h('button', { class: 'btn', 'aria-label': `Choose ${name}`, onclick: () => { pick(piece, v.id, v.label); mark(); } }, h('span', {}, '')) : '';
    if (choose) marks.push([choose, v.id]);
    row.append(h('figure', { class: v.image || v.video ? '' : 'heard' }, v.label ? h('figcaption', { class: 'small soft' }, v.label) : '', v.image ? (gone.has(v.image) ? h('p', { class: 'empty small' }, 'The file is gone') : h('button', { class: 'zoomer', 'aria-label': `Enlarge: ${name}`, onclick: () => enlarge(o, piece, v) }, still(o, v.image, name))) : '',
      v.video ? (gone.has(v.video) ? h('p', { class: 'empty small' }, 'The file is gone') : clipTile(o, clips, clips.find((c) => c.shown === v))) : '',
      v.sounds.map(([label, ref]) => (gone.has(ref) ? h('p', { class: 'empty small' }, 'The file is gone') : player(o, ref, label || (v.sounds.length > 1 || v.image || v.video ? 'Play' : v.label || 'Play'), name))), choose));
  }
  if (chosen) mark();
  return row;
}
// A picture that is fetched when it comes into view: a decision may have a hundred
const near = new IntersectionObserver((seen) => { for (const { isIntersecting, target } of seen) if (isIntersecting) { near.unobserve(target); target.load(); } }, { rootMargin: '300px' });
function still(o, ref, alt) {
  const pic = h('div', { class: 'pic' });
  pic.load = () => picture(o, { path: ref, at: 0, bytes: 0 }).then((url) => pic.replaceChildren(url ? h('img', { alt: alt || '', decoding: 'async', src: url }) : h('span', { class: 'soft small' }, 'Can’t be shown')));
  near.observe(pic);
  return pic;
}
const zoom = document.getElementById('zoom');
zoom.addEventListener('click', (event) => { if (!event.target.closest('.row, video')) zoom.close(); });
// The versions take the same place, so that going from one to the other shows what changed
function enlarge(o, piece, version) {
  const list = piece.versions.filter((v) => v.image);
  const show = (v) => {
    const pic = h('div', { class: 'big' });
    picture(o, { path: v.image, at: 0, bytes: 0 }).then((url) => pic.append(url ? h('img', { alt: `${piece.name}, ${v.label}`, src: url }) : 'Can’t be shown'));
    zoom.replaceChildren(pic, h('div', { class: 'row' }, h('b', {}, piece.name), h('div', { class: 'acts' }, list.length > 1 ? list.map((each) => h('button', { class: 'btn', 'aria-pressed': String(each === v), onclick: () => show(each) }, each.label || each.id)) : '', h('button', { class: 'btn bare', 'aria-label': 'Close', onclick: () => zoom.close() }, icon('i-close')))));
  };
  show(version);
  zoom.showModal();
}
zoom.addEventListener('close', () => zoom.replaceChildren()); // a clip stops
// A clip has an address of its own, from which it plays at once. One that is only in git is fetched whole.
const clipsOf = new Map();
function clipOf(o, ref) {
  if (!clipsOf.has(ref)) {
    clipsOf.set(ref, call(query('/api/clip', { project: o.id, path: ref })).catch(() => ({ url: '', seconds: null, sound: null })));
    setTimeout(() => clipsOf.delete(ref), 120000); // the file may change while the page is open
  }
  return clipsOf.get(ref);
}
// What a phone does not play, or only at home, it gets as a copy that the panel makes. "" when there is none
const forPhone = (about) => touch.matches && about.copies && (about.plain === false || about.heavy);
async function copyOf(o, ref, wanted) {
  while (wanted()) {
    const { copy, making } = await call(query('/api/clip', { project: o.id, path: ref, copy: 1 })).catch(() => ({}));
    if (copy || !making) return copy || '';
    await new Promise((done) => setTimeout(done, 1000));
  }
  return '';
}
const lasts = (seconds) => `${Math.floor(Math.round(seconds) / 60)}:${String(Math.round(seconds) % 60).padStart(2, '0')}`;
const silent = () => [icon('i-mute'), 'No sound'];
function clipTile(o, clips, clip) {
  const pic = h('div', { class: 'pic clip' }, h('span', { class: 'playing' }, icon('i-play')));
  const twin = clips.slice(0, clips.indexOf(clip)).find((c) => c.ref === clip.ref);
  const facts = h('p', { class: 'lengths small soft' }, twin ? `The same clip as ${twin.mark}` : '');
  pic.load = async () => {
    const about = await clipOf(o, clip.ref);
    const { url, seconds, sound } = about;
    // A moment from inside it: many begin in black
    const still = (from) => { if (from) pic.prepend(h('video', { src: `${from}#t=${((seconds || 5) / 5).toFixed(1)}`, preload: 'metadata', muted: true, playsinline: true, tabindex: '-1', 'aria-hidden': 'true', onerror: (event) => event.target.remove() })); };
    if (forPhone(about)) copyOf(o, clip.ref, () => pic.isConnected).then((copy) => still(copy || url)); // it is ready by the time you open it
    else still(url);
    facts.prepend(...[seconds ? h('span', { class: 'num' }, lasts(seconds)) : '', sound === false ? h('span', { class: 'mute' }, silent()) : ''].filter(Boolean));
  };
  near.observe(pic);
  return h('div', { class: 'clipped' }, h('button', { class: 'zoomer', 'aria-label': `Watch: ${clip.name}`, onclick: () => watch(o, clips, clip) }, pic), facts);
}
function watch(o, clips, first) {
  hush();
  const show = (clip) => {
    const place = h('div', { class: 'big' }, h('p', { class: 'empty' }, 'Loading the clip'));
    const mute = h('p', { class: 'mute small soft', role: 'status' });
    const original = h('button', { class: 'btn', hidden: true, onclick: () => play(false, 'as it is') }, 'Play the original');
    const take = clip.take?.();
    zoom.replaceChildren(place, h('div', { class: 'row' }, h('div', { class: 'titled' }, h('b', {}, clip.name), mute), h('div', { class: 'acts' },
      clips.length > 1 ? h('div', { class: 'seg', role: 'group', 'aria-label': 'Clips' }, clips.map((each) => h('button', { 'aria-pressed': String(each === clip), 'data-k': `clip-${each.mark}`, onclick: () => show(each) }, each.mark))) : '',
      original, take ? h('button', { class: `btn${take.on === undefined ? ' main of-overseer' : ''}`, 'aria-pressed': take.on === undefined ? null : String(take.on), onclick: () => { take.press(); if (zoom.open) show(clip); } }, take.text) : '',
      h('button', { class: 'btn bare', 'aria-label': 'Close', onclick: () => zoom.close() }, icon('i-close')))));
    const play = async (again, how) => {
      const about = await clipOf(o, clip.ref);
      const { url, sound } = about;
      const light = how ? how === 'copy' : forPhone(about);
      const here = () => zoom.open && place.isConnected;
      if (light) place.replaceChildren(h('p', { class: 'empty', role: 'status' }, 'Making a copy that plays here. It takes a moment, and only the first time.'));
      const copy = light ? await copyOf(o, clip.ref, here) : '';
      if (!here()) return;
      const from = copy || url || await picture(o, { path: clip.ref, at: 0, bytes: 0 });
      // The panel gives other addresses after it was closed and opened again
      const cannot = () => {
        if (url && !again && !(about.plain === false && !copy)) { clipsOf.delete(clip.ref); play(true, how); }
        else if (!light && about.copies) play(false, 'copy');
        else place.replaceChildren(h('div', { class: 'empty' }, h('p', {}, 'This clip can’t be played on this device.'), h('p', { class: 'small' }, about.plain === false ? `It is in a format for computers.${about.copies ? '' : ' With ffmpeg on the computer that runs Overseer, the panel makes a copy that plays here.'}` : 'Its file may be damaged, or in a format that this browser does not know.')));
      };
      if (!from) { cannot(); return; }
      mute.replaceChildren(...[sound === false ? [icon('i-mute'), 'This clip was made without sound'] : [], copy ? [sound === false ? ' · ' : '', 'A light copy for this device'] : []].flat().filter(Boolean));
      original.hidden = !copy || about.plain === false;
      place.replaceChildren(h('video', { controls: true, autoplay: true, playsinline: true, 'aria-label': clip.name, src: from, onerror: cannot }));
    };
    play();
  };
  show(first);
  zoom.showModal();
}
let playing = null; // one sound at a time
function hush() { if (playing) { playing.sound.pause(); playing.button.setAttribute('aria-pressed', 'false'); playing.button.replaceChild(icon('i-play'), playing.button.firstChild); playing = null; } }
function player(o, ref, label, name) {
  const button = h('button', { class: 'btn play', 'aria-pressed': 'false', 'aria-label': `Play ${name}${label === 'Play' ? '' : `, ${label}`}`, onclick: async () => {
    const same = playing?.button === button;
    hush();
    if (same) return;
    const url = await picture(o, { path: ref, at: 0, bytes: 0 });
    if (!url) { toast('This sound can’t be played', true); return; }
    hush();
    const mine = { button, sound: new Audio(url) };
    playing = mine;
    button.setAttribute('aria-pressed', 'true');
    button.replaceChild(icon('i-pause'), button.firstChild);
    mine.sound.addEventListener('ended', () => { if (playing === mine) hush(); });
    mine.sound.play().catch(() => { if (playing === mine) { hush(); toast('This sound can’t be played', true); } });
  } }, icon('i-play'), label);
  return button;
}

// --- What a commit changed
async function showCommit(o, c) {
  const got = await call(query('/api/commit', { project: o.id, sha: c.sha })).catch((error) => { toast(error.message, true); return null; });
  if (!got) return;
  const state = c.waiting ? 'To review' : c.pushed === false ? 'Not pushed' : c.pushed ? 'Pushed' : '';
  const total = got.files.reduce(([a, r], f) => [a + (f.added || 0), r + (f.removed || 0)], [0, 0]);
  openSheet(got.subject, h('div', { class: 'stack' }, h('p', { class: 'soft small' }, [`${c.sha.slice(0, 7)}`, clock(c.at), state, plural(got.files.length, 'file')].filter(Boolean).join(' · '), ' · ', h('b', { class: 'plus' }, `+${total[0]}`), ' ', h('b', { class: 'minus' }, `−${total[1]}`)), got.body ? h('p', { class: 'answer small' }, got.body) : '',
    h('div', {}, got.files.map((f, i) => {
      const box = h('details', { class: 'file', open: got.files.length <= 3 && i < 3, ontoggle: () => fill() }, h('summary', {}, h('span', { class: 'mono small' }, f.path), h('span', { class: 'small num' }, f.added === null ? 'binary' : [h('b', { class: 'plus' }, `+${f.added}`), ' ', h('b', { class: 'minus' }, `−${f.removed}`)])));
      const fill = () => {
        if (!box.open || box.children.length > 1) return;
        const shown = [['Before', f.before], ['After', f.after]].filter(([, ref]) => ref);
        if (f.type) box.append(f.type.startsWith('image/') ? versions(o, { name: f.path.split('/').pop(), versions: shown.map(([label, ref]) => ({ id: label, label, image: ref, sounds: [] })) }, new Set()) : versions(o, { name: f.path, versions: shown.map(([label, ref]) => (f.type.startsWith('video/') ? { id: label, label, image: '', video: ref, sounds: [] } : { id: label, label, image: '', sounds: [['', ref]] })) }, new Set()));
        if (f.patch) box.append(diff(f.patch));
        if (f.cut) box.append(h('p', { class: 'soft small' }, 'The rest is too long to show here.'));
        if (!f.type && !f.patch) box.append(h('p', { class: 'soft small' }, f.added === null ? 'Not text, so its changes can’t be shown.' : 'Nothing to show: only its name or mode changed.'));
      };
      fill();
      return box;
    }))));
}
function diff(patch) {
  return h('div', { class: 'diff', tabindex: '0' }, patch.split('\n').filter((line) => !line.startsWith('\\')).map((line) => h('div', { class: { '+': 'plus', '-': 'minus', '@': 'at' }[line[0]] || '' }, line.startsWith('@@') ? line.replace(/^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@/, 'Line $1') : line || ' ')));
}

// --- Alerts on this device, also while the page is closed
const alerts = { on: false, offer: false, busy: false, trouble: '', test: '', took: null, able: Boolean(isSecureContext && navigator.serviceWorker && window.PushManager && window.Notification) };
const packed = (buffer) => btoa(String.fromCharCode(...new Uint8Array(buffer))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
const unpacked = (text) => Uint8Array.from(atob(text.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0));
async function subscription() { return (await navigator.serviceWorker.getRegistration())?.pushManager.getSubscription(); }
const tellPanel = (action, sub) => call('/api/alerts', { action, endpoint: sub.endpoint, secret: packed(sub.getKey('auth')) });
async function lookAtAlerts() {
  if (!alerts.able) return;
  const sub = Notification.permission === 'granted' ? await subscription() : null;
  if (sub) await tellPanel('on', sub); // the panel may have lost its list
  alerts.on = Boolean(sub);
  alerts.offer = !sub && Notification.permission !== 'denied' && !remembered('overseer-no-alerts');
  // The page was closed before the browser was done
  if (!sub && Notification.permission === 'granted' && remembered('overseer-alerts-asked')) beginAlerts(true);
}
const PATIENCE = 150;
async function turnOn(again) {
  if (await Notification.requestPermission() !== 'granted') throw new Error('Alerts are blocked for this page. Allow them in the settings of the browser.');
  remembered('overseer-alerts-asked', '1');
  remembered('overseer-no-alerts', '');
  await Promise.race([subscribe(again), new Promise((_, reject) => { setTimeout(() => reject(new Error('The browser did not answer. Check that this device is online and try again. In Brave, turn on “Use Google services for push messaging” in its privacy settings first.')), PATIENCE * 1000); })]);
  remembered('overseer-alerts-asked', '');
}
const drawAlerts = () => { if (sheet.open && sheet.querySelector('[data-k="alerts-sheet"]')) showAlerts(); };
// A push service also takes messages for a registration that wakes nothing. A device that wakes asks the panel what to show.
const ARRIVAL = 45;
async function sendTest(sub) {
  const { at } = await tellPanel('test', sub);
  follow(sub, at);
}
async function follow(sub, at) {
  const end = Date.now() + ARRIVAL * 1000;
  alerts.test = 'sent';
  drawAlerts();
  for (let seen = 0; alerts.test === 'sent'; drawAlerts()) {
    await new Promise((r) => { setTimeout(r, 1000); });
    const late = Date.now() > end; // before the question: a page that slept asks once more
    seen = await tellPanel('asked', sub).then((reply) => { alerts.took = reply.took; return reply.at; }, () => seen);
    if (!alerts.on) alerts.test = '';
    else if (seen >= at) alerts.test = 'here';
    else if (late) alerts.test = 'lost';
  }
}
async function beginAlerts(quiet) {
  if (alerts.busy) return;
  Object.assign(alerts, { busy: true, trouble: '', test: '' });
  drawAlerts();
  try {
    await turnOn(quiet);
    toast('Alerts are on. The first one is on its way.');
  } catch (error) {
    alerts.trouble = error.message === 'gone' ? 'The panel is closed. Run `overseer panel` on your computer and try again.' : error.message;
    if (!sheet.open && !quiet) toast(alerts.trouble, true);
  }
  alerts.busy = false;
  drawAlerts();
  draw();
}
async function subscribe(again) {
  const { key } = await call('/api/alerts');
  const { pushManager } = await navigator.serviceWorker.ready;
  const options = { userVisibleOnly: true, applicationServerKey: unpacked(key) };
  // The browser may still be at what the closed page asked for, and a second request at the same time leaves a dead one
  for (let n = 0; again && n < 30 && !(await pushManager.getSubscription()); n += 1) await new Promise((r) => { setTimeout(r, 1000); });
  let sub = await pushManager.subscribe(options).catch(async (error) => {
    const old = await pushManager.getSubscription(); // made with the key of another panel
    if (!old) throw new Error(`This browser could not turn alerts on: ${error.message}`);
    await old.unsubscribe();
    return pushManager.subscribe(options);
  });
  await tellPanel('on', sub);
  let sent;
  try {
    sent = await tellPanel('test', sub);
  } catch { // the push service does not know it: once more, from the beginning
    await sub.unsubscribe();
    sub = await pushManager.subscribe(options);
    await tellPanel('on', sub);
    sent = await tellPanel('test', sub).catch(async (error) => {
      await tellPanel('off', sub);
      await sub.unsubscribe();
      throw error;
    });
  }
  Object.assign(alerts, { on: true, offer: false });
  follow(sub, sent.at);
}
async function turnOff() {
  const sub = await subscription();
  if (sub) { await tellPanel('off', sub); await sub.unsubscribe(); }
  remembered('overseer-no-alerts', '1');
  Object.assign(alerts, { on: false, test: '' });
}
const PRIVACY = 'To wake this device, an empty message goes through the maker of the browser, such as Google. No project name and no text is in it: the device gets those from your computer.';
function alertsOffer() {
  return h('div', { class: 'nudge' }, icon('i-bell'), h('p', { class: 'soft small' }, 'Get a nudge for these, also with this page closed. ', h('button', { class: 'text-button', 'data-k': 'alerts-more', onclick: showAlerts }, 'Set up')),
    h('button', { class: 'btn bare', title: 'No thanks', 'aria-label': 'No thanks', 'data-k': 'alerts-no', onclick: () => { remembered('overseer-no-alerts', '1'); alerts.offer = false; draw(); } }, icon('i-close')));
}
const TEST = {
  sent: 'A test is on its way. It may take up to half a minute.',
  here: 'The test reached this device. If you saw nothing, allow notifications for this app in the settings of the device.',
  lost: 'The test did not reach this device. Set alerts up again, which gives the device a new address. If that does not help, let the browser show notifications and run in the background, in the settings of the device.',
};
// How long the last alert was on its way. A phone that saves battery holds it back
const tookOf = (seconds) => (typeof seconds !== 'number' ? '' : seconds < 60 ? h('p', { class: 'soft small' }, `The last alert was here ${seconds < 2 ? 'at once' : `after ${span(seconds)}`}.`)
  : h('p', { class: 'note' }, `The last alert was on its way for ${span(seconds)}. A device that saves battery holds alerts back. On Android, open the settings of your browser app, then Battery, and choose Unrestricted.`));
async function openAlerts() {
  showAlerts();
  const sub = alerts.on && await subscription();
  if (!sub) return;
  alerts.took = await tellPanel('asked', sub).then((reply) => reply.took, () => null);
  drawAlerts();
}
// What the device still shows from before says nothing new to somebody who looks at the panel
const clearAlerts = async () => { for (const old of await (await navigator.serviceWorker?.getRegistration())?.getNotifications?.() || []) old.close(); };
function showAlerts() {
  const change = async (work, done) => { await act(work, done); if (sheet.open) showAlerts(); };
  const blocked = alerts.able && Notification.permission === 'denied';
  openSheet('Alerts on this device', h('div', { class: 'stack', 'data-k': 'alerts-sheet' }, h('p', {}, 'Overseer tells you when a decision is waiting for you, when an agent answers you, when it needs a login, when a run ends, when a run looks stuck, and when it used a free reset that was about to expire. It works with this page closed, while the panel is open on your computer. While you are at the panel on any device, it stays quiet.'), h('p', { class: 'soft small' }, PRIVACY),
    !alerts.able ? h('p', { class: 'note' }, 'This browser can’t show alerts here. They need an address with https, or the panel on the computer it runs on. On an iPhone, add the page to the home screen first.')
      : blocked ? h('p', { class: 'note' }, 'Alerts are blocked for this page. Allow them in the settings of the browser, then come back here.')
        : alerts.on ? [alerts.test ? h('p', { class: `note${alerts.test === 'lost' ? '' : ' calm'}`, role: alerts.test === 'lost' ? 'alert' : 'status' }, TEST[alerts.test]) : '', alerts.test === 'sent' ? '' : tookOf(alerts.took),
          h('div', { class: 'acts' }, alerts.test === 'lost' ? h('button', { class: 'btn main of-overseer', onclick: async () => { if (await act(async () => { await turnOff(); return true; })) beginAlerts(false); } }, icon('i-bell'), 'Set up again') : '',
            h('button', { class: 'btn', disabled: alerts.test === 'sent', onclick: () => act(async () => sendTest(await subscription())) }, alerts.test === 'lost' ? '' : icon('i-bell'), 'Send a test'), h('button', { class: 'btn bare', onclick: () => change(turnOff, 'Alerts are off on this device') }, 'Turn off'))]
          : [alerts.trouble ? h('p', { class: 'note', role: 'alert' }, alerts.trouble) : '', alerts.busy ? h('p', { class: 'note calm', role: 'status' }, 'Turning on. The first time, the browser may take up to a minute to answer. You can close this window: it goes on.') : '',
            h('div', { class: 'acts' }, h('button', { class: 'btn main of-overseer', disabled: alerts.busy, onclick: () => beginAlerts(false) }, icon('i-bell'), alerts.busy ? 'Turning on' : alerts.trouble ? 'Try again' : 'Turn on'))]));
}
const sheet = document.getElementById('sheet');
// `low` comes from the bottom on a phone, and `beside` stands next to what opened it on a computer
function openSheet(title, content, cls = '') {
  if (!content.querySelector?.('.comments')) reading = null;
  sheet.className = cls;
  sheet.replaceChildren(h('header', {}, h('h2', { id: 'sheet-title', tabindex: '-1', autofocus: true }, title), h('button', { class: 'btn bare', 'aria-label': 'Close', onclick: () => sheet.close() }, icon('i-close'))), h('div', {}, content));
  if (!sheet.open) sheet.showModal();
  sheet.scrollTop = 0;
}
sheet.addEventListener('click', (event) => { if (event.target === sheet) sheet.close(); });
sheet.addEventListener('close', () => { reading = null; hush(); });

addEventListener('hashchange', () => { readRoute(); refresh(); });
readRoute();
await loadArt();
ready = true;
navigator.serviceWorker?.register('/worker.js').catch(() => {}); // a browser that refuses it shows its own page when the panel is closed
setTimeout(connecting, 400); // most of the time the answer is there before that
await refresh();
lookAtAlerts().then(draw).catch(() => {});
if (!document.hidden) clearAlerts().catch(() => {});
let beat = 0; // a tab in the background keeps its title and its sign up to date, at a slower pace
setInterval(() => { beat += 1; if (!document.hidden || beat % 6 === 0) refresh(); }, POLL_MS);
document.addEventListener('visibilitychange', () => { if (document.hidden) return; touched = Date.now(); unheard = 0; clearAlerts().catch(() => {}); if (busy) asking.abort('back'); refresh(); });
