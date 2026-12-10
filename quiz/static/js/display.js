// Full-screen scoreboard. Shows published results only.
import { Live, api, debounce, el, pts } from './common.js';

const app = document.getElementById('display-app');
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
let shownSnapshot = null;
let lastPositions = null;   // where each team's row and character were last drawn, for the slide to new places
let finalRun = { key: null, t0: 0 };   // the final reveal being played, and when it started on this screen's clock
let introRun = { key: null, t0: 0 };   // the same for the character intro
let timers = [];

function art(id) {
  return document.getElementById(id).content.firstElementChild.cloneNode(true);
}

function ordinal(n) {
  const tens = n % 100;
  if (tens >= 11 && tens <= 13) return `${n}th`;
  return `${n}${{ 1: 'st', 2: 'nd', 3: 'rd' }[n % 10] || 'th'}`;
}

function movement(m) {
  if (m === null || m === undefined) return el('td', { class: 'move' }, '');
  if (m > 0) return el('td', { class: 'move up' }, `▲ ${m}`);
  if (m < 0) return el('td', { class: 'move down' }, `▼ ${-m}`);
  return el('td', { class: 'move' }, '–');
}

function table(data) {
  return el('table', { class: 'board' },
    el('thead', {}, el('tr', {}, el('th', { class: 'rank' }, 'Rank'), el('th', {}, 'Team'),
      el('th', { class: 'num' }, data.snapshot.counts_in_total ? data.snapshot.round_title : ''),
      el('th', { class: 'num' }, 'Total'), el('th', { class: 'move' }, 'Move'))),
    el('tbody', {}, ...data.leaderboard.map((row, i) => el('tr', { class: i === 0 ? 'first' : '', 'data-flip': `row:${row.name}` },
      el('td', { class: 'rank' }, row.rank),
      el('td', {}, row.name),
      el('td', { class: 'num' }, row.round_points === null ? '' : pts(row.round_points)),
      el('td', { class: 'num' }, el('strong', {}, pts(row.total))),
      movement(row.movement)))));
}

// ---- podium: second place on the left, first in the middle, third on the right ----

const SLOT_ORDER = [1, 0, 2];

function podium(board, sequence, intro) {
  const rows = SLOT_ORDER.filter(i => board[i]).map(i => board[i]);
  const step = row => `rank-${Math.min(row.rank, 3)}`;
  return el('div', { class: `podium${sequence ? ' sequence' : ''}${intro ? ' intro' : ''}` },
    el('div', { class: 'podium-stands' }, ...rows.map(row => el('div', { class: `podium-stand ${step(row)}` },
      el('div', { class: 'podium-figure', 'data-rank': row.rank, 'data-mascot': row.mascot, 'data-flip': `fig:${row.name}` },
        art(`mascot-${row.mascot}`)),
      el('div', { class: 'podium-step' }, el('span', {}, row.rank))))),
    el('div', { class: 'podium-labels' }, ...rows.map(row => el('div', { class: 'podium-label', 'data-rank': row.rank },
      el('p', { class: 'podium-name' }, row.name),
      el('p', { class: 'podium-points' }, `${pts(row.total)} points`)))));
}

// ---- final standings: they reveal themselves, then the trophy goes gold for the winner ----

function celebration(board) {
  const winners = board.filter(r => r.rank === 1);
  const onTiebreak = board.some(r => r.rank > 1 && r.total === winners[0].total);
  return el('div', { class: 'celebration waiting' }, art('trophy-art'),
    el('p', { class: 'winner-label wait-only' }, 'And the winner is…'),
    el('p', { class: 'winner-label won-only' }, winners.length > 1 ? 'Joint winners' : 'Winners'),
    el('p', { class: 'winner-name won-only' }, winners.map(w => w.name).join(' & ')),
    el('p', { class: 'winner-points won-only' }, `${pts(winners[0].total)} points${onTiebreak ? ', won on the tie-breaker' : ''}`));
}

function finalView(data) {
  const board = data.leaderboard;
  const others = board.slice(3);
  return el('div', { class: 'final-layout' },
    el('div', { class: 'final-stage' },
      el('h2', {}, 'Final standings'),
      podium(board, true),
      others.length ? el('p', { class: 'also' }, ...others.map(r =>
        el('span', {}, `${ordinal(r.rank)} ${r.name} · ${pts(r.total)}`))) : null),
    celebration(board));
}

function show(node, settled) {
  node.classList.add('shown');
  if (settled) node.classList.add('settled');
}

// Plays the reveal on the server's timeline, so a refresh or a late screen joins it where it has got to.
function playFinal(data) {
  const f = data.final;
  const key = `${f.started}|${data.snapshot.id}`;
  if (finalRun.key !== key) finalRun = { key, t0: performance.now() - f.elapsed };
  const now = performance.now() - finalRun.t0;
  const winnerStep = f.steps.find(s => s.rank === 1);
  const events = f.steps.map(s => ({
    at: s.at, run: settled => app.querySelectorAll(`.podium [data-rank="${s.rank}"]`).forEach(n => show(n, settled)),
  }));
  const also = app.querySelector('.also');
  if (also) events.push({ at: f.others_at, run: settled => show(also, settled) });
  const cel = app.querySelector('.celebration');
  events.push({
    at: (winnerStep ? winnerStep.at : 0) + 700,
    run: settled => { cel.classList.replace('waiting', 'won'); if (!settled) cel.classList.add('fresh'); },
  });
  for (const e of events) {
    if (e.at <= now) e.run(now - e.at > 1500);
    else timers.push(setTimeout(() => e.run(false), e.at - now));
  }
}

// The first time scores are published the characters arrive one at a time, on the server's timeline.
function playIntro(data) {
  const intro = data.intro;
  if (introRun.key !== intro.started) introRun = { key: intro.started, t0: performance.now() - intro.elapsed };
  const now = performance.now() - introRun.t0;
  for (const s of intro.steps) {
    const run = settled => app.querySelectorAll(`.podium.intro [data-mascot="${s.mascot}"]`).forEach(n => show(n, settled));
    if (s.at <= now) run(now - s.at > 1500);
    else timers.push(setTimeout(() => run(false), s.at - now));
  }
}

// ---- moving teams to their new places ----

function positions() {
  const map = new Map();
  for (const node of app.querySelectorAll('[data-flip]')) map.set(node.dataset.flip, node.getBoundingClientRect());
  return map;
}

// Rows and characters start where they were on the previous leaderboard and slide to their new places.
function slideFrom(before) {
  if (!before || reducedMotion.matches) return;
  const moved = [];
  for (const node of app.querySelectorAll('[data-flip]')) {
    const old = before.get(node.dataset.flip);
    if (!old) continue;
    const now = node.getBoundingClientRect();
    const dx = old.left - now.left;
    const dy = old.top - now.top;
    if (Math.abs(dx) < 1 && Math.abs(dy) < 1) continue;
    node.style.transition = 'none';
    node.style.transform = `translate(${dx}px, ${dy}px)`;
    moved.push(node);
  }
  requestAnimationFrame(() => requestAnimationFrame(() => {
    for (const node of moved) { node.style.transition = ''; node.style.transform = ''; }
  }));
}

function render(data) {
  timers.forEach(clearTimeout);
  timers = [];
  if (app.querySelector('.board-layout')) lastPositions = positions();
  const nodes = [el('h1', { class: 'display-title' }, data.title)];
  if (data.mode === 'waiting') {
    nodes.push(el('p', { class: 'display-message' }, data.waiting_text));
  } else if (data.mode === 'in_progress') {
    nodes.push(el('p', { class: 'display-message' }, `${data.open_rounds.join(' and ')}: round in progress`));
  } else if (data.mode === 'checking') {
    nodes.push(el('p', { class: 'display-message' }, 'Scores are being checked'),
      el('p', { class: 'display-sub' }, data.checking_rounds.join(', ')));
  } else if (data.mode === 'final') {
    nodes.push(finalView(data));
  } else {
    nodes.push(el('h2', {}, `Standings after ${data.snapshot.round_title}`),
      el('div', { class: 'board-layout' }, el('div', { class: 'board-wrap' }, table(data)),
        podium(data.leaderboard, false, Boolean(data.intro))));
  }
  app.replaceChildren(...nodes);
  if (data.mode === 'final') {
    playFinal(data);
    shownSnapshot = data.snapshot.id;
    lastPositions = null;
  } else if (data.mode === 'leaderboard') {
    // Only a newly published leaderboard moves; a plain refresh shows it still.
    if (data.snapshot.id !== shownSnapshot) slideFrom(lastPositions);
    shownSnapshot = data.snapshot.id;
    if (data.intro) playIntro(data);
  }
}

async function load() {
  try {
    const data = await api('/api/display/state');
    render(data);
    return data;
  } catch (err) {
    if (err.status === 401) location.reload();
    return null;
  }
}

const refresh = debounce(load, 300);
const first = await load();
if (first) new Live({ role: 'display', onEvents: refresh, onReset: refresh }).start(first.live);
