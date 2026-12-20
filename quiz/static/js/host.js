// Host dashboard: event switch, round lifecycle, progress, emergency reopening, data.
import { checkList } from './check.js';
import { Live, api, base, confirmDialog, debounce, el, post, pts, time, toast, wireLogout } from './common.js';

const app = document.getElementById('host-app');
const DEMO = 'demo' in document.body.dataset;   // the public demo runs the quiz, without its settings and data
let state = null;
let checking = null;     // the round whose answers still need checking, as the scoring page gets it
let revealTimer;
let focusRound = null;   // round whose team progress is shown

const STATE_TEXT = { WAITING: 'Waiting', OPEN: 'Open', LOCKED: 'Locked', SCORING: 'Scoring',
  PUBLISHED: 'Published', FINISHED: 'Finished' };

async function act(path, body, success) {
  try {
    const res = await post(path, body);
    if (success) toast(typeof success === 'function' ? success(res) : success);
    await load();
    return res;
  } catch (err) {
    toast(err.message, true);
    return null;
  }
}

function teamName(id) {
  const t = state.teams.find(x => x.id === id);
  return t ? t.name : `Team ${id}`;
}

// ---- round actions ----

async function lockRound(r) {
  const ok = await confirmDialog({
    title: `Lock “${r.title}”?`,
    confirmText: 'Lock round',
    build: body => { body.append(el('p', {}, 'Every team’s answers become read-only straight away. A database backup is made.')); },
  });
  if (ok) act(`/api/host/rounds/${r.id}/lock`, { confirm: true }, res => `Round locked. Backup: ${res.backup}`);
}

async function publishRound(r) {
  const unmarked = r.teams.filter(t => !t.marked).map(t => teamName(t.team_id));
  const again = r.state === 'PUBLISHED';
  const result = await confirmDialog({
    title: `${again ? 'Republish' : 'Publish'} scores for “${r.title}”?`,
    confirmText: again ? 'Republish scores' : 'Publish scores',
    build: body => {
      body.append(el('p', {}, 'Teams will see their marks and the scoreboard will update.'));
      if (!unmarked.length) return null;
      const box = el('input', { type: 'checkbox', id: 'allow-unmarked' });
      body.append(
        el('p', { class: 'form-error' }, `Not completely marked: ${unmarked.join(', ')}`),
        el('label', { class: 'check', for: 'allow-unmarked' }, box, 'Publish anyway with the marks given so far'));
      return () => {
        if (!box.checked) throw new Error('Tick the box to publish with unmarked teams, or finish marking first.');
        return { allow_unmarked: true };
      };
    },
  });
  if (result) {
    act(`/api/host/rounds/${r.id}/publish`, { confirm: true, ...result },
      res => res.final ? 'Scores published. The final standings are being revealed on the display.' : 'Scores published');
  }
}

async function finishRound(r) {
  const ok = await confirmDialog({
    title: `Finish “${r.title}”?`, confirmText: 'Finish round', danger: false,
    build: body => { body.append(el('p', {}, 'The round becomes a read-only record. Marks can no longer be changed.')); },
  });
  if (ok) act(`/api/host/rounds/${r.id}/finish`, { confirm: true }, 'Round finished');
}

async function reopenTeam(r, teamId) {
  const published = r.state === 'PUBLISHED';
  const result = await confirmDialog({
    title: `Reopen “${r.title}” for ${teamName(teamId)}?`,
    confirmText: 'Reopen for this team',
    build: body => {
      body.append(el('p', {}, 'Only this team will be able to change its answers. Use this for a genuine technical problem. ' +
        'It is recorded in the audit log.'));
      if (!published) return null;
      const input = el('input', { type: 'text', id: 'override', autocomplete: 'off' });
      body.append(el('p', { class: 'form-error' }, 'Scores for this round are already published.'),
        el('label', { for: 'override' }, 'Type OVERRIDE to reopen anyway'), input);
      return () => {
        if (input.value.trim() !== 'OVERRIDE') throw new Error('Type OVERRIDE to continue.');
        return { override: 'OVERRIDE' };
      };
    },
  });
  if (result) act(`/api/host/rounds/${r.id}/teams/${teamId}/reopen`, { confirm: true, ...result }, 'Reopened for that team only');
}

function roundActions(r) {
  const b = (text, onclick, cls = 'button small') => el('button', { type: 'button', class: cls, onclick }, text);
  const out = [];
  if (r.state === 'WAITING') {
    out.push(b('Open round', () => act(`/api/host/rounds/${r.id}/open`, {}, 'Round open'), 'button small primary'));
  }
  if (r.state === 'OPEN') out.push(b('Lock round', () => lockRound(r), 'button small danger'));
  if (r.state === 'LOCKED') out.push(b('Start scoring', () => act(`/api/host/rounds/${r.id}/score`, {}, 'Scoring started')));
  if (['LOCKED', 'SCORING'].includes(r.state)) out.push(b('Publish scores', () => publishRound(r), 'button small primary'));
  if (r.state === 'PUBLISHED') {
    out.push(b('Republish scores', () => publishRound(r)));
    out.push(b('Finish round', () => finishRound(r)));
  }
  if (r.state !== 'WAITING') {
    out.push(b('Progress', () => {
      focusRound = r.id;
      render();
      document.getElementById('team-progress')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, 'button small ghost'));
  }
  return out;
}

// ---- running the quiz: one button that always does the next thing ----

async function slideAct(path, body, success) {
  for (const b of document.querySelectorAll('#big-screen button')) b.disabled = true;   // one press, one move
  const res = await act(path, body, success);
  if (!res) await load();
}

async function pressNext() {
  const { id, next } = state.slides;
  const body = { slide: id };
  if (next.action === 'lock') {
    const round = state.rounds.find(r => r.id === next.round_id);
    const ok = await confirmDialog({
      title: `Lock “${round.title}”?`, confirmText: 'Lock the round',
      build: box => {
        box.append(el('p', {}, 'Teams can’t change their answers after this. Answers entered so far:'), answerCounts(round));
      },
    });
    if (!ok) return;
    body.confirm = true;
  }
  await slideAct('/api/host/slides/next', body);
}

const NEXT_NOTE = {
  open: 'Teams can start answering, and the first question goes up.',
  lock: 'Teams can’t change their answers after this. The answers come next.',
  publish: 'Scores go out to the teams and the leaderboard comes up.',
  final: 'The places are revealed from last to first.',
};

function screenPanel() {
  const { id, current, next, rounds } = state.slides;
  if (!rounds.length) return null;
  const button = (key, text, onclick, cls, disabled) =>
    el('button', { type: 'button', id: `slide-${key}`, class: cls, onclick, disabled: !!disabled }, text);
  const move = action => () => slideAct(`/api/host/slides/${action}`, { slide: id });
  const round = state.rounds.find(r => r.id === (current || next || {}).round_id);
  const revealing = state.reveal_left_ms > 0;
  const nodes = [el('p', { class: 'slide-now' }, el('strong', {}, current ? current.label
    : state.final ? 'Final standings' : state.leaderboard ? 'Leaderboard' : 'Waiting screen'),
  el('span', { class: 'muted small' }, current ? `${current.title}, ${current.part} · ${current.number} of ${current.count}` : 'On the big screen now'))];
  nodes.push(el('div', { class: 'slide-buttons' },
    button('back', 'Back', move('back'), 'button', !current || current.number === 1),
    button('next', next ? next.label : 'End of the quiz', pressNext, 'button primary', !next || next.blocked || revealing)));
  const note = revealing ? 'The standings are still coming in.'
    : !next ? 'That’s everything. You can still show any round again below.'
      : next.blocked || NEXT_NOTE[next.action] || (current && current.coming ? `Next: ${current.coming}` : '');
  if (note) nodes.push(el('p', { class: next && next.blocked && !revealing ? 'no small' : 'muted small' }, note));
  if (current && current.has_clip) {
    nodes.push(el('div', { class: 'actions' }, button('play', 'Play clip', move('play'), 'button primary'),
      button('stop', 'Stop clip', move('stop'), 'button')));
  }
  if (round && round.state === 'OPEN') nodes.push(el('h3', {}, 'Answers entered'), answerCounts(round));
  const part = (r, name, text, blocked) => button(`${name}-${r.id}`, text,
    () => slideAct('/api/host/slides/show', { round_id: r.id, part: name }), 'button small', blocked);
  nodes.push(el('details', { id: 'slide-jump' }, el('summary', {}, 'Go to another round'),
    el('ul', { class: 'slide-rounds' }, ...rounds.map(r => el('li', {}, el('span', {}, r.title),
      el('div', { class: 'actions tight' }, part(r, 'questions', 'Questions'), part(r, 'answers', 'Answers', r.answers_blocked)),
      r.answers_blocked.startsWith('Lock the round again') ? el('span', { class: 'no small' }, r.answers_blocked) : null))),
    current ? button('hide', state.leaderboard ? 'Show the leaderboard' : 'Show the waiting screen', move('hide'), 'button small') : null));
  return el('section', { class: 'panel', id: 'big-screen' }, el('h2', {}, 'Run the quiz'), ...nodes);
}

function checkPanel() {
  if (!checking) return null;
  return el('section', { class: 'panel', id: 'host-check' }, el('p', { class: 'muted small tight' }, checking.title), checkList(checking, load));
}

// ---- rendering ----

function eventPanel() {
  const enabled = state.event_enabled;
  return el('section', { class: 'panel' },
    el('div', { class: 'panel-head' },
      el('h2', {}, 'Event'),
      el('span', { class: enabled ? 'pill' : 'pill', 'data-state': enabled ? 'idle' : 'error' },
        enabled ? 'Event enabled: teams can sign in' : 'Event disabled: teams see “not currently open”')),
    el('div', { class: 'actions' },
      el('button', {
        type: 'button', class: enabled ? 'button' : 'button primary',
        onclick: () => act('/api/host/event', { enabled: !enabled }, enabled ? 'Event disabled' : 'Event enabled'),
      }, enabled ? 'Disable event' : 'Enable event'),
      el('button', {
        type: 'button', class: 'button',
        onclick: () => act('/api/host/display', { final: !state.display_final },
          state.display_final ? 'Display shows round standings' : 'Display shows final standings'),
      }, state.display_final ? 'Display: back to round standings' : 'Display: show final standings'),
      el('a', { class: 'button ghost', href: `${base}/display`, target: '_blank', rel: 'noopener' }, 'Open display')),
    finalStatus(),
    el('p', { class: 'muted small' }, `Question text is ${state.show_question_text ? 'shown to' : 'hidden from'} teams ` +
      '(change it under Teams and content).'));
}

// The display reveals the final standings by itself when the last round is published.
function finalStatus() {
  if (!state.final) {
    return el('div', {},
      el('p', { class: 'muted small' }, 'The final standings come up on the display by themselves when the last round ' +
        'is published (and the tie-breaker, if teams are level on points). Have the scoreboard on screen before you publish it.'),
      state.leaderboard ? el('div', { class: 'actions' },
        el('span', { class: 'small' }, 'Published standings fade in on the display one team at a time.'),
        el('button', { type: 'button', class: 'button small', onclick: () => act('/api/host/display/reveal', {}, 'Standings coming in again') },
          'Replay the scoreboard reveal')) : null);
  }
  return el('div', { class: 'actions' },
    el('span', { class: 'small' }, 'The display shows the final standings.'),
    el('button', { type: 'button', class: 'button small', onclick: () => act('/api/host/display', { final: true }, 'Reveal playing again') },
      'Replay the reveal'));
}

// While a round is open: how many answers each team has entered, furthest behind first and in red.
function answerCounts(r) {
  const teams = [...r.teams].sort((a, b) => a.answered - b.answered);
  const fewest = teams.length ? teams[0].answered : 0;
  return el('ul', { class: 'answer-counts' }, ...teams.map(t => {
    const cls = t.answered >= r.fields ? 'yes' : t.answered === fewest && teams.length > 1 ? 'no' : '';
    return el('li', { class: cls },
      el('span', {}, teamName(t.team_id)), el('span', { class: 'count' }, `${t.answered}/${r.fields}`));
  }));
}

function roundsPanel() {
  const rows = state.rounds.map(r => {
    const active = r.teams.length;
    const answered = r.teams.filter(t => t.answered > 0).length;
    const marked = r.teams.filter(t => t.marked).length;
    const reopened = r.teams.filter(t => t.reopened).map(t => teamName(t.team_id));
    return el('tr', {},
      el('td', {}, el('strong', {}, r.title), r.enabled ? '' : el('span', { class: 'muted' }, ' (disabled)'),
        el('div', { class: 'muted small' }, `${r.questions} question${r.questions === 1 ? '' : 's'} · ${r.counts_in_total ? `${pts(r.points)} points` : 'not in total'}`)),
      el('td', {}, el('span', { class: `state ${r.state}` }, STATE_TEXT[r.state]),
        reopened.length ? el('div', { class: 'no small' }, `Reopened: ${reopened.join(', ')}`) : null),
      el('td', { class: 'small' }, r.state === 'OPEN' ? answerCounts(r)
        : r.state === 'WAITING' ? '–' : `${answered}/${active} teams answered`,
        r.state === 'WAITING' || r.state === 'OPEN' ? '' : el('div', {}, `${marked}/${active} marked`)),
      el('td', {}, el('div', { class: 'actions' }, ...(r.enabled ? roundActions(r) : []))));
  });
  return el('section', { class: 'panel' },
    el('h2', {}, 'Rounds'),
    el('div', { class: 'table-wrap' }, el('table', {},
      el('thead', {}, el('tr', {}, el('th', {}, 'Round'), el('th', {}, 'State'), el('th', {}, 'Progress'), el('th', {}, 'Actions'))),
      el('tbody', {}, ...rows))));
}

function progressPanel() {
  const candidates = state.rounds.filter(r => r.state !== 'WAITING');
  if (!candidates.length) return null;
  const open = candidates.find(r => r.state === 'OPEN');
  let r = candidates.find(x => x.id === focusRound) || open || candidates[candidates.length - 1];
  const select = el('select', { id: 'progress-round', onchange: () => { focusRound = Number(select.value); render(); } },
    ...candidates.map(x => el('option', { value: x.id, selected: x.id === r.id }, x.title)));
  const rows = r.teams.map(t => {
    const team = state.teams.find(x => x.id === t.team_id);
    let action = null;
    if (t.reopened) {
      action = el('button', { type: 'button', class: 'button small danger',
        onclick: () => act(`/api/host/rounds/${r.id}/teams/${t.team_id}/relock`, {}, 'Locked again for that team') },
      'Lock again');
    } else if (['LOCKED', 'SCORING', 'PUBLISHED'].includes(r.state)) {
      action = el('button', { type: 'button', class: 'button small', onclick: () => reopenTeam(r, t.team_id) },
        'Reopen for this team');
    }
    return el('tr', {},
      el('td', {}, team ? team.name : t.team_id),
      el('td', { class: 'num' }, team ? team.devices : 0),
      el('td', { class: 'num' }, `${t.answered}/${r.fields}`),
      el('td', {}, time(t.last_saved)),
      el('td', {}, ['WAITING', 'OPEN'].includes(r.state) ? '–' : el('span', { class: t.marked ? 'yes' : 'no' }, t.marked ? 'Marked' : 'Not yet')),
      el('td', {}, t.reopened ? el('span', { class: 'no' }, `Reopened ${time(t.reopened_at)}`) : ''),
      el('td', {}, action));
  });
  return el('section', { class: 'panel', id: 'team-progress' },
    el('div', { class: 'panel-head' }, el('h2', {}, 'Team progress'),
      el('label', { for: 'progress-round', class: 'small tight' }, 'Round'), select),
    el('div', { class: 'table-wrap' }, el('table', {},
      el('thead', {}, el('tr', {}, el('th', {}, 'Team'), el('th', { class: 'num' }, 'Devices'),
        el('th', { class: 'num' }, 'Fields answered'), el('th', {}, 'Last saved'), el('th', {}, 'Marking'),
        el('th', {}, 'Emergency'), el('th', {}, ''))),
      el('tbody', {}, ...rows))),
    el('p', { class: 'muted small' }, 'Answers themselves are on the Scoring page, never on the display.'));
}

function tiebreakPanel() {
  const tb = state.tiebreak;
  if (!tb) return null;
  const round = state.rounds.find(r => r.id === tb.round_id);
  if (!round || ['WAITING', 'OPEN'].includes(round.state)) return null;
  return el('section', { class: 'panel' },
    el('h2', {}, 'Tie-breaker'),
    el('p', {}, `Correct figure: ${tb.correct}. Closest first.`),
    el('div', { class: 'table-wrap' }, el('table', {},
      el('thead', {}, el('tr', {}, el('th', {}, 'Team'), el('th', { class: 'num' }, 'Answer'), el('th', { class: 'num' }, 'Distance'))),
      el('tbody', {}, ...tb.results.map(row => el('tr', {}, el('td', {}, row.name),
        el('td', { class: 'num' }, row.answer ?? '–'), el('td', { class: 'num' }, row.distance === null ? 'No answer' : pts(row.distance))))))));
}

function leaderboardPanel() {
  if (!state.leaderboard) return null;
  return el('section', { class: 'panel' },
    el('h2', {}, 'Published leaderboard'),
    el('div', { class: 'table-wrap' }, el('table', {},
      el('thead', {}, el('tr', {}, el('th', {}, 'Rank'), el('th', {}, 'Team'), el('th', { class: 'num' }, 'Last round'), el('th', { class: 'num' }, 'Total'))),
      el('tbody', {}, ...state.leaderboard.map(row => el('tr', {}, el('td', {}, row.rank), el('td', {}, row.name),
        el('td', { class: 'num' }, pts(row.round_points)), el('td', { class: 'num' }, pts(row.total))))))));
}

function dataPanel() {
  return el('section', { class: 'panel' },
    el('h2', {}, 'Data and backups'),
    el('div', { class: 'actions' },
      el('a', { class: 'button small', href: `${base}/api/admin/export.json` }, 'Export quiz JSON'),
      el('a', { class: 'button small', href: `${base}/api/host/answers.csv` }, 'Answers CSV'),
      el('a', { class: 'button small', href: `${base}/api/host/scores.csv` }, 'Scores CSV'),
      el('a', { class: 'button small', href: `${base}/api/host/backup.sqlite3` }, 'Download database backup'),
      el('button', { type: 'button', class: 'button small', onclick: () => act('/api/host/backups', {}, res => `Backup written: ${res.backup}`) },
        'Back up now')),
    state.backups.length ? el('details', { id: 'backups-list' }, el('summary', {}, 'Recent backups on the server'),
      el('ul', { class: 'small' }, ...state.backups.map(name => el('li', {}, name)))) : null);
}

function resetPanel() {
  return el('section', { class: 'panel' },
    el('h2', {}, 'Reset'),
    el('p', {}, 'Clears every answer, mark and published score and puts all rounds back to waiting. Teams, PINs and questions stay. A backup is made first.'),
    el('button', { type: 'button', class: 'button danger', onclick: async () => {
      const result = await confirmDialog({
        title: 'Reset the whole quiz?', confirmText: 'Reset quiz',
        build: body => {
          const input = el('input', { type: 'text', id: 'reset-confirm', autocomplete: 'off' });
          body.append(el('p', {}, 'This removes all answers and scores.'), el('label', { for: 'reset-confirm' }, 'Type RESET to confirm'), input);
          return () => {
            if (input.value.trim() !== 'RESET') throw new Error('Type RESET to continue.');
            return { confirm: 'RESET' };
          };
        },
      });
      if (result) act('/api/host/reset', result, res => `Quiz reset. Backup: ${res.backup}`);
    } }, 'Reset quiz…'));
}

function auditPanel() {
  return el('section', { class: 'panel' },
    el('details', { id: 'audit-log' }, el('summary', {}, el('strong', {}, 'Audit log'), ' (latest 40)'),
      el('div', { class: 'table-wrap' }, el('table', {},
        el('thead', {}, el('tr', {}, el('th', {}, 'Time'), el('th', {}, 'Who'), el('th', {}, 'Action'), el('th', {}, 'Team'), el('th', {}, 'Detail'))),
        el('tbody', {}, ...state.audit.map(a => el('tr', {}, el('td', {}, time(a.at)), el('td', {}, a.actor), el('td', {}, a.action),
          el('td', {}, a.team_id ? teamName(a.team_id) : ''), el('td', { class: 'small' }, a.detail))))))));
}

function render() {
  const focused = document.activeElement && document.activeElement.id;
  const open = [...document.querySelectorAll('details[open]')].map(d => d.id);
  const reopened = state.rounds.flatMap(r => r.teams.filter(t => t.reopened).map(t => `${teamName(t.team_id)} (${r.title})`));
  app.replaceChildren(...[
    reopened.length ? el('p', { class: 'notice', role: 'alert' }, `Emergency reopening in effect: ${reopened.join(', ')}`) : null,
    screenPanel(), checkPanel(), ...(DEMO ? [] : [eventPanel(), roundsPanel(), progressPanel()]), tiebreakPanel(), leaderboardPanel(),
    ...(DEMO ? [] : [dataPanel(), resetPanel(), auditPanel()]),
  ].filter(Boolean));
  for (const id of open) { const d = document.getElementById(id); if (d) d.open = true; }
  const again = focused && document.getElementById(focused);
  if (again) again.focus({ preventScroll: true });
}

async function load() {
  try {
    const fresh = await api('/api/host/state');
    const waiting = fresh.slides.to_check_round;
    checking = waiting ? await api(`/api/scorer/rounds/${waiting}`) : null;
    state = fresh;
    clearTimeout(revealTimer);
    if (state.reveal_left_ms > 0) revealTimer = setTimeout(load, state.reveal_left_ms + 200);   // Next comes back then
    if (!document.querySelector('dialog[open]')) render();
    return state;
  } catch (err) {
    if (err.status === 401) location.reload();
    else toast(err.message, true);
    return null;
  }
}

const refresh = debounce(load, 600);
wireLogout();
const first = await load();
if (first) new Live({ role: 'host', onEvents: refresh, onReset: refresh }).start(first.live);
