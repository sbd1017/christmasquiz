// Team answer sheet: one shared sheet per team, saved field by field.
import { Live, api, debounce, el, post, pts, randomId, wireLogout } from './common.js';

const device = randomId();
const app = document.getElementById('team-app');
const saveStatus = document.getElementById('save-status');
const devicesNode = document.getElementById('devices');

let state = null;
let layoutKey = '';
// component id -> field record. Survives re-renders so unsaved typing is never thrown away.
const fields = new Map();

function field(cid) {
  if (!fields.has(cid)) {
    fields.set(cid, { cid, server: '', local: '', dirty: false, inflight: false, failed: false, error: '', timer: null });
  }
  return fields.get(cid);
}

// ---- saving ----

function updateSaveStatus() {
  const all = [...fields.values()];
  let text = 'Answers saved';
  let mode = 'idle';
  if (all.some(f => f.failed)) { text = 'Unsaved changes – reconnecting'; mode = 'unsaved'; }
  else if (all.some(f => f.dirty || f.inflight)) { text = 'Saving…'; mode = 'saving'; }
  else if (all.some(f => f.error)) { text = 'Some answers were not saved'; mode = 'error'; }
  saveStatus.textContent = text;
  saveStatus.dataset.state = mode;
}

function showFieldStatus(f) {
  const node = document.getElementById(`status-${f.cid}`);
  if (!node) return;
  node.className = 'field-status';
  if (f.error) { node.textContent = f.error; node.classList.add('unsaved'); }
  else if (f.failed) { node.textContent = 'Not saved yet – will retry'; node.classList.add('unsaved'); }
  else if (f.dirty || f.inflight) node.textContent = 'Saving…';
  else if (f.server && node.dataset.editable === '1') { node.textContent = 'Saved'; node.classList.add('saved'); }
  else node.textContent = '';
}

function refreshField(f) {
  showFieldStatus(f);
  updateSaveStatus();
}

async function save(f) {
  clearTimeout(f.timer);
  if (f.inflight || !f.dirty) return;
  f.inflight = true;
  const sent = f.local;
  refreshField(f);
  try {
    const res = await post('/api/team/answers', { component_id: f.cid, value: sent, device });
    f.server = res.value;
    f.failed = false;
    f.error = '';
    if (f.local === sent) { f.dirty = false; f.local = res.value; }
  } catch (err) {
    if (err.status === 401) { location.reload(); return; }
    if (err.status === 0 || err.status >= 500 || err.status === 429) {
      // Network trouble: keep the change and try again while the round is still open.
      f.failed = true;
      f.timer = setTimeout(() => save(f), 3000);
    } else {
      // Refused by the server (round locked, invalid answer): it was not saved, so say so.
      f.dirty = false;
      f.failed = false;
      f.error = `Not saved: ${err.message.charAt(0).toLowerCase()}${err.message.slice(1)}`;
      f.local = f.server;
      if (err.status === 409 || err.status === 403) loadState();
    }
  } finally {
    f.inflight = false;
  }
  if (f.dirty && !f.failed) save(f);   // typed more while that save was in flight
  refreshField(f);
  syncInput(f);
}

function syncInput(f) {
  const input = document.getElementById(`field-${f.cid}`);
  if (input && document.activeElement !== input && !f.dirty) input.value = f.local;
  const ff = document.querySelector(`.ff[data-cid="${f.cid}"]`);
  if (ff) for (const b of ff.querySelectorAll('button')) b.setAttribute('aria-pressed', String(b.value === f.local));
}

function edit(f, value, immediate) {
  f.local = value;
  f.dirty = value !== f.server;
  f.error = '';
  if (!f.dirty) { clearTimeout(f.timer); refreshField(f); return; }
  refreshField(f);
  clearTimeout(f.timer);
  if (immediate) save(f);
  else f.timer = setTimeout(() => save(f), 700);
}

window.addEventListener('beforeunload', event => {
  if ([...fields.values()].some(f => f.dirty || f.inflight)) {
    event.preventDefault();
    event.returnValue = '';
  }
});

// ---- rendering ----

function pointsNote(q) {
  const total = q.components.reduce((n, c) => n + c.points, 0);
  if (q.type === 'tiebreaker') return 'Tie-breaker: closest wins';
  if (q.components.length > 1) return `${pts(q.components[0].points)} point${q.components[0].points === 1 ? '' : 's'} each`;
  return `${pts(total)} point${total === 1 ? '' : 's'}`;
}

function renderInput(q, c, editable, round) {
  const f = field(c.id);
  if (q.type === 'fact_fiction') {
    const group = el('div', { class: 'ff', role: 'group', 'aria-label': `Question ${q.number}`, 'data-cid': c.id });
    for (const choice of ['FACT', 'FICTION']) {
      group.append(el('button', {
        type: 'button', value: choice, disabled: !editable, 'aria-pressed': String(f.local === choice),
        onclick: () => { edit(f, choice, true); syncInput(f); },
      }, choice));
    }
    return [group, el('div', { class: 'field-status', id: `status-${c.id}`, 'data-editable': editable ? '1' : '0' })];
  }
  const id = `field-${c.id}`;
  const input = el('input', {
    id, type: 'text', maxlength: '200', autocomplete: 'off', value: f.local, disabled: !editable,
    inputmode: q.type === 'tiebreaker' ? 'decimal' : undefined,
    'aria-describedby': `status-${c.id}`,
  });
  input.addEventListener('input', () => edit(f, input.value.trim() === '' ? '' : input.value, false));
  input.addEventListener('blur', () => { if (f.dirty) save(f); });
  input.addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); save(f); } });
  let mark = null;
  if (round.result && round.result.marks && c.points > 0) {
    const got = round.result.marks[String(c.id)];
    mark = el('span', { class: 'mark' }, ` ${pts(got ?? 0)} / ${pts(c.points)}`);
  }
  // Field points are shown only where the parts of a question are worth different amounts.
  const uneven = new Set(q.components.map(x => x.points)).size > 1;
  return [
    el('label', { for: id, class: 'field-label' },
      el('span', {}, el('span', { class: 'visually-hidden' }, `Question ${q.number}: `),
        q.components.length > 1 || q.type === 'tiebreaker' ? c.label : 'Answer'),
      mark || (uneven ? el('span', { class: 'pts' }, `${pts(c.points)} pt`) : null)),
    input,
    el('div', { class: 'field-status', id: `status-${c.id}`, 'data-editable': editable ? '1' : '0' }),
  ];
}

function renderRound(round) {
  const head = el('div', { class: 'round-head' },
    el('h2', {}, round.title),
    el('span', { class: `state ${round.editable ? 'OPEN' : round.state}` }, round.label));
  const body = [head];
  if (round.counts_in_total) body.push(el('p', { class: 'muted small' }, `${pts(round.points)} points available`));
  if (round.result && round.counts_in_total) {
    body.push(el('p', { class: 'result-line' }, `Your score: ${pts(round.result.points)} / ${pts(round.points)}`));
  }
  if (round.result && round.result.tiebreak && round.result.tiebreak.distance !== null) {
    body.push(el('p', { class: 'result-line' }, `Your tie-breaker answer was ${pts(round.result.tiebreak.distance)} away`));
  }
  for (const q of round.questions) {
    const parts = [];
    if (q.prompt) parts.push(el('p', { class: 'qprompt' }, q.prompt));
    const fieldsNode = el('div', { class: 'fields' });
    for (const c of q.components) fieldsNode.append(el('div', {}, ...renderInput(q, c, round.editable, round)));
    parts.push(fieldsNode);
    if (q.type === 'fact_fiction' && round.result) {
      const got = round.result.marks[String(q.components[0].id)];
      parts.push(el('p', { class: 'mark' }, `${pts(got ?? 0)} / ${pts(q.components[0].points)}`));
    }
    body.push(el('div', { class: 'question' },
      el('div', { class: 'qnum', title: pointsNote(q) }, `Q${q.number}`),
      el('div', {}, ...parts, el('p', { class: 'muted small' }, pointsNote(q)))));
  }
  return body;
}

function applyAnswers(round) {
  for (const q of round.questions) {
    for (const c of q.components) {
      const f = field(c.id);
      const saved = round.answers[String(c.id)];
      f.server = saved ? saved.value : '';
      if (!f.dirty && !f.inflight) f.local = f.server;
      if (!round.editable && f.dirty) {
        // The round closed with this change unsaved: the server would refuse it now.
        f.dirty = false;
        f.failed = false;
        clearTimeout(f.timer);
        f.error = 'Not saved: the round was locked first';
        f.local = f.server;
      }
    }
  }
}

function render() {
  devicesNode.textContent = `${state.devices || 1} device${state.devices === 1 ? '' : 's'} connected`;
  if (!state.event_enabled) {
    layoutKey = 'closed';
    app.replaceChildren(el('p', { class: 'notice' }, state.closed_text));
    return;
  }
  for (const round of state.rounds) applyAnswers(round);
  // Rebuild the page only when its shape changes, so typing and focus aren't disturbed.
  const key = JSON.stringify([state.standing, !!state.standing_held_ms, state.rounds.map(r => [r.id, r.state, r.editable, r.label, !!r.result,
    r.questions.map(q => [q.id, q.prompt, q.components.map(c => [c.id, c.label])])])]);
  if (key !== layoutKey) {
    layoutKey = key;
    const focused = document.activeElement && document.activeElement.id;
    const current = state.rounds.filter(r => r.editable || r.state === 'LOCKED' || r.state === 'SCORING');
    const previous = state.rounds.filter(r => !current.includes(r)).reverse();
    const nodes = [];
    if (state.standing) {
      nodes.push(el('p', { class: 'notice' },
        `Position ${state.standing.rank} of ${state.standing.teams} · ${pts(state.standing.total)} points`));
    } else if (state.standing_held_ms) {
      nodes.push(el('p', { class: 'notice' }, state.held_for === 'final'
        ? 'Eyes on the big screen: the final standings are being revealed'
        : 'Eyes on the big screen: the standings are coming in'));
    }
    if (!state.rounds.some(r => r.editable)) nodes.push(el('div', { class: 'panel waiting' }, state.waiting_text));
    for (const round of current) nodes.push(el('section', { class: 'panel' }, ...renderRound(round)));
    if (previous.length) {
      nodes.push(el('h2', {}, 'Previous rounds'));
      for (const round of previous) {
        nodes.push(el('details', { class: 'round-record' },
          el('summary', {}, round.title + (round.result && round.counts_in_total
            ? ` – ${pts(round.result.points)} / ${pts(round.points)}` : '')),
          el('div', { class: 'inner' }, ...renderRound(round).slice(1))));
      }
    }
    app.replaceChildren(...nodes);
    if (focused) {
      const again = document.getElementById(focused);
      if (again && !again.disabled) again.focus();
    }
  }
  for (const f of fields.values()) { syncInput(f); showFieldStatus(f); }
  updateSaveStatus();
}

let heldTimer = null;
async function loadState() {
  try {
    const data = await api('/api/team/state');
    state = data;
    render();
    // Positions are held back while the display reveals the final standings; fetch them when it ends.
    clearTimeout(heldTimer);
    if (data.standing_held_ms) heldTimer = setTimeout(loadState, data.standing_held_ms + 500);
    return data;
  } catch (err) {
    if (err.status === 401) location.reload();
    return null;
  }
}

const refresh = debounce(loadState, 250);

function onEvents(events) {
  for (const event of events) {
    if (event.type === 'answer') {
      if (event.device === device) continue;
      const f = field(event.component_id);
      f.server = event.value;
      // Most recent saved value wins, unless this device is mid-edit on the same field.
      if (!f.dirty && !f.inflight) {
        f.local = event.value;
        f.error = '';
        syncInput(f);
        showFieldStatus(f);
      }
    } else if (event.type === 'presence') {
      state.devices = event.devices;
      devicesNode.textContent = `${event.devices} device${event.devices === 1 ? '' : 's'} connected`;
    } else {
      refresh();
    }
  }
  updateSaveStatus();
}

wireLogout();
const first = await loadState();
if (first) {
  const live = new Live({ role: 'team', device, onEvents, onReset: refresh });
  live.start(first.live);
}
