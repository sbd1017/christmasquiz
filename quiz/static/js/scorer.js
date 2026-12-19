// Scoring: mark locked answers. Draft marks stay private until the host publishes.
import { checkList, correctCell } from './check.js';
import { Live, api, debounce, el, post, pts, toast, wireLogout } from './common.js';

const app = document.getElementById('scorer-app');
let overview = null;
let detail = null;
let roundId = null;
let view = 'check';     // 'check' (answers that need a person), 'team' or 'question'
let teamId = null;
let questionId = null;
let pendingRender = false;

const TYPE_TEXT = { text: 'Text', multi_text: 'Text', fact_fiction: 'Fact or fiction', tiebreaker: 'Tie-breaker' };

async function setMark(team, comp, value) {
  try {
    await post('/api/scorer/marks', { team_id: team.id, component_id: comp.id, points: value });
    team.marks[String(comp.id)] = { points: value, auto: false };
    await loadAll();
  } catch (err) {
    toast(err.message, true);
  }
}

function markButtons(team, comp) {
  const current = team.marks[String(comp.id)];
  const group = el('div', { class: 'points', role: 'group', 'aria-label': `Points for ${team.name}` });
  for (const value of comp.allowed) {
    group.append(el('button', {
      type: 'button', disabled: !detail.editable,
      'aria-pressed': String(current !== undefined && Math.abs(current.points - value) < 1e-9),
      onclick: () => setMark(team, comp, value),
    }, pts(value)));
  }
  return el('div', {}, group,
    current ? (current.auto ? el('span', { class: 'tag' }, 'auto') : null) : el('span', { class: 'no small' }, 'Not marked'));
}

function answerCell(team, comp) {
  const value = team.answers[String(comp.id)];
  return el('div', { class: value ? 'answer' : 'answer empty' }, value || 'No answer');
}

function row(title, team, comp) {
  return el('div', { class: 'score-row' },
    el('div', {}, title),
    answerCell(team, comp),
    correctCell(comp),
    comp.points > 0 ? markButtons(team, comp) : el('span', { class: 'muted small' }, 'Not marked'));
}

function teamView() {
  const team = detail.teams.find(t => t.id === teamId) || detail.teams[0];
  if (!team) return el('p', {}, 'No active teams.');
  teamId = team.id;
  const rows = [];
  for (const q of detail.questions) {
    for (const c of q.components) {
      rows.push(row(el('span', {}, el('strong', {}, `Q${q.number}`), q.components.length > 1 ? ` ${c.label}` : '',
        el('div', { class: 'muted small' }, TYPE_TEXT[q.type])), team, c));
    }
  }
  const note = el('textarea', { id: 'note', maxlength: '500', rows: 2 });
  note.value = team.note;
  note.addEventListener('blur', async () => {
    if (note.value === team.note) { flushRender(); return; }
    try {
      await post(`/api/scorer/rounds/${detail.id}/teams/${team.id}/note`, { note: note.value });
      team.note = note.value;
      toast('Note saved');
    } catch (err) { toast(err.message, true); }
    flushRender();
  });
  const toggle = el('button', {
    type: 'button', class: team.marked ? 'button' : 'button primary', disabled: !detail.editable,
    onclick: async () => {
      try {
        await post(`/api/scorer/rounds/${detail.id}/teams/${team.id}/marked`, { marked: !team.marked });
        toast(team.marked ? 'Marked as unfinished' : `${team.name} completely scored`);
        await loadAll();
      } catch (err) { toast(err.message, true); }
    },
  }, team.marked ? 'Mark as unfinished' : 'Mark team as completely scored');
  return el('div', {},
    el('div', { class: 'panel-head' }, el('h2', {}, team.name),
      el('span', { class: 'result-line' }, `${pts(team.points)} / ${pts(detail.points)}`),
      team.reopened ? el('span', { class: 'no' }, 'Reopened by the host: answers may still change') : null),
    ...rows,
    el('div', { class: 'field' }, el('label', { for: 'note' }, 'Private scoring note'), note),
    el('div', { class: 'actions' }, toggle));
}

function questionView() {
  const options = detail.questions.flatMap(q => q.components.map(c => ({ q, c })));
  const current = options.find(o => o.c.id === questionId) || options[0];
  if (!current) return el('p', {}, 'No questions.');
  questionId = current.c.id;
  const select = el('select', { id: 'question-pick', onchange: () => { questionId = Number(select.value); render(); } },
    ...options.map(o => el('option', { value: o.c.id, selected: o.c.id === questionId },
      `Q${o.q.number}${o.q.components.length > 1 ? ` – ${o.c.label}` : ''}`)));
  return el('div', {},
    el('div', { class: 'field' }, el('label', { for: 'question-pick' }, 'Question'), select),
    el('div', { class: 'panel' }, el('strong', {}, 'Correct: '), correctCell(current.c)),
    ...detail.teams.map(t => row(el('strong', {}, t.name), t, current.c)));
}

function overviewTable() {
  const rounds = overview.rounds.filter(r => r.state !== 'WAITING' && r.counts_in_total);
  if (!rounds.length) return null;
  return el('section', { class: 'panel' },
    el('h2', {}, 'Draft totals'),
    el('p', { class: 'muted small' }, 'Not visible to teams or the display until the host publishes.'),
    el('div', { class: 'table-wrap' }, el('table', {},
      el('thead', {}, el('tr', {}, el('th', {}, 'Team'), ...rounds.map(r => el('th', { class: 'num' }, r.title)), el('th', { class: 'num' }, 'Total'))),
      el('tbody', {}, ...overview.teams.map(t => {
        let total = 0;
        const cells = rounds.map(r => {
          const s = r.teams[String(t.id)];
          total += s.points;
          return el('td', { class: 'num' }, pts(s.points), ' ', el('span', { class: s.marked ? 'yes' : 'no' }, s.marked ? '✓' : '…'));
        });
        return el('tr', {}, el('td', {}, t.name), ...cells, el('td', { class: 'num' }, el('strong', {}, pts(total))));
      })))));
}

function render() {
  if (document.activeElement && document.activeElement.tagName === 'TEXTAREA') { pendingRender = true; return; }
  pendingRender = false;
  const rounds = overview.rounds.filter(r => r.markable || r.state === 'FINISHED');
  if (!rounds.length) {
    app.replaceChildren(el('p', { class: 'notice' }, 'Nothing to mark yet. Rounds appear here once the host locks them.'),
      overviewTable() || '');
    return;
  }
  if (!rounds.some(r => r.id === roundId)) roundId = (rounds.find(r => r.state !== 'FINISHED' && r.state !== 'PUBLISHED') || rounds[0]).id;
  const tabs = el('div', { class: 'tabs', role: 'group', 'aria-label': 'Round' },
    ...rounds.map(r => el('button', { type: 'button', class: 'button small', 'aria-pressed': String(r.id === roundId),
      onclick: () => { roundId = r.id; loadAll(); } }, r.title)));
  const waiting = detail && detail.id === roundId ? detail.to_check.length : 0;
  const viewTabs = el('div', { class: 'tabs', role: 'group', 'aria-label': 'View' },
    el('button', { type: 'button', class: 'button small', 'aria-pressed': String(view === 'check'), onclick: () => { view = 'check'; render(); } }, `To check (${waiting})`),
    el('button', { type: 'button', class: 'button small', 'aria-pressed': String(view === 'team'), onclick: () => { view = 'team'; render(); } }, 'By team'),
    el('button', { type: 'button', class: 'button small', 'aria-pressed': String(view === 'question'), onclick: () => { view = 'question'; render(); } }, 'By question'));
  const nodes = [tabs];
  if (detail && detail.id === roundId) {
    const status = detail.editable ? '' : 'This round is finished: marks are read-only.';
    if (detail.tiebreak) {
      nodes.push(el('section', { class: 'panel' }, el('h2', {}, 'Tie-breaker'),
        el('p', {}, `Correct figure: ${detail.tiebreak.correct}. Worked out automatically; nothing to mark.`),
        el('table', {}, el('tbody', {}, ...detail.tiebreak.results.map(r => el('tr', {}, el('td', {}, r.name),
          el('td', { class: 'num' }, r.answer ?? '–'), el('td', { class: 'num' }, r.distance === null ? 'No answer' : `${pts(r.distance)} away`)))))));
    } else {
      const picker = el('ul', { class: 'team-picker' }, ...detail.teams.map(t => el('li', {}, el('button', {
        type: 'button', 'aria-current': String(view === 'team' && t.id === teamId),
        onclick: () => { view = 'team'; teamId = t.id; render(); },
      }, el('span', {}, t.name), el('span', { class: t.marked ? 'yes' : 'no' }, t.marked ? `${pts(t.points)} ✓` : pts(t.points))))));
      nodes.push(viewTabs, status ? el('p', { class: 'notice' }, status) : '',
        el('div', { class: 'layout-2' }, el('aside', {}, el('h2', {}, 'Teams'), picker),
          el('section', { class: 'panel' }, view === 'check' ? checkList(detail, loadAll) : view === 'team' ? teamView() : questionView())));
    }
  }
  nodes.push(overviewTable() || '');
  app.replaceChildren(...nodes);
}

function flushRender() { if (pendingRender) render(); }

async function loadAll() {
  try {
    overview = await api('/api/scorer/state');
    const rounds = overview.rounds.filter(r => r.markable || r.state === 'FINISHED');
    if (!rounds.some(r => r.id === roundId)) {
      roundId = rounds.length ? (rounds.find(r => r.state === 'LOCKED' || r.state === 'SCORING') || rounds[0]).id : null;
    }
    detail = roundId ? await api(`/api/scorer/rounds/${roundId}`) : null;
    render();
    return overview;
  } catch (err) {
    if (err.status === 401) location.reload();
    else toast(err.message, true);
    return null;
  }
}

const refresh = debounce(loadAll, 500);
wireLogout();
const first = await loadAll();
// The host can use this page too; the server accepts either sign-in for the scorer channel.
if (first) new Live({ role: 'scorer', onEvents: refresh, onReset: refresh }).start(first.live);
