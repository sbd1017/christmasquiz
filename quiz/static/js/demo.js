// The demo page: starts a quiz of the visitor's own and shows its host, big screen and team pages together.
const base = document.querySelector('meta[name="demo-base"]').content;
const $ = id => document.getElementById(id);
const KEY = 'christmasquiz-demo';
const small = matchMedia('(max-width: 899px)');
const frames = {};
let visit = null;

const saved = {
  get() { try { return JSON.parse(sessionStorage.getItem(KEY)); } catch { return null; } },
  set(value) { try { sessionStorage.setItem(KEY, JSON.stringify(value)); } catch { /* private window: only a refresh is lost */ } },
};

// ---- sizes: each page is laid out at its natural size, then scaled to the space there is ----

function fit() {
  if (!visit) return;
  for (const [id, frame] of Object.entries(frames)) {
    const glass = frame.parentElement;
    const figure = glass.parentElement;
    const phone = id !== 'screen';
    let width = Number(glass.dataset.width);
    let height = Number(glass.dataset.height);
    let scale = 1;
    glass.style.width = glass.style.height = '';
    if (small.matches && phone) {
      width = glass.clientWidth;
      height = glass.clientHeight;
    } else {
      const border = glass.offsetWidth - glass.clientWidth;
      const room = figure.clientHeight - 40;
      scale = (figure.clientWidth - border) / width;
      if (!small.matches) scale = Math.min(scale, (room - border) / height, phone ? 1 : Infinity);
      glass.style.width = `${Math.floor(width * scale)}px`;
      glass.style.height = `${Math.floor(height * scale)}px`;
    }
    frame.style.width = `${width}px`;
    frame.style.height = `${height}px`;
    frame.style.transform = scale === 1 ? '' : `scale(${scale})`;
  }
}

function choose(id) {
  for (const name of ['host', 'team']) {
    $(name).classList.toggle('chosen', name === id);
    $(`tab-${name}`).setAttribute('aria-selected', String(name === id));
  }
  fit();
}

// ---- what to do next, read from the host's own page ----

function hintText() {
  const page = frames.host.contentDocument;
  const next = page && page.getElementById('slide-next');
  if (!next) return '';
  const label = next.textContent;
  if (page.querySelector('dialog[open]')) return 'Lock the round when you’re ready. The other two teams will finish too.';
  if (page.getElementById('big-screen').textContent.includes('still coming in')) return 'Watch the big screen.';
  if (label === 'End of the quiz') return 'That’s the whole quiz.';
  if (next.disabled) {
    const toCheck = page.querySelectorAll('#host-check .score-row').length;
    if (!toCheck) return 'Watch the big screen.';
    return toCheck === 1 ? 'One answer isn’t a clear match, so it’s yours to judge. Give it a mark on the host’s phone.'
      : `${toCheck} answers aren’t a clear match, so they’re yours to judge. Mark them on the host’s phone.`;
  }
  const open = page.querySelector('#big-screen .answer-counts');
  if (label.startsWith('Start:')) return `Press “${label}” on the host’s phone.`;
  if (label === 'Open the round') return 'Open the round so the teams can answer.';
  if (page.getElementById('slide-play') && open) return 'Play the clip from the host’s phone, then type the tune on your team’s phone.';
  if (label === 'Lock the round') return 'Finish your team’s answers, then lock the round.';
  if (open) return 'Answer on your team’s phone, then press Next on the host’s phone.';
  if (label === 'Show the leaderboard') return 'Every answer is marked. Show the leaderboard.';
  return 'Press Next on the host’s phone.';
}

function hint() {
  if (!visit) return;
  let text = '';
  try { text = hintText(); } catch { /* the page is loading */ }
  if (text && $('hint').textContent !== text) $('hint').textContent = text;
}

// ---- starting and ending ----

function open(started) {
  visit = started;
  saved.set(visit);
  const root = `${base}/s/${visit.id}`;
  const pages = { host: 'host', screen: 'display', team: `team/${visit.team}` };
  const titles = { host: 'Host’s phone', screen: 'Big screen', team: 'Your team’s phone' };
  for (const [id, path] of Object.entries(pages)) {
    const frame = document.createElement('iframe');
    frame.src = `${root}/${path}`;
    frame.title = titles[id];
    frame.allow = 'autoplay; clipboard-write';
    frames[id] = frame;
    $(id).querySelector('.glass').replaceChildren(frame);
  }
  $('intro').hidden = true;
  $('stage').hidden = false;
  $('again').hidden = false;
  document.body.classList.add('running');
  choose('host');
}

function close(message) {
  visit = null;
  saved.set(null);
  for (const id of Object.keys(frames)) { frames[id].remove(); delete frames[id]; }
  $('hint').textContent = '';
  $('intro').hidden = false;
  $('stage').hidden = true;
  $('again').hidden = true;
  document.body.classList.remove('running');
  if (message) $('note').textContent = message;
}

async function start() {
  $('start').disabled = $('again').disabled = true;
  try {
    const res = await fetch(`${base}/api/start`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'The demo didn’t start. Try again in a minute.');
    open(data);
  } catch (err) {
    close(err instanceof TypeError ? 'No connection. Check it and try again.' : err.message);
  }
  $('start').disabled = $('again').disabled = false;
}

async function alive(id) {
  const res = await fetch(`${base}/api/alive/${id}`, { cache: 'no-store' });
  return res.ok ? (await res.json()).alive : null;      // null: can't tell just now
}

async function check() {
  if (!visit || document.hidden) return;
  const id = visit.id;
  const answer = await alive(id).catch(() => null);
  if (answer === false && visit && visit.id === id) close('That quiz was left for a while, so it was cleared away. Start a new one whenever you like.');
}

$('start').addEventListener('click', start);
$('again').addEventListener('click', start);
$('tab-host').addEventListener('click', () => choose('host'));
$('tab-team').addEventListener('click', () => choose('team'));
new ResizeObserver(fit).observe($('stage'));
small.addEventListener('change', fit);
document.addEventListener('visibilitychange', check);
setInterval(check, 30000);
setInterval(hint, 400);

const before = saved.get();
if (before && await alive(before.id).catch(() => false)) open(before);
