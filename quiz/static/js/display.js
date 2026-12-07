// Full-screen scoreboard. Shows published results only.
import { Live, api, debounce, el, pts } from './common.js';

const app = document.getElementById('display-app');
let shownSnapshot = null;
let lastOrder = null;   // team names in the order last shown, for the reorder transition
let revealedNames = new Set();   // final standings rows already on screen

function movement(m) {
  if (m === null || m === undefined) return el('td', { class: 'move' }, '');
  if (m > 0) return el('td', { class: 'move up' }, `▲ ${m}`);
  if (m < 0) return el('td', { class: 'move down' }, `▼ ${-m}`);
  return el('td', { class: 'move' }, '–');
}

function board(data, heading) {
  const final = data.mode === 'final';   // the final table leaves out the last round's column
  const rows = data.leaderboard.map((row, i) => row.hidden
    ? el('tr', { class: 'hidden-row', 'aria-hidden': 'true' },
      el('td', { class: 'rank' }, '?'), el('td', {}, ''), final ? null : el('td', {}, ''), el('td', {}, ''), el('td', {}, ''))
    : el('tr', {
      class: [i === 0 ? 'first' : '', data.mode === 'final' && !revealedNames.has(row.name) ? 'revealed-now' : '']
        .filter(Boolean).join(' '),
      'data-name': row.name,
    },
    el('td', { class: 'rank' }, row.rank),
    el('td', {}, row.name),
    final ? null : el('td', { class: 'num' }, row.round_points === null ? '' : pts(row.round_points)),
    el('td', { class: 'num' }, el('strong', {}, pts(row.total))),
    movement(row.movement)));
  return [
    el('h2', {}, heading),
    el('table', { class: 'board' },
      el('thead', {}, el('tr', {}, el('th', { class: 'rank' }, 'Rank'), el('th', {}, 'Team'),
        final ? null : el('th', { class: 'num' }, data.snapshot.counts_in_total ? data.snapshot.round_title : ''),
        el('th', { class: 'num' }, 'Total'), el('th', { class: 'move' }, 'Move'))),
      el('tbody', {}, ...rows)),
  ];
}

// The trophy waits as a silhouette while places are revealed and turns gold for the winner.
let celebrated = null;   // snapshot whose winner has already been celebrated on this screen
function celebration(data) {
  const art = document.getElementById('trophy-art').content.firstElementChild.cloneNode(true);
  const done = data.reveal && data.reveal.total > 0 && data.reveal.revealed >= data.reveal.total;
  if (!done) {
    return el('div', { class: 'celebration waiting' }, art, el('p', { class: 'winner-label' }, 'And the winner is…'));
  }
  const winners = data.leaderboard.filter(r => r.rank === 1);
  const fresh = celebrated !== data.snapshot.id;
  celebrated = data.snapshot.id;
  return el('div', { class: `celebration won${fresh ? ' fresh' : ''}` }, art,
    el('p', { class: 'winner-label' }, winners.length > 1 ? 'Joint winners' : 'Winners'),
    el('p', { class: 'winner-name' }, winners.map(w => w.name).join(' & ')),
    el('p', { class: 'winner-points' }, `${pts(winners[0].total)} points`));
}

// Rows start where they were on the previous leaderboard and slide to their new places.
function animateFrom(previousOrder) {
  const rows = [...app.querySelectorAll('.board tbody tr')];
  if (!previousOrder || !rows.length || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const height = rows[0].getBoundingClientRect().height;
  for (const [i, row] of rows.entries()) {
    const before = previousOrder.indexOf(row.dataset.name);
    if (before === -1 || before === i) continue;
    row.style.transition = 'none';
    row.style.transform = `translateY(${(before - i) * height}px)`;
  }
  requestAnimationFrame(() => requestAnimationFrame(() => {
    for (const row of rows) { row.style.transition = ''; row.style.transform = ''; }
  }));
}

function render(data) {
  const title = el('h1', { class: 'display-title' }, data.title);
  const nodes = [title];
  if (data.mode === 'waiting') {
    nodes.push(el('p', { class: 'display-message' }, data.waiting_text));
  } else if (data.mode === 'in_progress') {
    nodes.push(el('p', { class: 'display-message' }, `${data.open_rounds.join(' and ')}: round in progress`));
  } else if (data.mode === 'checking') {
    nodes.push(el('p', { class: 'display-message' }, 'Scores are being checked'),
      el('p', { class: 'display-sub' }, data.checking_rounds.join(', ')));
  } else if (data.mode === 'final') {
    nodes.push(el('div', { class: 'final-layout' },
      el('div', { class: 'final-board' }, ...board(data, 'Final standings')),
      celebration(data)));
  } else {
    nodes.push(...board(data, `Standings after ${data.snapshot.round_title}`));
  }
  const isBoard = data.mode === 'final' || data.mode === 'leaderboard';
  const changed = data.snapshot && data.snapshot.id !== shownSnapshot;
  app.replaceChildren(...nodes);
  revealedNames = new Set(data.mode === 'final' ? data.leaderboard.filter(r => !r.hidden).map(r => r.name) : []);
  if (data.mode === 'final') {
    // The final standings are revealed place by place, so rows appear rather than slide.
    shownSnapshot = data.snapshot.id;
    lastOrder = null;
  } else if (isBoard) {
    // Only a newly published leaderboard moves; a plain refresh shows it still.
    if (changed && lastOrder) animateFrom(lastOrder);
    shownSnapshot = data.snapshot.id;
    lastOrder = data.leaderboard.map(r => r.name);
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
