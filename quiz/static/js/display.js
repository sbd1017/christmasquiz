// The big screen: questions and answers as the host moves through them, and published standings.
import { Live, api, debounce, el, mediaUrl, pts } from './common.js';

const app = document.getElementById('display-app');
// The reveal being played (final standings, or standings fading in after a publish), when it started on
// this screen's clock (null: waiting for the scoreboard to come into view), and its plan.
const runs = { final: { key: null, t0: 0 }, reveal: { key: null, t0: 0, plan: null, snapshot: null } };
let lastData = null;
let timers = [];

function art(id) {
  return document.getElementById(id).content.firstElementChild.cloneNode(true);
}

const points = n => `${pts(n)} point${n === 1 ? '' : 's'}`;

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
      el('p', { class: 'podium-points' }, points(row.total))))));
}

// ---- final standings: they reveal themselves, then the trophy goes gold for the winner ----

function celebration(board) {
  const winners = board.filter(r => r.rank === 1);
  const onTiebreak = board.some(r => r.rank > 1 && r.total === winners[0].total);
  return el('div', { class: 'celebration waiting' }, art('trophy-art'),
    el('p', { class: 'winner-label wait-only' }, 'And the winner is…'),
    el('p', { class: 'winner-label won-only' }, winners.length > 1 ? 'Joint winners' : 'Winners'),
    el('p', { class: 'winner-name won-only' }, winners.map(w => w.name).join(' & ')),
    el('p', { class: 'winner-points won-only' }, `${points(winners[0].total)}${onTiebreak ? ', won on the tie-breaker' : ''}`));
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

// ---- question and answer slides ----

// The largest text, between max and min (in vh), that fits the element's space.
function fit(node) {
  const { max, min } = node.dataset;
  for (let size = Number(max); size >= Number(min); size -= .2) {
    node.style.fontSize = `${size}vh`;
    if (node.scrollHeight <= node.clientHeight + 1 && node.scrollWidth <= node.clientWidth + 1) return;
  }
}

const fitted = (cls, max, min, ...children) => el('div', { class: `fit ${cls}`, 'data-max': String(max), 'data-min': String(min) }, ...children);
const picture = (name, alt, cls = 'slide-image') => el('div', { class: cls }, el('img', { src: mediaUrl(name), alt }));

function recap(s) {
  if (s.recap.every(q => q.image)) {
    const grid = el('ol', { class: 'recap-pictures' }, ...s.recap.map(q => el('li', {},
      picture(q.image, `Picture for question ${q.number}`, 'recap-picture'), el('span', { class: 'recap-number' }, q.number))));
    grid.style.setProperty('--across', Math.ceil(s.recap.length / (s.recap.length > 4 ? 2 : 1)));
    return grid;
  }
  return fitted('recap-list', 4.4, 1.6, el('ol', {}, ...s.recap.map(q => el('li', {}, el('span', { class: 'recap-number' }, q.number),
    el('span', {}, q.prompt || `Question ${q.number}`)))));
}

function slideBody(s) {
  if (s.kind === 'round') {
    const facts = [`${s.questions} question${s.questions === 1 ? '' : 's'}`, s.points ? points(s.points) : ''].filter(Boolean);
    return el('div', { class: 'slide-title' }, el('h1', {}, s.round_title), el('p', {}, facts.join(' · ')));
  }
  if (s.kind === 'answers') return el('div', { class: 'slide-title' }, el('h1', {}, 'The answers'), el('p', {}, s.round_title));
  if (s.kind === 'recap') return recap(s);
  const text = [];
  if (s.kind === 'answer') {
    if (s.prompt) text.push(el('p', { class: 'slide-asked' }, s.prompt));
    text.push(...s.answers.map(a => el('p', { class: 'slide-answer' }, a.label ? el('span', { class: 'slide-label' }, a.label) : null, a.answer || '–')));
  } else {
    if (s.prompt || !s.image) text.push(el('p', { class: 'slide-prompt' }, s.prompt || `Question ${s.number}`));
    if (s.fact_fiction) text.push(el('p', { class: 'slide-asked' }, 'Fact or fiction?'));
    if (s.fields.length) text.push(el('p', { class: 'slide-asked' }, s.fields.join(' · ')));
  }
  if (s.audio) text.push(el('div', { class: 'clip', id: 'clip', 'aria-hidden': 'true' }, ...[1, 2, 3, 4, 5].map(() => el('i', {}))));
  return el('div', { class: `slide-body${s.image ? ' with-image' : ''}${text.length ? '' : ' image-only'}` },
    s.image ? picture(s.image, `Picture for question ${s.number}`) : null,
    text.length ? fitted('slide-text', s.image ? 6 : 8, 2, ...text) : null);
}

function slideView(s) {
  if (s.kind === 'round' || s.kind === 'answers') return [slideBody(s)];
  const where = s.kind === 'recap' ? 'All questions' : `${s.kind === 'answer' ? 'Answer' : 'Question'} ${s.number} of ${s.questions}`;
  return [el('header', { class: 'slide-head' }, el('h1', { class: 'display-title' }, s.round_title),
    s.kind === 'answer' ? null : el('span', { class: `slide-state${s.open ? ' open' : ''}` }, s.open ? 'Answers open' : 'Answers closed'),
    el('span', { class: 'slide-count' }, where)), slideBody(s)];
}

// ---- sound: clips the host starts. Browsers stay silent until somebody has clicked the page once. ----

const sound = new Audio();
sound.preload = 'auto';
let clipStarted = null;
let preloaded = [];
// In the public demo the visitor has already pressed Start on the page around this one, which counts.
let soundOn = 'demo' in document.body.dataset || !!(navigator.userActivation && navigator.userActivation.hasBeenActive);
const soundButton = el('button', { type: 'button', class: 'sound-button', hidden: true }, 'Click to turn on sound');
document.body.append(soundButton);

function showClip() {
  const clip = document.getElementById('clip');
  if (clip) clip.classList.toggle('playing', !sound.paused && !sound.ended);
}
for (const name of ['playing', 'pause', 'ended']) sound.addEventListener(name, showClip);

async function playClip() {
  try {
    await sound.play();
    soundOn = true;             // allowed without a click, so there's nothing to turn on
    soundButton.hidden = true;
  } catch (err) {
    if (err.name !== 'NotAllowedError') return;
    soundOn = false;
    soundButton.hidden = false;
  }
}

function chime() {
  const ctx = new AudioContext();
  const gain = ctx.createGain();
  gain.connect(ctx.destination);
  gain.gain.setValueAtTime(.2, ctx.currentTime);
  gain.gain.exponentialRampToValueAtTime(.001, ctx.currentTime + .9);
  for (const [i, pitch] of [659, 880].entries()) {
    const tone = ctx.createOscillator();
    tone.frequency.value = pitch;
    tone.connect(gain);
    tone.start(ctx.currentTime + i * .15);
    tone.stop(ctx.currentTime + .9);
  }
  setTimeout(() => ctx.close(), 1200);
}

document.addEventListener('click', () => {
  if (soundOn) return;
  soundOn = true;
  soundButton.hidden = true;
  if (clipStarted) playClip();
  else if (lastData && lastData.has_clips) chime();      // lets the host hear that sound is getting through
});

function updateSound(data) {
  soundButton.hidden = soundOn || !data.has_clips || !['waiting', 'slide'].includes(data.mode);   // never over standings
  const s = data.slide;
  if (s && s.audio && sound.dataset.name !== s.audio) {
    sound.dataset.name = s.audio;
    sound.src = mediaUrl(s.audio);
  }
  const started = s && s.clip ? s.clip.started : null;
  if (started === clipStarted) return;
  clipStarted = started;
  sound.pause();
  // A screen that joins late stays quiet rather than starting a clip everyone else has heard.
  if (started && s.clip.elapsed < 10000) {
    sound.currentTime = 0;
    playClip();
  }
}

let drawnSlide = null;
let drawnId = null;

function renderSlide(data) {
  const { clip, preload, ...shown } = data.slide;
  preloaded = preload.map(name => {
    const node = /\.(mp3|m4a|ogg|wav)$/.test(name) ? new Audio() : new Image();
    node.src = mediaUrl(name);
    return node;
  });
  const key = JSON.stringify(shown);
  if (key === drawnSlide) return;      // nothing on this slide changed: leave it be
  app.className = `display slide-mode${drawnId === shown.id ? '' : ' arriving'}`;
  app.replaceChildren(...slideView(shown));
  app.querySelectorAll('.fit').forEach(fit);
  drawnSlide = key;
  drawnId = shown.id;
  showClip();
}

window.addEventListener('resize', debounce(() => app.querySelectorAll('.fit').forEach(fit), 150));

function render(data) {
  lastData = data;
  updateSound(data);
  if (data.mode === 'slide') {
    timers.forEach(clearTimeout);
    timers = [];
    renderSlide(data);
    return;
  }
  drawnSlide = drawnId = null;
  app.className = 'display';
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
