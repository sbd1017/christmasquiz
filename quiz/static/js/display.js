// Full-screen scoreboard. Shows published results only.
import { Live, api, debounce, el, pts } from './common.js';

const app = document.getElementById('display-app');
// The reveal being played (final standings, or standings fading in after a publish), when it started on
// this screen's clock (null: waiting for the scoreboard to come into view), and its plan.
const runs = { final: { key: null, t0: 0 }, reveal: { key: null, t0: 0, plan: null, snapshot: null } };
let lastData = null;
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
    el('tbody', {}, ...data.leaderboard.map((row, i) => el('tr', { class: i === 0 ? 'first' : '', 'data-name': row.name },
      el('td', { class: 'rank' }, row.rank),
      el('td', {}, row.name),
      el('td', { class: 'num' }, row.round_points === null ? '' : pts(row.round_points)),
      el('td', { class: 'num' }, el('strong', {}, pts(row.total))),
      movement(row.movement)))));
}

// ---- podium: second place on the left, first in the middle, third on the right ----

const SLOT_ORDER = [1, 0, 2];

function podium(board, sequence) {
  const rows = SLOT_ORDER.filter(i => board[i]).map(i => board[i]);
  const step = row => `rank-${Math.min(row.rank, 3)}`;
  return el('div', { class: `podium${sequence ? ' sequence' : ''}` },
    el('div', { class: 'podium-stands' }, ...rows.map(row => el('div', { class: `podium-stand ${step(row)}` },
      el('div', { class: 'podium-figure', 'data-rank': row.rank, 'data-name': row.name },
        art(`mascot-${row.mascot}`)),
      el('div', { class: 'podium-step' }, el('span', {}, row.rank))))),
    el('div', { class: 'podium-labels' }, ...rows.map(row => el('div', { class: 'podium-label', 'data-rank': row.rank, 'data-name': row.name },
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

// Reveals follow the server's clock, so a refresh or a late screen joins one where it has got to. But if
// the scoreboard is out of sight when a reveal starts (behind the slides, or in a background tab), it
// waits and plays from the beginning once the scoreboard is on screen, rather than all at once.
function clock(run, key, elapsed, doneAt) {
  if (run.key !== key) {
    run.key = key;
    run.t0 = document.hidden && elapsed < doneAt ? null : performance.now() - elapsed;
  }
  return run.t0 === null ? null : performance.now() - run.t0;
}

document.addEventListener('visibilitychange', () => {
  if (document.hidden || !lastData) return;
  let waiting = false;
  for (const run of Object.values(runs)) {
    if (run.key && run.t0 === null) { run.t0 = performance.now(); waiting = true; }
  }
  if (waiting) render(lastData);
});

function playFinal(data) {
  const f = data.final;
  const now = clock(runs.final, `${f.started}|${data.snapshot.id}`, f.elapsed, f.done_at);
  if (now === null) return;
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

// After each publish the teams fade in one at a time: each team's table row, podium name and character
// together. A reveal that is waiting for the screen, or still playing on it, outlasts the server's.
function currentReveal(data) {
  if (data.mode !== 'leaderboard') return null;
  if (data.reveal) return data.reveal;
  const r = runs.reveal;
  if (r.plan && r.snapshot === data.snapshot.id && (r.t0 === null || performance.now() - r.t0 < r.plan.done_at)) return r.plan;
  return null;
}

function playReveal(data, r) {
  const run = runs.reveal;
  const now = clock(run, r.started, r.elapsed, r.done_at);
  run.plan = r;
  run.snapshot = data.snapshot.id;
  if (now === null) return;
  for (const s of r.steps) {
    const appear = settled => s.names.forEach(name =>
      app.querySelectorAll(`.board-layout.reveal [data-name="${CSS.escape(name)}"]`).forEach(n => show(n, settled)));
    if (s.at <= now) appear(now - s.at > 1500);
    else timers.push(setTimeout(() => appear(false), s.at - now));
  }
}

function render(data) {
  lastData = data;
  timers.forEach(clearTimeout);
  timers = [];
  const reveal = currentReveal(data);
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
      el('div', { class: `board-layout${reveal ? ' reveal' : ''}` }, el('div', { class: 'board-wrap' }, table(data)),
        podium(data.leaderboard, false)));
  }
  app.replaceChildren(...nodes);
  if (data.mode === 'final') playFinal(data);
  else if (reveal) playReveal(data, reveal);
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
