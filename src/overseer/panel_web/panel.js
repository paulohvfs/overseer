// The panel. What agents write is only ever put in the page as text, never as markup.

const POLL_MS = 1500;
const EPITAPHS = { claude: 'It was absolutely right.', codex: 'It croaked.', antigravity: 'Gravity won.' };
const AGENTS = { claude: 'Claude', codex: 'Codex', antigravity: 'Antigravity' };
const ROLES = {
  chat: 'Assistant', implement: 'Builder', implement_strong: 'Heavy lifter', review: 'Reviewer', re_review: 'Second look',
  final_review: 'Final judge', visual: 'Photographer', explore: 'Explorer', investigate: 'Detective',
};
const ROLE_HELP = {
  chat: 'Answers questions and does small tasks.', implement: 'Builds the next piece of the plan.', implement_strong: 'Takes on risky work and earlier failures.',
  review: 'Checks another agent’s commit, then approves it or sends it back.', re_review: 'Checks that the fixes solve what the review found.', final_review: 'Reviews a finished block of work.',
  visual: 'Takes screenshots and judges how it looks.', explore: 'Explores the code without changing it.', investigate: 'Digs into a bug or a design question.',
};
const DOING = {
  chat: 'Answering you', implement: 'Building', implement_strong: 'Building a hard part', review: 'Reviewing', re_review: 'Checking the fixes', final_review: 'Final review',
  visual: 'Checking the look', explore: 'Exploring', investigate: 'Investigating',
};
const EFFORTS = { low: 'Low', medium: 'Medium', high: 'High', xhigh: 'Extra high', max: 'Maximum' };
const KINDS = { read: 'Read', search: 'Searched', edit: 'Edited', test: 'Ran checks', build: 'Built', run: 'Ran commands', git: 'Used git', web: 'Browsed the web', agent: 'Used helpers', skill: 'Used skills' };
const TABS = [['story', 'Story'], ['commands', 'Commands'], ['assets', 'Assets'], ['answer', 'Answer'], ['roles', 'Roles and effort'], ['skills', 'Skills'], ['instructions', 'Instructions']];

// --- The key in the address that Overseer opened. It leaves the address bar, and this browser keeps it: the bare address is enough later.
const told = new URLSearchParams(location.hash.slice(1));
const given = told.get('token');
let token = given || '';
try {
  if (given) localStorage.setItem('overseer-panel', given);
  else token = localStorage.getItem('overseer-panel') || '';
} catch { /* The browser blocks storage: a reload asks for the address again. */ }
if (given) history.replaceState(null, '', location.pathname + (told.get('project') ? `#/${told.get('project')}` : ''));

async function call(path, body) {
  const options = { headers: { 'X-Overseer-Token': token } };
  if (body) Object.assign(options, { method: 'POST', body: JSON.stringify(body), headers: { ...options.headers, 'Content-Type': 'application/json' } });
  const reply = await fetch(path, options).catch(() => null);
  if (!reply) throw new Error('gone');
  const data = await reply.json().catch(() => ({}));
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
const now = () => Date.now() / 1000;
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
function span(seconds) {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min${s < 600 ? ` ${s % 60} s` : ''}`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
  return plural(Math.floor(s / 86400), 'day');
}
function clock(at) {
  const date = new Date(at * 1000);
  const time = date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
  return date.toDateString() === new Date().toDateString() ? time : `${date.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' })} ${time}`;
}
const size = (bytes) => (bytes < 1024 ? `${bytes} B` : bytes < 1048576 ? `${Math.round(bytes / 1024)} KB` : `${(bytes / 1048576).toFixed(1)} MB`);
const timer = (since) => (since ? h('span', { class: 'num', 'data-since': String(since) }, span(now() - since)) : '');
setInterval(() => { for (const node of document.querySelectorAll('[data-since]')) node.textContent = span(now() - Number(node.dataset.since)); }, 1000);

function toast(text, bad = false) {
  const node = h('div', { class: `toast${bad ? ' bad' : ''}` }, text);
  document.getElementById('toasts').append(node);
  setTimeout(() => node.remove(), bad ? 9000 : 4500);
}
async function act(work, done) {
  try {
    const result = await work();
    if (done) toast(typeof done === 'function' ? done(result) : done);
    await refresh();
    return result;
  } catch (error) {
    toast(error.message === 'gone' ? 'The panel is closed. Run `overseer panel` to open it again.' : error.message, true);
    return null;
  }
}

// Draws a part of the page again only when what it shows changed, so that animations, focus and selections last.
const painted = new WeakMap();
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

// --- Mascots: the animal is the agent, what it wears and holds is the role
const art = {};
async function loadArt() {
  const names = ['claude', 'codex', 'antigravity', 'other', 'overseer', 'gear', 'icons', 'scene'];
  await Promise.all(names.map(async (name) => {
    const text = await (await fetch(`/art/${name}.svg`)).text();
    art[name] = document.importNode(new DOMParser().parseFromString(text, 'image/svg+xml').documentElement, true);
  }));
  document.getElementById('art').append(art.icons);
}
function gear(id) {
  const part = art.gear.querySelector(`#${id}`)?.cloneNode(true);
  part?.removeAttribute('id');
  return part || '';
}
function drawing(agent, role, state, buried) {
  const svg = art[agent in AGENTS ? agent : 'other'].cloneNode(true);
  const asleep = state === 'resting';
  const hat = state === 'gone' ? 'halo' : asleep ? 'sleep' : role;
  if (hat) svg.querySelector(`[data-slot="${hat === 'chat' ? 'ears' : 'hat'}"]`)?.append(gear(`hat-${hat}`));
  if (buried) svg.append(gear('grave'));
  if (role && !asleep) svg.querySelector('[data-slot="tool"]')?.append(gear(`tool-${role}`));
  return svg;
}
function mascot(agent, { role = '', state = 'ready', still = false } = {}) {
  const classes = ['mascot', state === 'resting' && 'asleep', state === 'gone' && 'gone', (state === 'away' || state === 'left_out') && 'away', state === 'working' && `works does-${role}`, still && 'still'];
  return h('span', { class: classes.filter(Boolean).join(' ') }, drawing(agent, role, state, state === 'gone'));
}
function face(agent, { role = '', state = '', tiny = false } = {}) {
  if (!agent) return h('span', { class: `face of-overseer${tiny ? ' tiny' : ''}` }, h('span', { class: 'mascot' }, art.overseer.cloneNode(true)));
  return h('span', { class: `face ${ownOf(agent)}${tiny ? ' tiny' : ''}${state === 'away' || state === 'left_out' ? ' off' : ''}${state === 'resting' ? ' asleep' : state === 'gone' ? ' gone' : ''}` }, drawing(agent, role, state));
}
function crest(project) {
  let n = 7;
  for (const char of project.path) n = (n * 31 + char.codePointAt(0)) >>> 0;
  return h('span', { class: 'crest', vars: { '--hue': String(n % 360) } }, icon(`c-${(n >>> 9) % 8}`));
}

// --- Where the user is: #/<project>/<agent>/<tab>/<log>
let route = {};
function readRoute() {
  const [project = '', agent = '', tab = '', log = ''] = location.hash.replace(/^#\/?/, '').split('/').map(decodeURIComponent);
  route = { project, agent, tab: TABS.some(([t]) => t === tab) ? tab : 'story', log };
}
const link = (project, agent = '', tab = '', log = '') => `#/${[project, agent, tab, log].map(encodeURIComponent).join('/').replace(/\/+$/, '')}`;

const data = { projects: [], found: null, version: '', overview: null, turn: null, about: null };
const drafts = new Map();
const opened = new Set();
let ticks = 0;
let busy = false;

async function refresh() {
  if (busy) return;
  busy = true;
  try {
    if (ticks % 3 === 0 || !data.projects.length || !route.project) Object.assign(data, await call('/api/projects'));
    ticks += 1;
    if (!data.projects.some((p) => p.id === route.project)) route.project = '';
    const asked = { ...route };
    if (!asked.project) {
      data.overview = null;
      draw();
      if (!data.found) { data.found = (await call('/api/found')).found; Object.assign(data, await call('/api/projects')); draw(); }
      return;
    }
    const wants = [call(query('/api/overview', { project: asked.project }))];
    const ofTurn = asked.agent && !['roles', 'skills', 'instructions'].includes(asked.tab);
    if (asked.agent) wants.push(call(query('/api/turn', { project: asked.project, agent: asked.agent, log: ofTurn ? asked.log : '' })));
    if (asked.agent && (!ofTurn && (ticks % 4 === 0 || data.about?.provider !== asked.agent || data.about?.project !== asked.project))) {
      wants.push(call(query('/api/about', { project: asked.project, agent: asked.agent })).then((about) => { data.about = { ...about, project: asked.project }; }));
    }
    const [overview, turn] = await Promise.all(wants);
    if (JSON.stringify(asked) !== JSON.stringify(route)) return;
    data.overview = overview;
    data.turn = asked.agent ? { ...turn, agent: asked.agent, project: asked.project } : null;
    draw();
  } catch (error) {
    drawTrouble(error);
  } finally {
    busy = false;
  }
}
function drawTrouble(error) {
  const lost = error.message === 'missing_token' || error.message === 'forbidden';
  const view = document.getElementById('view');
  if (!lost && error.message !== 'gone') { toast(error.message, true); return; }
  shown = '';
  paint(view, [error.message], () => h('section', { class: 'card' }, h('div', { class: 'stack' }, mascot('antigravity', { state: 'resting' }), h('h1', {}, lost ? 'This browser isn’t connected yet' : 'The panel is closed'),
    h('p', { class: 'soft' }, lost ? 'Run `overseer panel` in a terminal and open the link it prints. After that, this address is enough.' : 'Your agents keep working. Run `overseer panel` in a terminal to open it again.'))));
  view.firstChild.querySelector('.mascot').style.width = '190px';
}

// --- The rail
function drawRail() {
  const overview = data.overview;
  const agents = (overview?.agents || []).map((a) => [a.name, a.state, a.role, a.next]);
  paint(document.getElementById('rail'), [agents, data.projects, route.project, route.agent, overview?.decisions.filter((d) => !d.answer).length], () => {
    const waiting = overview?.decisions.filter((d) => !d.answer).length || 0;
    const says = { working: (a) => DOING[a[2]] || 'Working', resting: () => 'Resting', away: () => 'Not available', left_out: () => 'Left out', gone: () => 'Rest in peace', ready: (a) => (a[3] ? `Up next: ${a[3] === 'review' ? 'review' : 'build'}` : 'Ready') };
    return [
      h('a', { class: 'brand', href: '#/', title: 'All projects', 'data-k': 'all' }, art.overseer.cloneNode(true), 'Overseer'),
      overview && h('a', { class: 'go of-overseer', href: link(route.project), 'aria-current': !route.agent && 'page', 'data-k': 'home' }, face(''), h('span', {}, h('b', {}, 'Overview'), h('span', { class: 'small clip' }, 'All agents')), waiting ? h('span', { class: 'badge', title: plural(waiting, 'decision waits', 'decisions wait') }, String(waiting)) : ''),
      agents.map((a) => h('a', { class: `go ${ownOf(a[0])}`, href: link(route.project, a[0]), 'aria-current': route.agent === a[0] && 'page', 'data-k': a[0] },
        face(a[0], { role: a[1] === 'working' ? a[2] : '', state: a[1] }), h('span', {}, h('b', {}, nameOf(a[0])), h('span', { class: 'small clip' }, says[a[1]](a))), a[1] === 'working' ? h('span', { class: 'dot on' }) : '')),
      h('div', { class: 'rail-title' }, h('a', { href: '#/' }, 'Projects'), h('button', { title: 'Add a project', 'aria-label': 'Add a project', onclick: addProject }, icon('i-plus'))),
      data.projects.map((p) => h('a', { class: 'go', href: link(p.id), 'aria-current': p.id === route.project && 'page', 'data-k': p.id, title: p.path }, crest(p),
        h('span', {}, h('b', { class: 'clip' }, p.name), h('span', { class: 'small clip' }, lately(p))),
        p.waiting && p.id !== route.project ? h('span', { class: 'badge' }, String(p.waiting)) : h('span', { class: `dot${p.running ? ' on' : ''}` }))),
    ];
  });
}
const lately = (p) => (p.running ? (p.provider ? `${nameOf(p.provider)}: ${(DOING[p.role] || 'working').toLowerCase()}` : p.phase === 'waiting' ? 'Waiting to retry' : 'Running') : 'Not running');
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
// The end of a path says more than its middle
const folder = (path) => { const parts = path.split('/'); return path.length > 44 && parts.length > 4 ? [...parts.slice(0, 2), '…', ...parts.slice(-2)].join('/') : path; };
// Which project to look after: those where Overseer ran, and the other repositories that it finds
function chooser() {
  const projects = [...data.projects].sort((a, b) => b.running - a.running);
  const drop = async (p) => { if (await act(() => call('/api/projects/forget', { project: p.id }), `${p.name} is off the list. Its files weren’t touched.`)) { data.found = null; ticks = 0; refresh(); } };
  return [h('header', { class: 'top' }, h('div', {}, h('h1', {}, 'Which project?'), h('p', { class: 'soft' }, projects.length ? `${asApp ? 'They' : 'Each opens in its own tab, and they'} can all run at the same time.` : 'Pick a repository to start with.')), h('button', { class: 'btn', onclick: addProject, 'data-k': 'other' }, icon('i-plus'), 'Add a folder')),
    installer(), h('div', { class: 'projects' }, projects.map((p) => h('div', { class: `project${p.running ? ` on ${p.provider ? ownOf(p.provider) : 'of-overseer'}` : ''}` }, h('a', { href: link(p.id), target: !asApp && `overseer-${p.id}`, 'data-k': `pick-${p.id}` }, p.running && p.provider ? face(p.provider, { role: p.role, state: 'working' }) : crest(p),
      h('span', {}, h('b', { class: 'clip' }, p.name), h('span', { class: 'small clip' }, lately(p)), h('span', { class: 'small clip', title: p.path }, folder(p.shown))), p.waiting ? h('span', { class: 'badge', title: plural(p.waiting, 'decision waits', 'decisions wait') }, String(p.waiting)) : ''),
      p.running ? '' : h('button', { class: 'btn bare', title: 'Remove from this list', 'aria-label': `Remove ${p.name} from this list`, onclick: () => drop(p) }, icon('i-close'))))),
    h('section', { class: 'card found' }, h('header', {}, h('h2', {}, 'Other repositories')), !data.found ? h('p', { class: 'empty' }, 'Looking…') : data.found.length ? h('div', {}, data.found.map((r) => h('button', { 'data-k': r.path, title: r.path, onclick: () => useProject(r.path) }, h('b', { class: 'clip' }, r.name), h('span', { class: 'small soft clip' }, r.used ? 'Overseer ran here before' : folder(r.shown))))) : h('p', { class: 'empty' }, 'No other repositories found.'))];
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
function draw() {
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
  const wanted = `${o.id}/${route.agent}`;
  if (shown !== wanted) {
    shown = wanted;
    painted.delete(view);
    view.replaceChildren(...(route.agent
      ? [part('problem', 'div'), part('hero', 'section', `hero ${ownOf(route.agent)}`), part('say', 'section', `card say ${ownOf(route.agent)}`), part('tabs', 'nav', `tabs ${ownOf(route.agent)}`), part('body', 'div', ownOf(route.agent))]
      : [part('top', 'header', 'top'), part('problem', 'div'), part('stage', 'section', 'stage'), part('path', 'ol', 'card path'),
        h('div', { class: 'split' }, h('div', { class: 'stack' }, part('now', 'section', 'card'), part('fresh', 'section', 'card')), h('div', { class: 'stack' }, part('asks', 'section', 'card'), part('log', 'section', 'card'))), part('team', 'section', 'card team'), part('relay', 'section', 'card')]));
    scrollTo(0, 0);
  }
  const problems = [o.problem, o.unread].filter(Boolean);
  if (o.running && !o.live.talks) problems.push('This run uses an older Overseer: you can watch it, but not control it from here. Restart it to use the buttons.');
  paint(parts.problem, problems, () => problems.map((p) => h('p', { class: 'note' }, p)));
  if (route.agent) drawAgent(o); else drawOverview(o);
  const worker = o.agents.find((a) => a.state === 'working');
  const waiting = o.decisions.filter((d) => !d.answer).length;
  signTab(o, o.running);
  document.title = `${waiting ? `(${waiting}) ` : ''}${worker ? `${nameOf(worker.name)}: ${(DOING[worker.role] || 'working').toLowerCase()}` : o.live.phase === 'verify' ? 'Running the checks' : o.live.phase === 'waiting' ? `Waiting until ${clock(o.live.until)}` : o.running ? 'Between turns' : 'Not running'} · ${o.name}`;
}

function drawOverview(o) {
  const live = o.live;
  paint(parts.top, [o.name, o.branch, o.running, live.phase, live.began, live.step, live.max_steps, live.pausing, live.talks, live.goal, live.loop, live.always, live.ended], () => [
    h('div', { class: 'what' }, h('h1', {}, o.name), h('p', { class: 'clip', title: live.goal || '' }, o.branch ? [icon('i-branch'), ` ${o.branch}`] : '', o.running && live.began ? [' · running for ', timer(live.began)] : ' · not running', live.step ? ` · step ${live.step}${live.max_steps ? ` of ${live.max_steps}` : ''}` : '')),
    o.running ? controls(o) : h('button', { class: 'btn main of-overseer', 'data-k': 'begin', onclick: () => { const goal = view.querySelector('[data-k="goal"]'); goal.scrollIntoView({ block: 'center', behavior: 'smooth' }); goal.focus({ preventScroll: true }); } }, icon('i-play'), 'Start'),
  ]);
  drawStage(o);
  paint(parts.team, [o.team, o.agents.map((a) => a.name), o.running, live.talks], () => team(o));
  const phase = live.phase === 'verify' ? 'verify' : live.phase === 'turn' ? (/review/.test(live.role || '') ? 'review' : 'write') : '';
  paint(parts.path, [phase, o.gates, o.waiting_commits, o.changed], () => [
    ...[['write', 'Write', true, 'i-edit'], ['verify', 'Check', o.gates.verify, 'i-test'], ['review', 'Review', o.gates.review, 'i-search'], ['push', 'Push', o.gates.push, 'i-push']].map(([key, label, on, sign]) => h('li', { class: `${phase === key ? 'at' : ''}${on ? '' : ' off'}`, 'aria-current': phase === key && 'step', title: on ? '' : 'Off for this project' }, h('span', {}, icon(sign), label, on ? '' : ' is off'))),
    h('li', { class: 'end small' }, o.waiting_commits ? `${plural(o.waiting_commits, 'commit')} awaiting approval` : 'Nothing awaiting approval', o.changed ? ` · ${plural(o.changed, 'changed file')}` : ''),
  ]);
  const worker = o.agents.find((a) => a.state === 'working');
  parts.now.className = `card ${worker ? ownOf(worker.name) : 'of-overseer'}`;
  paint(parts.now, [o.id, o.running, o.now, o.agents.every((a) => a.state === 'gone'), live.phase, live.command, live.since, live.until, live.always, worker?.name, live.ended, live.goal, o.gates], () => {
    if (!o.running) return starter(o);
    if (live.phase === 'waiting') return [h('header', {}, h('h2', {}, 'Right now')), h('div', { class: 'story' }, h('p', { class: 'lead' }, o.agents.every((a) => a.state === 'gone') ? 'Everyone is dead. Insert a coin to bring one back.' : live.detail === 'nobody has quota to work now' ? 'Everyone is out of quota.' : 'Two rounds without a commit, so Overseer is taking a break.'), h('p', { class: 'soft' }, `Next try at ${clock(live.until)}${live.detail === 'nobody has quota to work now' ? '' : ', or sooner if you answer a decision or send a message'}.`))];
    if (live.phase === 'verify') return [h('header', {}, h('h2', {}, 'Right now')), h('div', { class: 'story' }, h('p', { class: 'lead' }, 'Running the checks.'), h('div', { class: 'doing' }, icon('i-test'), h('code', { class: 'clip' }, live.command || ''), timer(live.since)))];
    if (!o.now) return [h('header', {}, h('h2', {}, 'Right now')), h('p', { class: 'empty' }, live.talks ? 'Choosing who goes next.' : 'Checking the work, or choosing who goes next.')];
    return [h('header', {}, h('h2', {}, 'Right now'), h('a', { href: link(o.id, worker.name), 'data-k': 'more' }, 'See the full story')), story(o.now, live.since),
      h('div', { class: 'steps', vars: { 'margin-top': '14px' } }, o.now.recent.filter((e) => e.kind !== 'say' && !e.running).slice(-8).reverse().map((e) => stepRow(e)))];
  });
  parts.fresh.hidden = !o.assets.length;
  paint(parts.fresh, o.assets, () => [h('header', {}, h('h2', {}, 'New assets'), h('span', { class: 'soft small' }, 'Not approved yet')), h('div', { class: 'strip', 'data-scroll': 'fresh' }, o.assets.map((a) => asset(o, a)))]);
  paint(parts.relay, [o.turns, live.log, live.phase === 'turn', opened.has('relay')], () => [h('header', {}, h('h2', {}, 'Who did what')), o.turns.length ? h('ol', { class: 'relay' }, some(o.turns, 'relay', 6).map((t) => h('li', {}, h('a', { href: link(o.id, t.provider, 'story', t.log), 'data-k': t.log },
    face(t.provider, { role: t.role, tiny: true }), h('span', { class: 'clip' }, h('b', {}, `${nameOf(t.provider)}, ${(ROLES[t.role] || t.role).toLowerCase()}`), h('span', { class: 'soft small clip', vars: { display: 'block' } }, t.log === live.log && live.phase === 'turn' ? 'Working on it' : t.first || 'Stopped before answering')),
    t.verdict ? h('span', { class: `stamp ${t.verdict}` }, t.verdict === 'APPROVED' ? 'Approved' : 'Sent back') : h('span', { class: 'soft small num' }, clock(t.began)))))) : h('p', { class: 'empty' }, 'No turns yet.'), more(o.turns, 'relay', 6)]);
  paint(parts.asks, [o.decisions, ''], () => decisions(o));
  parts.asks.classList.toggle('urgent', waitingFor(o) > 0);
  parts.log.hidden = !live.events?.length;
  const events = [...(live.events || [])].reverse();
  paint(parts.log, [events, opened.has('log')], () => [h('header', {}, h('h2', {}, 'What happened')), h('div', { class: 'steps' }, some(events, 'log', 7).map((e) => {
    const [text, sign] = plainly(e);
    return h('div', { class: `step ${e.kind === 'error' ? 'bad' : ''}`, title: e.text }, icon(sign), h('span', {}, text), h('span', { class: 't num' }, clock(e.at)));
  })), more(events, 'log', 7)]);
}
// A long list shows its first lines until somebody wants the rest
const some = (list, key, n) => (opened.has(key) ? list : list.slice(0, n));
function more(list, key, n) {
  if (list.length <= n) return '';
  const flip = () => { if (opened.has(key)) opened.delete(key); else opened.add(key); draw(); };
  return h('button', { class: 'btn bare more-of', 'aria-expanded': String(opened.has(key)), 'data-k': `more-${key}`, onclick: flip }, opened.has(key) ? 'Show less' : `Show all ${list.length}`);
}
// `sonnet/medium` and `effort=high` are how Overseer notes the model and the effort of a turn
const effortOf = (detail) => { const [, model, effort] = /^(?:(.*)\/|effort=)(\w+)$/.exec(detail) || []; return effort in EFFORTS ? `${model ? `${model}, ` : ''}${EFFORTS[effort].toLowerCase()} effort` : detail; };
const waitingFor = (o) => o.decisions.filter((d) => !d.answer).length;
// What Overseer writes in the terminal, for somebody who does not know its words. What is not here is shown as it is.
const PLAIN = [
  [/^switching (\S+) → (\S+)/, (m) => `${nameOf(m[2])} takes over from ${nameOf(m[1])}`, 'i-agent'],
  [/^autonomous step (\d+)(?:\/(\d+))?$/, (m) => `Step ${m[1]}${m[2] ? ` of ${m[2]}` : ''} started`, 'i-play'],
  [/^running verify command: /, () => 'Running the checks', 'i-test'],
  [/^verify: PASS/, () => 'The checks passed', 'i-ok'],
  [/^verify: FAIL(?: \((.*)\))?/, (m) => `The checks failed${m[1] ? `: ${m[1]}` : ''}`, 'i-warn'],
  [/^local commit created: (\w+) \((.*)\)$/s, (m) => `Committed ${m[1]}: ${m[2]}`, 'i-git'],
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
  [/^two rounds in a row brought no commit: the next try is at ([\d:]+)/, (m) => `Two rounds without a commit. Next try at ${m[1]}`, 'i-clock'],
  [/^the loop goes on: another round/, () => 'A new round started', 'i-again'],
  [/^this round found nothing left to do/, () => 'Nothing left to do, so the run ended', 'i-ok'],
  [/^the wait is over/, () => 'The run ended', 'i-stop'],
];
function plainly(event) {
  for (const [form, words, sign] of PLAIN) {
    const found = form.exec(event.text);
    if (found) return [words(found), sign];
  }
  return [event.text.charAt(0).toUpperCase() + event.text.slice(1).replace(/(?<!\. .*)\.$/s, ''), { ok: 'i-ok', warn: 'i-warn', error: 'i-warn' }[event.kind] || 'i-note'];
}
// Nothing runs here: what it takes to begin
function starter(o) {
  const key = `${o.id}/goal`;
  const goal = h('textarea', { placeholder: 'Continue the project following the current plan.', 'aria-label': 'Goal', 'data-k': 'goal', maxLength: 20000, oninput: () => drafts.set(key, goal.value) });
  goal.value = drafts.get(key) ?? (o.live.goal || '');
  const steps = h('select', { 'aria-label': 'How long', 'data-k': 'steps' }, [['', 'Until it’s done'], ['1', 'One step'], ['3', '3 steps'], ['10', '10 steps']].map(([value, label]) => h('option', { value }, label)));
  const kept = `${o.id}/always`;
  const always = () => drafts.get(kept) ?? Boolean(o.live.always);
  const keep = alwaysSwitch(always(), () => { drafts.set(kept, !always()); show(); });
  const about = h('p', { class: 'small soft', vars: { 'margin-top': '10px' } });
  const does = `${o.gates.commit ? 'Each step is committed.' : 'Nothing is committed.'} ${o.gates.push ? `What passes ${o.gates.review ? 'the review' : 'the checks'} is pushed.` : 'Nothing is pushed.'}`;
  const show = () => {
    keep.setAttribute('aria-checked', String(always()));
    steps.hidden = always();
    about.textContent = `${always() ? 'Runs until nothing is left to do or you stop it. Out of quota, it waits and picks up again on its own.' : 'Ends when the work is done, when it needs you, or when quota runs out.'} ${does}`;
  };
  show();
  const start = () => act(() => call('/api/start', { project: o.id, goal: goal.value, steps: !always() && steps.value ? Number(steps.value) : null, always: always() }), 'Started');
  return [h('header', {}, h('h2', {}, 'Start a run')), o.live.ended ? h('p', { class: 'soft small', vars: { 'margin-bottom': '10px' } }, `Last run: ${plainly(o.live.ended)[0].replace(/^[A-Z](?=[a-z])/, (c) => c.toLowerCase())}.`) : '',
    h('div', { class: 'say plain of-overseer' }, h('label', { class: 'small soft' }, 'What should it work on?', goal), h('div', { class: 'row' }, keep, steps, h('button', { class: 'btn main', onclick: start, 'data-k': 'start' }, icon('i-play'), 'Start')), about)];
}
function alwaysSwitch(on, onclick, disabled = false) {
  return h('button', { class: 'job-switch of-overseer', role: 'switch', 'aria-checked': String(on), disabled, title: 'Waits for quota and picks up again on its own, until nothing is left to do', 'data-k': 'always', onclick }, h('i'), 'Run nonstop');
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
function controls(o) {
  const live = o.live;
  const send = (action, done) => act(() => call('/api/control', { project: o.id, action }), done);
  const off = !live.talks;
  if (live.phase === 'waiting') return h('div', { class: 'acts' },
    alwaysSwitch(true, () => send('always off', 'Run ended')),
    h('button', { class: 'btn main of-overseer', onclick: () => send('resume', 'Retrying'), 'data-k': 'now' }, icon('i-again'), 'Retry now'),
    h('button', { class: 'btn stop', disabled: live.pausing === 'stop', onclick: () => send('stop', 'Stopping'), 'data-k': 'stop' }, icon('i-stop'), live.pausing === 'stop' ? 'Stopping' : 'Stop'));
  return h('div', { class: 'acts' },
    live.loop && live.talks ? alwaysSwitch(Boolean(live.always), () => send(live.always ? 'always off' : 'always on', live.always ? 'Ends when this round does' : 'Running nonstop until you stop it')) : '',
    live.pausing === 'pause' ? h('button', { class: 'btn main of-overseer', disabled: off, onclick: () => send('resume', 'Pause cancelled'), 'data-k': 'pause' }, icon('i-play'), 'Cancel pause') : h('button', { class: 'btn', disabled: off, onclick: () => send('pause', 'Pausing after this step'), 'data-k': 'pause' }, icon('i-pause'), 'Pause after this step'),
    h('button', { class: 'btn stop', disabled: off || live.pausing === 'stop', 'data-k': 'stop', onclick: () => { if (confirm('Stop now? Changes made so far stay in the working tree.')) send('stop', 'Stopping'); } }, icon('i-stop'), live.pausing === 'stop' ? 'Stopping' : 'Stop now'));
}

function drawStage(o) {
  const stage = parts.stage;
  const live = o.live;
  const agents = o.agents;
  if (!stage.firstChild) {
    const beam = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    beam.setAttribute('class', 'beam');
    const defs = new DOMParser().parseFromString('<svg xmlns="http://www.w3.org/2000/svg"><defs><linearGradient id="ray" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#d9f8ff" stop-opacity=".62"/><stop offset="1" stop-color="#d9f8ff" stop-opacity=".1"/></linearGradient></defs><path fill="url(#ray)"/><ellipse fill="#fff6cf" opacity=".34" ry="17"/></svg>', 'image/svg+xml').documentElement;
    beam.append(...[...defs.childNodes].map((n) => document.importNode(n, true)));
    const scene = art.scene.cloneNode(true);
    scene.classList.add('scene');
    stage.append(scene, beam, h('div', { class: 'watcher', 'aria-hidden': 'true' }, art.overseer.cloneNode(true)), h('div', { class: 'crew' }));
  }
  stage.classList.toggle('on', o.running);
  const watcher = stage.querySelector('.watcher');
  watcher.classList.toggle('asleep', !o.running || live.phase === 'waiting');
  watcher.classList.toggle('busy', live.phase === 'verify');
  const crew = stage.querySelector('.crew');
  if (crew.children.length !== agents.length) {
    crew.style.setProperty('--n', String(agents.length || 1));
    crew.replaceChildren(...agents.map(() => h('a', { class: 'member' }, h('div', { class: 'spot' }), h('div', { class: 'plate' }))));
  }
  agents.forEach((a, i) => {
    const member = crew.children[i];
    const wears = a.state === 'working' ? a.role : a.state === 'ready' && a.next && o.running ? a.next : '';
    member.className = `member ${ownOf(a.name)} ${a.state}`;
    member.href = link(o.id, a.name);
    const sign = a.state === 'working' ? (o.now?.now?.label || DOING[a.role]) : '';
    paint(member.children[0], [a.name, a.state, wears], () => [h('span', { class: 'sign', hidden: true }), mascot(a.name, { role: wears, state: a.state }), a.state === 'resting' ? [h('span', { class: 'zz' }, 'z'), h('span', { class: 'zz' }, 'z')] : '']);
    const board = member.children[0].querySelector('.sign');
    board.hidden = !sign;
    if (board.textContent !== sign) board.textContent = sign;
    paint(member.children[1], [a, o.limits, Math.floor(now() / 60)], () => plate(o, a));
  });
  aim(stage, agents.findIndex((a) => a.state === 'working'));
}
// Who builds, who reviews, and whether anybody does
function team(o) {
  const t = o.team;
  const names = o.agents.map((a) => a.name);
  const alive = o.agents.filter((a) => !a.plan).map((a) => a.name);
  const old = o.running && !o.live.talks;
  const choose = (body, done) => act(() => call('/api/team', { project: o.id, ...body }), done);
  const review = () => {
    const warning = t.verify ? 'Commits will be pushed when the checks pass, with no agent reading them first.' : 'Commits will be pushed right away: this project has no checks either.';
    if (t.review && t.push && !confirm(`Turn cross-review off? ${warning}`)) return;
    choose({ review: !t.review }, t.review ? 'Cross-review is off' : 'Cross-review is on');
  };
  const alone = (name) => alive.every((n) => Object.values(t.jobs[n]).every((takes) => takes === (n === name)));
  const only = (name) => choose({ jobs: Object.fromEntries(names.map((n) => [n, { build: n === name, review: n === name }])) }, `Only ${nameOf(name)} works now`);
  const job = (name, key, label, off) => h('button', { class: 'job-switch', role: 'switch', 'aria-checked': String(t.jobs[name][key]), 'aria-label': `${nameOf(name)}: ${label.toLowerCase()}`, disabled: off, title: off ? 'Cross-review is off' : '', 'data-k': `${name}-${key}`, onclick: () => choose({ jobs: { [name]: { [key]: !t.jobs[name][key] } } }) }, h('i'), label);
  return [h('header', {}, h('div', {}, h('h2', {}, 'Team'), h('p', { class: 'soft small' }, t.words)),
    h('button', { class: 'job-switch wide of-overseer', role: 'switch', 'aria-checked': String(t.review), disabled: t.fixed, title: t.fixed ? 'This run was started with --no-review' : '', 'data-k': 'cross-review', onclick: review }, h('i'), 'Cross-review')),
  h('div', { class: 'team-grid', vars: { '--n': String(names.length || 1) } }, o.agents.map((a) => (a.plan ? h('div', { class: ownOf(a.name) }, face(a.name, { tiny: true, state: 'gone' }), h('span', { class: 'soft small' }, 'Retired'), revive(o, a)) : a.name)).map((name) => (typeof name !== 'string' ? name : h('div', { class: ownOf(name) }, face(name, { tiny: true, state: Object.values(t.jobs[name]).some(Boolean) ? '' : 'left_out' }), job(name, 'build', 'Builds'), job(name, 'review', 'Reviews', !t.review),
    h('span', { class: 'more' }, alive.length > 1 ? h('button', { class: 'btn bare', disabled: alone(name), 'data-k': `${name}-only`, onclick: () => only(name) }, icon('i-solo'), alone(name) ? 'Working solo' : 'Use only this') : '', bury(o, o.agents.find((a) => a.name === name))))))),
  t.fixed || old || t.chosen ? h('p', { class: 'soft small foot' }, t.fixed ? 'This run was started with --no-review, so cross-review stays off until the next one. ' : old ? 'It is saved, and applies after you start Overseer again here. ' : 'A change applies from the next turn on. ', t.chosen ? h('button', { class: 'btn bare', 'data-k': 'team-reset', onclick: () => choose({ reset: true }, 'Team reset') }, 'Reset to overseer.json') : '') : ''];
}
// An agent that the user does not pay for any more, and the way back
function bury(o, a) {
  const name = nameOf(a.name);
  const ask = `Retire ${name}? Do this when its plan ends. It gets no more work or messages in any project that uses the account in ${a.account}. You can bring it back at any time.`;
  return h('button', { class: 'btn bare', 'data-k': `${a.name}-bury`, onclick: () => { if (confirm(ask)) act(() => call('/api/plan', { project: o.id, agent: a.name, paid: false }), a.state === 'working' ? `${name} finishes this turn, then retires` : `Rest in peace, ${name}`); } }, icon('i-ghost'), 'Retire');
}
function revive(o, a) {
  return h('button', { class: 'btn coin', title: `Bring ${nameOf(a.name)} back`, 'data-k': `${a.name}-revive`, onclick: () => act(() => call('/api/plan', { project: o.id, agent: a.name, paid: true }), `${nameOf(a.name)} is back from the dead`) }, h('i'), 'Insert coin');
}
const epitaph = (name) => `Here lies ${nameOf(name)}. ${EPITAPHS[name] || 'It ran out of lives.'}`;
const obituary = (a) => (a.plan.by_user ? `Retired ${new Date(a.plan.since * 1000).toDateString() === new Date().toDateString() ? 'today' : `on ${new Date(a.plan.since * 1000).toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric' })}`}.` : `Its CLI says the plan ended. Next check at ${clock(a.plan.again)}.`);
function plate(o, a) {
  if (a.state === 'gone') return [h('h2', {}, nameOf(a.name), h('span', { class: 'state gone' }, 'R.I.P.')), h('p', { class: 'role small' }, epitaph(a.name)), h('p', { class: 'soft small' }, `${obituary(a)} It gets no work or messages.`)];
  const states = { working: 'Working', ready: 'Ready', resting: 'Resting', away: 'Away', left_out: 'Left out' };
  const says = a.state === 'working' ? `${ROLES[a.role] || a.role}${a.detail ? ` · ${effortOf(a.detail)}` : ''}`
    : a.state === 'resting' ? `At its limit${a.quota.back_at ? `, back at ${clock(a.quota.back_at)}` : ''}`
      : a.state === 'away' ? a.quota.reason : a.state === 'left_out' ? 'Only works when you message it' : a.next ? `Up next: ${a.next === 'review' ? 'review' : 'build'}` : 'Waiting for its turn';
  return [h('h2', {}, nameOf(a.name), h('span', { class: `state ${a.state}` }, states[a.state])), h('p', { class: 'role small clip', title: says }, says), gauges(a.quota, o.limits)];
}
function gauges(quota, limits) {
  const rows = [['five_hour', limits.five_hour, 'The 5-hour window'], ['weekly', limits.weekly, 'The week']].filter(([key]) => quota[key]);
  if (!rows.length) return h('p', { class: 'soft small' }, quota.reason || 'Its usage is not known');
  return rows.map(([key, limit, title], i) => {
    const w = quota[key];
    const used = Math.min(100, Math.max(0, w.used));
    return h('div', { class: 'gauge', title: `${title}: ${w.used.toFixed(0)}% used. At ${limit}%, the mark on the bar, it gets no more work.${i === 1 && quota.eligible ? ` It can use ${quota.headroom_pct_per_h.toFixed(2)}% per hour until the reset. The agent with the most room goes first.` : ''}` }, h('span', { class: 'soft' }, w.label === 'wk' ? 'Week' : w.label === '5h' ? '5 hours' : w.label),
      h('span', { class: 'bar' }, h('i', { class: used >= limit ? 'full' : used >= limit - 10 ? 'high' : '', vars: { width: `${used}%` } }), h('u', { vars: { left: `${limit}%` } })), h('b', { class: 'num' }, `${w.used.toFixed(0)}% used`),
      h('span', { class: 'when' }, `${w.resets_at * 1000 > Date.now() ? 'Resets' : 'Renewed'} ${clock(w.resets_at)}`, quota.stale && i === 0 ? h('span', { title: 'Last read a while ago. The next turn reads it again.' }, ' · may be out of date') : ''));
  });
}
function aim(stage, index) {
  const beam = stage.querySelector('.beam');
  const pupil = stage.querySelector('.o-pupil');
  const target = index >= 0 ? stage.querySelector('.crew').children[index]?.children[0] : null;
  beam.classList.toggle('on', Boolean(target));
  if (!target) { pupil.style.transform = ''; return; }
  const box = stage.getBoundingClientRect();
  const spot = target.getBoundingClientRect();
  const from = box.width / 2;
  const to = spot.left - box.left + spot.width / 2;
  const half = Math.min(120, spot.width * 0.42);
  const [ray, pool] = [beam.querySelector('path'), beam.querySelector('ellipse')];
  ray.setAttribute('d', `M${from - 9} 58L${from + 9} 58L${to + half} 324L${to - half} 324Z`);
  pool.setAttribute('cx', to); pool.setAttribute('cy', 324); pool.setAttribute('rx', half);
  const far = Math.hypot(to - from, 230);
  pupil.style.transform = `translate(${(18 * (to - from)) / far}px, ${(9 * 230) / far}px)`;
}
addEventListener('resize', () => { if (data.overview && !route.agent && parts.stage?.isConnected) drawStage(data.overview); });

// --- What an agent does, in words
function story(told, since) {
  return h('div', { class: 'story' }, h('p', { class: 'lead' }, told.headline), told.sentences.map((s) => h('p', {}, s)), told.said ? h('p', { class: 'quote' }, told.said.length > 420 ? `${told.said.slice(0, 420)}…` : told.said) : '',
    told.now ? h('div', { class: 'doing' }, icon(`i-${told.now.kind}`), h('span', { class: 'clip' }, told.now.label, told.now.command ? h('code', { class: 'clip' }, told.now.command.split('\n')[0]) : ''), timer(told.now.at || since)) : '');
}
function stepRow(e, key = '') {
  if (e.kind === 'say') return h('div', { class: 'step says' }, icon('i-agent'), h('span', {}, e.label.length > 260 ? `${e.label.slice(0, 260)}…` : e.label), '');
  const time = e.running ? 'now' : e.seconds !== undefined ? (e.seconds < 1 ? '' : span(e.seconds)) : '';
  const body = [icon(`i-${e.kind}`), h('span', { class: 'clip', title: e.label }, e.label, e.ok === false ? h('b', { class: 'bad' }, e.exit ? ` · failed (${e.exit})` : ' · failed') : ''), h('span', { class: 't num' }, time)];
  const more = e.command || e.path || e.query;
  if (!key || !more) return h('div', { class: `step${e.ok === false ? ' bad' : ''}${e.running ? ' run' : ''}` }, body);
  const open = opened.has(key);
  const box = h('div', { class: 'cmd', hidden: !open }, more);
  const button = h('button', { class: `step${e.ok === false ? ' bad' : ''}${e.running ? ' run' : ''}`, 'aria-expanded': String(open), 'data-k': key, onclick: () => { if (opened.has(key)) opened.delete(key); else opened.add(key); box.hidden = !box.hidden; button.setAttribute('aria-expanded', String(!box.hidden)); } }, body);
  return [button, box];
}

// --- One agent
function drawAgent(o) {
  const agent = o.agents.find((a) => a.name === route.agent);
  const d = data.turn;
  if (!agent || !d) return;
  const turn = d.turn;
  const live = turn?.running;
  const pastTurn = turn && route.log && !live;
  const wears = agent.state === 'working' ? agent.role : pastTurn ? turn.role : agent.next && o.running ? agent.next : '';
  if (!parts.hero.firstChild) {
    const scene = art.scene.cloneNode(true);
    scene.classList.add('scene');
    parts.hero.append(h('div', { class: 'stage' }, scene, h('div', {})), h('div', { class: 'words' }));
  }
  const [stage, words] = parts.hero.children;
  stage.classList.toggle('on', agent.state === 'working');
  paint(stage.lastChild, [agent.name, agent.state, wears], () => [mascot(agent.name, { role: wears, state: agent.state }), agent.state === 'resting' ? [h('span', { class: 'zz' }, 'z'), h('span', { class: 'zz' }, 'z')] : '']);
  paint(words, [agent.state, agent.plan, agent.detail, agent.quota, d.story, turn?.ended, turn?.began, o.limits], () => {
    const states = { working: 'Working', ready: 'Ready', resting: `Resting${agent.quota.back_at ? ` until ${clock(agent.quota.back_at)}` : ''}`, away: 'Away', left_out: 'Left out' };
    if (agent.state === 'gone') {
      return [h('div', { class: 'row', vars: { 'margin-bottom': '10px' } }, h('h1', {}, nameOf(agent.name)), h('span', { class: 'state gone' }, 'R.I.P.')), h('div', { class: 'story' }, h('p', { class: 'lead' }, epitaph(agent.name)), h('p', {}, obituary(agent)),
        h('p', {}, `It gets no turns, reviews or messages, in any project that uses the account in ${agent.account}. What it did stays below.`)), h('div', { class: 'row', vars: { 'margin-top': '14px' } }, revive(o, agent))];
    }
    return [h('div', { class: 'row', vars: { 'margin-bottom': '10px' } }, h('h1', {}, nameOf(agent.name)), h('span', { class: `state ${agent.state}` }, states[agent.state])),
      turn ? story({ ...d.story, said: (!live && turn.first) || d.story.said }, turn.began) : h('p', { class: 'empty' }, `${nameOf(agent.name)} hasn’t worked in this project yet.`),
      turn && !live ? h('p', { class: 'soft small', vars: { 'margin-top': '10px' } }, turn.verdict ? h('span', { class: `stamp ${turn.verdict}`, vars: { 'margin-right': '10px' } }, turn.verdict === 'APPROVED' ? 'Approved' : 'Sent back') : '', `${clock(turn.began)}${turn.ended ? `, took ${span(turn.ended - turn.began)}` : ''}${turn.detail ? ` · ${effortOf(turn.detail)}` : ''}`) : '',
      h('div', { class: 'meters' }, gauges(agent.quota, o.limits)), h('div', { class: 'row', vars: { 'margin-top': '8px' } }, bury(o, agent))];
  });
  parts.say.hidden = agent.state === 'gone';
  if (agent.state !== 'gone') drawSay(o, agent);
  const tabs = TABS.filter(([key]) => key !== 'roles' || !agent.plan);
  const about = ['roles', 'skills', 'instructions'].includes(route.tab);
  paint(parts.tabs, [route, tabs.length, d.turns.map((t) => [t.log, t.verdict]), d.assets?.length, d.story?.counts], () => [
    h('div', { 'data-scroll': 'tabs' }, tabs.map(([key, label]) => h('a', { href: link(o.id, agent.name, key, about || ['roles', 'skills', 'instructions'].includes(key) ? '' : route.log), 'aria-current': route.tab === key && 'page', 'data-k': key }, label,
      key === 'assets' && d.assets?.length ? ` ${d.assets.length}` : key === 'commands' && d.story?.counts.steps ? ` ${d.story.counts.steps}` : ''))),
    !about && d.turns.length > 1 ? h('select', { 'aria-label': 'Turn', 'data-k': 'turns', onchange: (e) => { location.hash = link(o.id, agent.name, route.tab, e.target.value); } }, d.turns.map((t, i) => h('option', { value: i ? t.log : '', selected: t.log === turn?.log }, `${i ? '' : 'Latest: '}${clock(t.began)}, ${(ROLES[t.role] || t.role).toLowerCase()}${t.verdict ? (t.verdict === 'APPROVED' ? ', approved' : ', sent back') : ''}`))) : '',
  ]);
  drawTab(o, agent, d);
}
function drawSay(o, agent) {
  const live = o.live;
  const deaf = o.running && !live.talks;
  const working = agent.state === 'working';
  const queue = (live.queue || []).filter((q) => q.to === agent.name || !q.to);
  paint(parts.say, [o.id, agent.name, o.running, deaf, working, agent.state, queue], () => {
    const key = `${o.id}/${agent.name}`;
    const box = h('textarea', { placeholder: `Message ${nameOf(agent.name)}`, 'aria-label': `Message to ${nameOf(agent.name)}`, 'data-k': 'message', maxLength: 20000, disabled: deaf, oninput: () => drafts.set(key, box.value) });
    box.value = drafts.get(key) || '';
    const role = h('select', { 'aria-label': 'Role', 'data-k': 'role', disabled: deaf }, h('option', { value: '' }, 'Automatic role'), Object.entries(ROLES).map(([id, label]) => h('option', { value: id }, `As ${label.toLowerCase()}`)));
    const told = { steered: `${nameOf(agent.name)} stopped to read your message`, queued: 'Queued for the next step', started: `${nameOf(agent.name)} is on it` };
    const send = async (mode) => {
      const sent = await act(() => call('/api/send', { project: o.id, agent: agent.name, role: role.value, text: box.value, mode }), (r) => told[r.result]);
      if (sent) { drafts.delete(key); box.value = ''; }
    };
    box.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); send('next'); } });
    const help = deaf ? 'Restart Overseer here to message its agents.' : working ? `Interrupting keeps the changes ${nameOf(agent.name)} already made.` : o.running ? `${nameOf(agent.name)} takes the next step, if it has quota.` : 'A one-off task. Changes stay uncommitted.';
    return [box, h('div', { class: 'row' }, role, h('span', { class: 'small soft' }, help),
      working ? h('button', { class: 'btn', disabled: deaf, onclick: () => send('now'), 'data-k': 'now' }, icon('i-bolt'), 'Interrupt now') : '',
      h('button', { class: 'btn main', disabled: deaf || agent.state === 'away' || (!o.running && agent.state === 'resting'), title: 'Cmd or Ctrl + Enter', onclick: () => send('next'), 'data-k': 'send' }, icon('i-send'), o.running ? 'Queue for next step' : 'Send')),
    queue.length ? h('div', { class: 'facts', vars: { 'margin-top': '12px' } }, queue.map((q) => h('span', { title: q.text }, `Queued: ${q.text.slice(0, 90)}`))) : ''];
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
    paint(body, [at, a?.provider === agent.name ? a[route.tab] : null, d.prompt], () => {
      if (a?.provider !== agent.name) return h('p', { class: 'empty' }, 'Reading');
      const list = [...a[route.tab]];
      if (route.tab === 'instructions' && d.prompt) list.unshift({ title: 'Prompt of its latest turn', path: d.prompt, group: 'What Overseer sent', summary: 'Word for word, including the role and the project state.' });
      return h('section', { class: 'card' }, texts(o, list, route.tab === 'skills' ? `${nameOf(agent.name)} has no skills here.` : 'It has no instructions of its own here.'));
    });
    return;
  }
  if (!turn) { paint(body, at, () => ''); return; }
  if (route.tab === 'story') {
    const latest = [...d.chapters].reverse();
    paint(body, [at, d.chapters, d.story.files, d.story.counts, opened.has('chapters')], () => h('div', { class: 'split', vars: { 'margin-top': '0' } },
      h('section', { class: 'card' }, latest.length ? some(latest, 'chapters', 10).map((c) => h('div', { class: 'chapter' }, h('p', {}, c.said || 'Getting started'), h('div', { class: 'steps' }, c.steps.map((e) => stepRow(e, `${turn.log}:${e.n}`))))) : h('p', { class: 'empty' }, 'Nothing yet.'), more(latest, 'chapters', 10)),
      h('div', { class: 'stack' }, h('section', { class: 'card' }, h('header', {}, h('h2', {}, 'In numbers')), h('div', { class: 'facts' }, Object.entries(KINDS).filter(([k]) => d.story.counts[k]).map(([k, label]) => h('span', {}, icon(`i-${k}`), ` ${label} ${d.story.counts[k]}×`)), d.story.counts.failed ? h('span', { class: 'bad' }, `${d.story.counts.failed} failed`) : '')),
        d.story.files.length ? h('section', { class: 'card' }, h('header', {}, h('h2', {}, 'Files it edited')), h('ul', { class: 'files small' }, d.story.files.map((f) => h('li', { class: 'mono' }, f.replace(`${o.path}/`, ''))))) : '')));
  } else if (route.tab === 'commands') {
    const steps = d.chapters.flatMap((c) => c.steps).reverse();
    paint(body, [at, steps, opened.has('commands')], () => h('section', { class: 'card steps' }, steps.length ? some(steps, 'commands', 40).map((e) => stepRow(e, `${turn.log}:${e.n}`)) : h('p', { class: 'empty' }, 'No commands yet.'), more(steps, 'commands', 40)));
  } else if (route.tab === 'assets') {
    paint(body, [at, d.assets], () => {
      const groups = [['Made or changed in this turn', d.assets.filter((a) => a.made)], ['Looked at', d.assets.filter((a) => !a.made)]].filter(([, list]) => list.length);
      return groups.length ? h('div', { class: 'stack' }, groups.map(([title, list]) => h('section', { class: 'card' }, h('header', {}, h('h2', {}, title), h('span', { class: 'soft small' }, String(list.length))), h('div', { class: 'assets' }, list.map((a) => asset(o, a)))))) : h('section', { class: 'card' }, h('p', { class: 'empty' }, 'No images or sounds in this turn.'));
    });
  } else {
    paint(body, [at, d.answer, turn.running], () => h('section', { class: 'card' }, turn.verdict ? h('p', { vars: { 'margin-bottom': '14px' } }, h('span', { class: `stamp ${turn.verdict}` }, turn.verdict === 'APPROVED' ? 'Approved' : 'Sent back')) : '', d.answer ? h('div', { class: 'answer' }, d.answer) : h('p', { class: 'empty' }, turn.running ? 'The answer comes when the turn ends.' : 'This turn ended without an answer.')));
  }
}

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
  if (!about.models.length) return h('section', { class: 'card' }, h('p', { class: 'empty' }, `The models of ${nameOf(agent.name)} couldn’t be read, so there is nothing to adjust.`));
  return [h('div', { class: 'row', vars: { 'margin-bottom': '14px', 'flex-wrap': 'wrap' } }, h('p', { class: 'soft' }, when), h('div', { class: 'acts' }, h('button', { class: 'btn', onclick: () => shift(-1), 'data-k': 'less' }, 'Lower all'), h('button', { class: 'btn', onclick: () => shift(1), 'data-k': 'more' }, 'Raise all'),
    h('button', { class: 'btn bare', disabled: !about.roles.some((r) => r.tuned), 'data-k': 'back', onclick: () => again(() => tune('*', { model: '', effort: '' }), 'Back to the defaults') }, 'Reset to defaults'))),
  h('div', { class: 'roles' }, about.roles.map((r) => {
    const able = about.models.find((m) => m.id === r.model)?.efforts || levels;
    const known = about.models.some((m) => m.id === r.model);
    return h('section', { class: `card job${agent.role === r.role ? ' at' : ''}` }, h('div', { class: 'shelf' }, mascot(agent.name, { role: r.role, still: agent.role !== r.role, state: agent.role === r.role ? 'working' : 'ready' })),
      h('div', {}, h('div', { class: 'row' }, h('h2', {}, ROLES[r.role]), h('span', { class: 'soft small' }, r.writes ? 'Can edit' : 'Read-only')), h('p', { class: 'soft small' }, ROLE_HELP[r.role]),
        h('div', {}, h('div', { class: 'row small' }, h('span', { class: 'soft' }, 'Effort'), h('b', {}, EFFORTS[r.effort] || r.effort, r.tuned && r.effort !== r.default.effort ? h('span', { class: 'soft' }, ` (was ${(EFFORTS[r.default.effort] || r.default.effort).toLowerCase()})`) : '')),
          h('div', { class: 'power', role: 'group', 'aria-label': `Effort as ${ROLES[r.role]}` }, levels.map((level, i) => h('button', { class: `${i <= levels.indexOf(r.effort) ? 'lit' : ''}${level === r.default.effort ? ' base' : ''}`, disabled: !able.includes(level), title: able.includes(level) ? EFFORTS[level] : `${EFFORTS[level]}: not with this model`, 'aria-label': EFFORTS[level], 'aria-pressed': String(level === r.effort), 'data-k': `${r.role}-${level}`, onclick: () => again(() => tune(r.role, { effort: level })) })))),
        h('label', { class: 'row small' }, h('span', { class: 'soft' }, 'Model'), h('select', { 'data-k': `${r.role}-model`, onchange: (e) => again(() => tune(r.role, { model: e.target.value })) }, known ? '' : h('option', { value: r.model, selected: true }, r.model), about.models.map((m) => h('option', { value: m.id, selected: m.id === r.model }, m.label))))));
  }))];
}

// --- Skills, instructions, assets, decisions
function texts(o, list, none) {
  if (!list.length) return h('p', { class: 'empty' }, none);
  const groups = new Map();
  for (const item of list) groups.set(item.group, [...(groups.get(item.group) || []), item]);
  return h('div', { class: 'list' }, [...groups].map(([group, items]) => [h('h3', {}, group), h('ul', {}, items.map((t) => h('li', {}, h('button', { 'data-k': t.path, onclick: () => showText(o, t) }, h('b', {}, t.title), t.shown ? h('span', { class: 'soft small' }, ` ${t.shown.endsWith('SKILL.md') ? '' : `${t.shown}, ${size(t.bytes)}`}`) : '', t.summary ? h('p', { class: 'small' }, t.summary) : ''))))]));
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
  if (!a.type.startsWith('image/')) { pic.append(icon('i-sound')); return pic; }
  const img = h('img', { alt: before ? `${a.name}, before` : a.name, decoding: 'async' });
  img.addEventListener('error', () => pic.replaceChildren(h('span', { class: 'soft small' }, 'Can’t be shown')));
  picture(o, a, before).then((url) => { if (url) { img.src = url; pic.append(img); } else pic.append(h('span', { class: 'soft small' }, before ? 'No earlier version' : 'No longer there')); });
  return pic;
}
function asset(o, a) {
  const change = { A: 'New', M: 'Changed', D: 'Deleted' }[a.change];
  return h('button', { class: 'asset', 'data-k': a.path, title: `${a.folder}/${a.name}`, onclick: () => showAsset(o, a) }, filled(o, a, false), h('b', { class: 'clip' }, a.name), h('span', { class: 'soft small' }, [change, size(a.bytes)].filter(Boolean).join(' · ')));
}
async function showAsset(o, a) {
  const facts = h('p', { class: 'soft small' }, `${a.folder} · ${size(a.bytes)} · ${clock(a.at)}`);
  if (!a.type.startsWith('image/')) { const url = await picture(o, a); openSheet(a.name, h('div', { class: 'stack' }, facts, h('audio', { controls: true, src: url }))); return; }
  openSheet(a.name, h('div', { class: 'stack' }, facts, h('div', { class: 'compare' }, a.before ? h('figure', {}, h('figcaption', {}, 'Before'), filled(o, a, true)) : '', h('figure', {}, a.before ? h('figcaption', {}, 'After') : '', filled(o, a, false)))));
}
function decisions(o) {
  const open = o.decisions.filter((d) => !d.answer);
  const done = o.decisions.filter((d) => d.answer);
  const send = (d, option, note) => act(() => call('/api/answer', { project: o.id, id: d.id, option, note, question: d.question }), (r) => r.warning || 'Saved. The next turn will see it.');
  return [h('header', {}, h('h2', {}, 'Waiting for you'), open.length ? h('span', { class: 'badge' }, String(open.length)) : ''),
    open.length ? open.map((d, i) => {
      const key = `ask/${o.id}/${d.id}`;
      const note = h('textarea', { placeholder: d.options.length ? 'Add a note (optional)' : 'Your answer', 'aria-label': `Note for ${d.title}`, 'data-k': `${key}-note`, maxLength: 10000, oninput: () => drafts.set(key, note.value) });
      note.value = drafts.get(key) || '';
      const pick = (option) => send(d, option, note.value).then((saved) => { if (saved) drafts.delete(key); });
      return h('details', { class: 'ask', open: i === 0 || opened.has(key), ontoggle: (e) => { if (e.target.open) opened.add(key); else opened.delete(key); } }, h('summary', { 'data-k': key }, h('b', { vars: { color: 'var(--ink)' } }, d.title)), d.context ? h('p', { class: 'small' }, d.context) : '', h('div', { class: 'say', vars: { margin: '0', padding: '0' } }, note),
        d.options.map((option) => h('button', { class: 'pick', 'data-k': `${key}-${option.id}`, onclick: () => pick(option.id) }, h('b', {}, option.text ? `${option.id}. ` : option.id), option.text, d.recommended === option.id ? h('em', {}, 'Recommended') : '')),
        d.options.length ? '' : h('button', { class: 'btn', vars: { 'margin-top': '8px' }, onclick: () => pick('') }, 'Save answer'));
    }) : h('p', { class: 'empty' }, 'Nothing needs your decision.'),
    done.length ? h('details', { class: 'ask' }, h('summary', {}, `${plural(done.length, 'answer')} not read by the agents yet`), done.map((d) => h('p', { class: 'small' }, `${d.title}: `, h('span', { class: 'told' }, d.answer)))) : ''];
}
const sheet = document.getElementById('sheet');
function openSheet(title, content) {
  sheet.replaceChildren(h('header', {}, h('h2', {}, title), h('button', { class: 'btn bare', 'aria-label': 'Close', onclick: () => sheet.close() }, icon('i-close'))), h('div', {}, content));
  if (!sheet.open) sheet.showModal();
}
sheet.addEventListener('click', (event) => { if (event.target === sheet) sheet.close(); });

addEventListener('hashchange', () => { readRoute(); refresh(); });
readRoute();
await loadArt();
ready = true;
navigator.serviceWorker?.register('/worker.js').catch(() => {}); // a browser that refuses it shows its own page when the panel is closed
await refresh();
let beat = 0; // a tab in the background keeps its title and its sign up to date, at a slower pace
setInterval(() => { beat += 1; if (!document.hidden || beat % 6 === 0) refresh(); }, POLL_MS);
document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
