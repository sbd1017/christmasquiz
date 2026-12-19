// Teams and content: settings, teams and PINs, rounds and questions, JSON import/export.
import { api, base, confirmDialog, el, mediaUrl, post, pts, toast, upload, wireLogout } from './common.js';

const app = document.getElementById('admin-app');
let data = null;
let importText = '';
let importCheck = null;
let lastPins = null;    // PINs just generated: shown once, never stored in the page

const TYPES = { text: 'Single text answer', multi_text: 'Multi-part text answer', fact_fiction: 'Fact or Fiction',
  tiebreaker: 'Numerical tie-breaker' };

async function run(promise, message) {
  try {
    const res = await promise;
    if (message) toast(typeof message === 'function' ? message(res) : message);
    await load();
    return res;
  } catch (err) {
    toast(err.message, true);
    return null;
  }
}

function input(id, value, attrs = {}) {
  const node = el('input', { id, type: 'text', autocomplete: 'off', ...attrs });
  node.value = value ?? '';
  return node;
}

function checkbox(id, checked, label, attrs = {}) {
  const box = el('input', { id, type: 'checkbox', ...attrs });
  box.checked = !!checked;
  return [box, el('label', { for: id, class: 'check tight' }, label)];
}

// ---- settings ----

function settingsPanel() {
  const s = data.settings;
  const fields = {
    title: input('s-title', s.title, { maxlength: '100' }),
    closed_text: input('s-closed', s.closed_text, { maxlength: '200' }),
    team_waiting_text: input('s-team-wait', s.team_waiting_text, { maxlength: '200' }),
    display_waiting_text: input('s-display-wait', s.display_waiting_text, { maxlength: '200' }),
  };
  const [showBox, showLabel] = checkbox('s-show', s.show_question_text === '1', 'Show question text to teams');
  const form = el('form', {},
    el('div', { class: 'grid-form' },
      el('div', {}, el('label', { for: 's-title' }, 'Quiz title'), fields.title),
      el('div', {}, el('label', { for: 's-closed' }, 'Message when the event is disabled'), fields.closed_text),
      el('div', {}, el('label', { for: 's-team-wait' }, 'Team page while waiting'), fields.team_waiting_text),
      el('div', {}, el('label', { for: 's-display-wait' }, 'Display before the quiz starts'), fields.display_waiting_text)),
    el('p', { class: 'check' }, showBox, showLabel),
    el('p', { class: 'muted small' }, 'Off by default: teams then see round names, question numbers and answer fields only, ' +
      'and read the questions on the big screen.'),
    el('button', { type: 'submit', class: 'button primary' }, 'Save settings'));
  form.addEventListener('submit', event => {
    event.preventDefault();
    run(post('/api/admin/settings', {
      title: fields.title.value, closed_text: fields.closed_text.value, team_waiting_text: fields.team_waiting_text.value,
      display_waiting_text: fields.display_waiting_text.value, show_question_text: showBox.checked,
    }), 'Settings saved');
  });
  return el('section', { class: 'panel' }, el('h2', {}, 'Settings'), form);
}

// ---- teams ----

function pinNotice() {
  if (!lastPins || !lastPins.length) return null;
  return el('div', { class: 'notice', role: 'status' },
    el('p', {}, el('strong', {}, 'New PINs – write these down now. They are not shown again.')),
    el('ul', {}, ...lastPins.map(p => el('li', {}, `${p.name}: `, el('span', { class: 'pin-reveal' }, p.pin)))),
    el('button', { type: 'button', class: 'button small', onclick: () => { lastPins = null; render(); } }, 'I have noted them'));
}

async function changePin(team) {
  const result = await confirmDialog({
    title: `New PIN for ${team.name}`, confirmText: 'Set PIN', danger: false,
    build: body => {
      const pin = input('new-pin', '', { inputmode: 'numeric', maxlength: '8' });
      body.append(el('p', {}, 'Devices signed in as this team will need the new PIN.'),
        el('label', { for: 'new-pin' }, 'PIN (4–8 digits; leave blank to generate one)'), pin);
      return () => {
        if (pin.value && !/^\d{4,8}$/.test(pin.value)) throw new Error('A PIN is 4 to 8 digits.');
        return { pin: pin.value };
      };
    },
  });
  if (!result) return;
  const res = await run(post(`/api/admin/teams/${team.id}/pin`, result));
  if (res) { lastPins = [{ name: team.name, pin: res.pin }]; render(); }
}

async function copyText(text, message) {
  try {
    await navigator.clipboard.writeText(text);
    toast(message);
  } catch { toast('The browser did not allow copying', true); }
}

const joinLink = t => location.origin + t.join_path;

async function newLink(team) {
  const ok = await confirmDialog({ title: `New link for ${team.name}?`, confirmText: 'Make a new link',
    build: body => { body.append(el('p', {}, 'The old link stops working, and the team’s devices have to join again.')); } });
  if (ok) run(post(`/api/admin/teams/${team.id}/link`), 'New link made. Copy it and send it to the team.');
}

function teamsPanel() {
  const rows = data.teams.map(t => {
    const name = input(`team-name-${t.id}`, t.name, { maxlength: '60', 'aria-label': `Name of ${t.name}` });
    const mascot = el('select', {
      id: `team-mascot-${t.id}`, 'aria-label': `Podium character for ${t.name}`,
      onchange: () => run(post(`/api/admin/teams/${t.id}`, { mascot: mascot.value }), 'Character changed'),
    }, ...Object.entries(data.mascots).map(([key, label]) => el('option', { value: key, selected: key === t.mascot }, label)));
    return el('tr', {},
      el('td', {}, name),
      el('td', {}, mascot),
      el('td', {}, el('div', { class: 'actions tight' },
        el('button', { type: 'button', class: 'button small primary', 'aria-label': `Copy join link for ${t.name}`,
          onclick: () => copyText(joinLink(t), `Link copied for ${t.name}`) }, 'Copy link'),
        el('button', { type: 'button', class: 'button small ghost', 'aria-label': `New join link for ${t.name}`, onclick: () => newLink(t) }, 'New link'))),
      el('td', {}, t.active ? el('span', { class: 'yes' }, 'Active') : el('span', { class: 'no' }, 'Disabled'),
        t.has_pin ? '' : el('div', { class: 'no small' }, 'No PIN')),
      el('td', {}, el('div', { class: 'actions tight' },
        el('button', { type: 'button', class: 'button small', onclick: () => run(post(`/api/admin/teams/${t.id}`, { name: name.value }), 'Team renamed') }, 'Rename'),
        el('button', { type: 'button', class: 'button small', onclick: () => changePin(t) }, 'New PIN'),
        el('button', { type: 'button', class: 'button small', onclick: () => run(post(`/api/admin/teams/${t.id}`, { active: !t.active }), t.active ? 'Team disabled' : 'Team enabled') },
          t.active ? 'Disable' : 'Enable'),
        el('button', { type: 'button', class: 'button small ghost', 'aria-label': `Move ${t.name} up`, onclick: () => run(post(`/api/admin/teams/${t.id}/move`, { direction: 'up' })) }, '↑'),
        el('button', { type: 'button', class: 'button small ghost', 'aria-label': `Move ${t.name} down`, onclick: () => run(post(`/api/admin/teams/${t.id}/move`, { direction: 'down' })) }, '↓'),
        el('button', { type: 'button', class: 'button small ghost', onclick: async () => {
          const ok = await confirmDialog({ title: `Delete ${t.name}?`, confirmText: 'Delete team',
            build: body => { body.append(el('p', {}, 'Only possible before the team has answered anything. A backup is made first.')); } });
          if (ok) run(post(`/api/admin/teams/${t.id}/delete`), 'Team deleted');
        } }, 'Delete'))));
  });
  const name = input('add-team-name', '', { maxlength: '60', required: true });
  const slug = input('add-team-slug', '', { maxlength: '40', pattern: '[a-z0-9-]*' });
  const pin = input('add-team-pin', '', { maxlength: '8', inputmode: 'numeric', pattern: '[0-9]{4,8}' });
  const form = el('form', {},
    el('h3', {}, 'Add a team'),
    el('div', { class: 'grid-form' },
      el('div', {}, el('label', { for: 'add-team-name' }, 'Team name'), name),
      el('div', {}, el('label', { for: 'add-team-slug' }, 'Address (optional)'), slug),
      el('div', {}, el('label', { for: 'add-team-pin' }, 'PIN (optional, 4–8 digits)'), pin)),
    el('div', { class: 'actions' }, el('button', { type: 'submit', class: 'button primary' }, 'Add team')));
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const res = await run(post('/api/admin/teams', { name: name.value, slug: slug.value, pin: pin.value }), 'Team added');
    if (res) { lastPins = [{ name: name.value, pin: res.pin }]; render(); }
  });
  return el('section', { class: 'panel' },
    el('h2', {}, 'Teams'),
    pinNotice(),
    el('p', {}, 'Send each team its own join link. Opening it and pressing one button signs them in, with no PIN. ' +
      'Anyone with the link can answer for that team.'),
    data.teams.some(t => t.active) ? el('div', { class: 'actions' }, el('button', { type: 'button', class: 'button small', onclick: () =>
      copyText(data.teams.filter(t => t.active).map(t => `${t.name}: ${joinLink(t)}`).join('\n'), 'All the links copied') }, 'Copy all the links')) : null,
    el('p', { class: 'muted small' }, 'PINs still work from the quiz’s front page. They are stored only as hashes, so a forgotten PIN can’t be looked up: set a new one.'),
    el('div', { class: 'table-wrap' }, el('table', {},
      el('thead', {}, el('tr', {}, el('th', {}, 'Name'), el('th', {}, 'Podium character'), el('th', {}, 'Join link'), el('th', {}, 'Status'), el('th', {}, 'Actions'))),
      el('tbody', {}, ...rows))),
    form);
}

// ---- rounds and questions ----

function blankQuestion(type) {
  if (type === 'multi_text') {
    return { type, prompt: '', components: [{ label: 'Part 1', points: 1, step: 0.5, answer: '', accepted: [] },
      { label: 'Part 2', points: 1, step: 0.5, answer: '', accepted: [] }] };
  }
  if (type === 'fact_fiction') return { type, prompt: '', components: [{ label: 'Fact or fiction', points: 1, step: 1, answer: 'FACT', accepted: [] }] };
  if (type === 'tiebreaker') return { type, prompt: '', components: [{ label: 'Your answer', points: 0, step: 1, answer: '', accepted: [] }] };
  return { type: 'text', prompt: '', components: [{ label: 'Answer', points: 1, step: 0.5, answer: '', accepted: [] }] };
}

function questionEditor(round, q, number, onDone) {
  const key = q.id ? `q${q.id}` : `new${round.id}`;
  const shapeLocked = q.id && !round.structure_editable;
  const type = el('select', { id: `${key}-type`, disabled: shapeLocked },
    ...Object.entries(TYPES).map(([v, label]) => el('option', { value: v, selected: v === q.type }, label)));
  const prompt = el('textarea', { id: `${key}-prompt`, maxlength: '1000', rows: 2 });
  prompt.value = q.prompt || '';
  const compBox = el('div', {});
  let comps = q.components.map(c => ({ ...c }));

  function drawComponents() {
    compBox.replaceChildren(...comps.map((c, i) => {
      const id = `${key}-c${i}`;
      const label = input(`${id}-label`, c.label, { maxlength: '80' });
      const points = input(`${id}-points`, c.points, { inputmode: 'decimal', disabled: shapeLocked || type.value === 'tiebreaker' });
      const step = input(`${id}-step`, c.step, { inputmode: 'decimal', disabled: shapeLocked || ['fact_fiction', 'tiebreaker'].includes(type.value) });
      let answer;
      if (type.value === 'fact_fiction') {
        answer = el('select', { id: `${id}-answer` }, ...['FACT', 'FICTION'].map(v => el('option', { value: v, selected: c.answer === v }, v)));
      } else {
        answer = input(`${id}-answer`, c.answer, { maxlength: '500', inputmode: type.value === 'tiebreaker' ? 'decimal' : undefined });
      }
      const accepted = input(`${id}-accepted`, (c.accepted || []).join('; '), { disabled: ['fact_fiction', 'tiebreaker'].includes(type.value) });
      for (const [node, prop] of [[label, 'label'], [points, 'points'], [step, 'step'], [answer, 'answer'], [accepted, 'accepted']]) {
        node.addEventListener('input', () => {
          if (prop === 'accepted') c.accepted = node.value.split(';').map(s => s.trim()).filter(Boolean);
          else if (prop === 'points' || prop === 'step') c[prop] = Number(node.value);
          else c[prop] = node.value;
        });
        node.addEventListener('change', () => node.dispatchEvent(new Event('input')));
      }
      const remove = type.value === 'multi_text' && comps.length > 2 && !shapeLocked
        ? el('button', { type: 'button', class: 'button small ghost', onclick: () => { comps.splice(i, 1); drawComponents(); } }, 'Remove')
        : el('span', {});
      return el('div', { class: 'component-row' },
        el('div', {}, el('label', { for: `${id}-label` }, 'Field label'), label),
        el('div', {}, el('label', { for: `${id}-points` }, 'Points'), points),
        el('div', {}, el('label', { for: `${id}-step` }, 'Increment'), step),
        el('div', {}, el('label', { for: `${id}-answer` }, 'Correct answer'), answer),
        el('div', {}, el('label', { for: `${id}-accepted` }, 'Also accept (separate with ;)'), accepted),
        remove);
    }));
    if (type.value === 'multi_text' && !shapeLocked && comps.length < 10) {
      compBox.append(el('button', { type: 'button', class: 'button small', onclick: () => {
        comps.push({ label: `Part ${comps.length + 1}`, points: 1, step: 0.5, answer: '', accepted: [] });
        drawComponents();
      } }, 'Add answer field'));
    }
  }
  type.addEventListener('change', () => { comps = blankQuestion(type.value).components; drawComponents(); });
  drawComponents();

  const save = el('button', { type: 'button', class: 'button small primary', onclick: async () => {
    const question = { type: type.value, prompt: prompt.value, components: comps.map(c => ({
      label: c.label, points: Number(c.points), step: Number(c.step) || null, answer: String(c.answer ?? ''),
      accepted: c.accepted || [] })) };
    const path = q.id ? `/api/admin/questions/${q.id}` : `/api/admin/rounds/${round.id}/questions`;
    const res = await run(post(path, { question }), q.id ? 'Question saved' : 'Question added');
    if (res && onDone) onDone();
  } }, q.id ? 'Save question' : 'Add question');
  const extra = [];
  if (q.id) {
    extra.push(
      el('button', { type: 'button', class: 'button small ghost', 'aria-label': `Move question ${number} up`, onclick: () => run(post(`/api/admin/questions/${q.id}/move`, { direction: 'up' })) }, '↑'),
      el('button', { type: 'button', class: 'button small ghost', 'aria-label': `Move question ${number} down`, onclick: () => run(post(`/api/admin/questions/${q.id}/move`, { direction: 'down' })) }, '↓'));
    if (round.structure_editable) {
      extra.push(el('button', { type: 'button', class: 'button small ghost', onclick: async () => {
        const ok = await confirmDialog({ title: `Delete question ${number}?`, confirmText: 'Delete question',
          build: body => { body.append(el('p', {}, 'A backup is made first.')); } });
        if (ok) run(post(`/api/admin/questions/${q.id}/delete`), 'Question deleted');
      } }, 'Delete'));
    }
  } else {
    extra.push(el('button', { type: 'button', class: 'button small ghost', onclick: onDone }, 'Cancel'));
  }
  return el('div', { class: 'qedit' },
    el('h3', {}, q.id ? `Question ${number}` : 'New question'),
    el('div', { class: 'grid-form' },
      el('div', {}, el('label', { for: `${key}-type` }, 'Question type'), type),
      el('div', {}, el('label', { for: `${key}-prompt` }, 'Question text (shown on the big screen)'), prompt)),
    compBox,
    q.id ? mediaEditor(q) : el('p', { class: 'muted small' }, 'Add the question first, then its picture or sound clip.'),
    el('div', { class: 'actions' }, save, ...extra));
}

const MEDIA = {
  image: { title: 'Picture', accept: 'image/jpeg,image/png,image/webp,image/gif', limit: 10, hint: 'JPEG, PNG, WebP or GIF, up to 10 MB' },
  audio: { title: 'Sound clip', accept: '.mp3,.m4a,.ogg,.wav,audio/*', limit: 20, hint: 'MP3, M4A, OGG or WAV, up to 20 MB' },
};

// A question's picture and clip. Saved as soon as a file is chosen, without redrawing the page, so
// wording being typed into the same question isn't lost.
function mediaEditor(q) {
  const box = kind => {
    const { title, accept, limit, hint } = MEDIA[kind];
    const id = `q${q.id}-${kind}`;
    const holder = el('div', { class: 'media-box' });
    const draw = (busy = '') => {
      const file = el('input', { type: 'file', id, accept, disabled: !!busy });
      file.addEventListener('change', async () => {
        const chosen = file.files[0];
        if (!chosen) return;
        if (chosen.size > limit * 1e6) { toast(`That file is too large: the limit is ${limit} MB`, true); draw(); return; }
        draw('Uploading…');
        try {
          const res = await upload(`/api/admin/media/${q.id}/${kind}`, chosen);
          q[kind] = res.name;
          data.media[res.name] = res.original;
          toast(`${title} saved`);
        } catch (err) { toast(err.message, true); }
        draw();
      });
      const name = q[kind];
      holder.replaceChildren(...[
        el('label', { for: id }, title),
        name && kind === 'image' ? el('img', { src: mediaUrl(name), alt: `Picture for this question: ${data.media[name] || ''}` }) : null,
        name && kind === 'audio' ? el('audio', { src: mediaUrl(name), controls: true, preload: 'none' }) : null,
        name ? el('div', { class: 'small' }, data.media[name] || '', ' ', el('button', { type: 'button', class: 'button small ghost', onclick: async () => {
          try {
            await post(`/api/admin/media/${q.id}/${kind}/remove`);
            q[kind] = null;
            toast(`${title} removed`);
          } catch (err) { toast(err.message, true); }
          draw();
        } }, `Remove ${title.toLowerCase()}`)) : null,
        file, el('div', { class: 'muted small' }, busy || hint),
      ].filter(Boolean));
    };
    draw();
    return holder;
  };
  return el('div', { class: 'media-row' }, box('image'), box('audio'));
}

const openRounds = new Set();
const addingTo = new Set();

function roundPanel(r) {
  const title = input(`round-title-${r.id}`, r.title, { maxlength: '100' });
  const [countsBox, countsLabel] = checkbox(`round-counts-${r.id}`, r.counts_in_total, 'Counts towards the total',
    { disabled: !r.structure_editable });
  const [enabledBox, enabledLabel] = checkbox(`round-enabled-${r.id}`, r.enabled, 'Enabled', { disabled: r.state !== 'WAITING' });
  const details = el('details', { id: `round-${r.id}`, open: openRounds.has(r.id) },
    el('summary', {}, el('strong', {}, r.title), ` – ${r.questions.length} questions, ${r.counts_in_total ? `${pts(r.points)} points` : 'not in total'}`,
      r.enabled ? '' : ' (disabled)', ' ', el('span', { class: `state ${r.state}` }, r.state)));
  details.addEventListener('toggle', () => { if (details.open) openRounds.add(r.id); else openRounds.delete(r.id); });
  const inner = el('div', { class: 'inner' },
    r.structure_editable ? null : el('p', { class: 'notice small' }, 'This round has started: wording, labels and answers can be corrected, but questions can’t be added, removed or re-scored.'),
    el('div', { class: 'grid-form' },
      el('div', {}, el('label', { for: `round-title-${r.id}` }, 'Round title'), title),
      el('div', {}, el('p', { class: 'check' }, countsBox, countsLabel), el('p', { class: 'check' }, enabledBox, enabledLabel))),
    el('div', { class: 'actions' },
      el('button', { type: 'button', class: 'button small primary', onclick: () => run(post(`/api/admin/rounds/${r.id}`, {
        title: title.value,
        counts_in_total: countsBox.disabled ? undefined : countsBox.checked,
        enabled: enabledBox.disabled ? undefined : enabledBox.checked,
      }), 'Round saved') }, 'Save round'),
      el('button', { type: 'button', class: 'button small ghost', 'aria-label': `Move ${r.title} up`, onclick: () => run(post(`/api/admin/rounds/${r.id}/move`, { direction: 'up' })) }, '↑'),
      el('button', { type: 'button', class: 'button small ghost', 'aria-label': `Move ${r.title} down`, onclick: () => run(post(`/api/admin/rounds/${r.id}/move`, { direction: 'down' })) }, '↓'),
      r.structure_editable ? el('button', { type: 'button', class: 'button small ghost', onclick: async () => {
        const ok = await confirmDialog({ title: `Delete “${r.title}”?`, confirmText: 'Delete round',
          build: body => { body.append(el('p', {}, 'The round and its questions are removed. A backup is made first.')); } });
        if (ok) run(post(`/api/admin/rounds/${r.id}/delete`), 'Round deleted');
      } }, 'Delete round') : null),
    ...r.questions.map(q => questionEditor(r, q, q.number)));
  if (r.structure_editable) {
    if (addingTo.has(r.id)) {
      inner.append(questionEditor(r, blankQuestion('text'), r.questions.length + 1, () => { addingTo.delete(r.id); render(); }));
    } else {
      inner.append(el('div', { class: 'actions' }, el('button', { type: 'button', class: 'button small', onclick: () => { addingTo.add(r.id); render(); } }, 'Add a question')));
    }
  }
  details.append(inner);
  return details;
}

function roundsPanel() {
  const title = input('add-round-title', '', { maxlength: '100', required: true });
  const [countsBox, countsLabel] = checkbox('add-round-counts', true, 'Counts towards the total (untick for a tie-breaker round)');
  const form = el('form', {},
    el('h3', {}, 'Add a round'),
    el('div', { class: 'grid-form' }, el('div', {}, el('label', { for: 'add-round-title' }, 'Round title'), title),
      el('div', {}, el('p', { class: 'check' }, countsBox, countsLabel))),
    el('button', { type: 'submit', class: 'button primary' }, 'Add round'));
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const res = await run(post('/api/admin/rounds', { title: title.value, counts_in_total: countsBox.checked }), 'Round added');
    if (res) { openRounds.add(res.id); render(); }
  });
  const total = data.rounds.filter(r => r.counts_in_total && r.enabled).reduce((n, r) => n + r.points, 0);
  return el('section', { class: 'panel' },
    el('h2', {}, 'Rounds and questions'),
    el('p', { class: 'muted' }, `${pts(total)} points available in enabled rounds.`),
    ...data.rounds.map(roundPanel), form);
}

// ---- import / export ----

function importPanel() {
  const file = el('input', { type: 'file', id: 'import-file', accept: 'application/json,.json' });
  const text = el('textarea', { id: 'import-text', rows: 8, spellcheck: 'false' });
  text.value = importText;
  text.addEventListener('input', () => { importText = text.value; importCheck = null; });
  file.addEventListener('change', async () => {
    if (!file.files[0]) return;
    if (file.files[0].size > 900000) { toast('That file is too large', true); return; }
    importText = await file.files[0].text();
    importCheck = null;
    render();
  });
  const parse = () => {
    try { return JSON.parse(importText); } catch (err) { throw new Error(`Not valid JSON: ${err.message}`); }
  };
  const validate = el('button', { type: 'button', class: 'button', onclick: async () => {
    try {
      importCheck = await post('/api/admin/import/validate', { config: parse() });
    } catch (err) { importCheck = { valid: false, errors: [err.message] }; }
    render();
  } }, 'Validate');
  const out = [];
  if (importCheck && !importCheck.valid) out.push(el('pre', { class: 'errors' }, importCheck.errors.join('\n')));
  if (importCheck && importCheck.valid) {
    const s = importCheck.summary;
    out.push(el('div', { class: 'notice' },
      el('p', {}, el('strong', {}, `Valid: “${s.title}”, ${s.rounds.length} rounds, ${pts(s.total_points)} points` +
        (s.teams === null ? ', teams unchanged.' : `, ${s.teams} teams.`))),
      importCheck.missing_media ? el('p', { class: 'no' }, `${importCheck.missing_media} pictures or clips in this file aren’t on this server and will be left out.`) : null,
      el('ul', {}, ...s.rounds.map(r => el('li', {}, `${r.title}: ${r.questions} questions, ${pts(r.points)} points`)))));
    out.push(el('button', { type: 'button', class: 'button danger', onclick: async () => {
      const result = await confirmDialog({
        title: 'Import this quiz?', confirmText: 'Import',
        build: body => {
          body.append(el('p', {}, 'Rounds and questions are replaced' + (s.teams === null ? '' : ', and so is the team list') +
            '. A backup is made first. Teams keep their PINs if their address is unchanged.'));
          if (!data.has_results) return null;
          const [box, label] = checkbox('import-clear', false, 'Also clear the existing answers and scores');
          body.append(el('p', { class: 'form-error' }, 'This quiz already has answers or scores.'), el('p', { class: 'check' }, box, label));
          return () => {
            if (!box.checked) throw new Error('Tick the box to clear existing answers and scores.');
            return { clear_results: true };
          };
        },
      });
      if (!result) return;
      const res = await run(post('/api/admin/import', { config: parse(), ...result }), 'Quiz imported');
      if (res) {
        importText = '';
        importCheck = null;
        lastPins = Object.values(res.new_pins);
        render();
      }
    } }, 'Import'));
  }
  return el('section', { class: 'panel' },
    el('h2', {}, 'Import and export'),
    el('p', {}, 'Export the current quiz as JSON, edit it, then validate and import it here. ',
      el('a', { href: `${base}/api/admin/schema.json` }, 'JSON schema'), '.'),
    el('div', { class: 'actions' }, el('a', { class: 'button', href: `${base}/api/admin/export.json` }, 'Export quiz JSON')),
    el('h3', {}, 'Import'),
    el('div', { class: 'field' }, el('label', { for: 'import-file' }, 'Choose a JSON file'), file),
    el('div', { class: 'field' }, el('label', { for: 'import-text' }, 'or paste JSON'), text),
    el('div', { class: 'actions' }, validate),
    ...out);
}

function render() {
  const focused = document.activeElement && document.activeElement.id;
  app.replaceChildren(settingsPanel(), teamsPanel(), roundsPanel(), importPanel());
  if (focused && document.getElementById(focused)) document.getElementById(focused).focus();
}

async function load() {
  try {
    data = await api('/api/admin/content');
    render();
  } catch (err) {
    if (err.status === 401) location.reload();
    else toast(err.message, true);
  }
}

wireLogout();
load();
