import { post } from './common.js';

const form = document.getElementById('login-form');
const error = document.getElementById('login-error');

if (form) {
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const button = form.querySelector('button[type=submit]');
    button.disabled = true;
    error.hidden = true;
    try {
      if (form.dataset.kind === 'join') {
        const res = await post('/api/team/join', { token: form.dataset.token });
        location.replace(res.url);
      } else if (form.dataset.kind === 'team') {
        const res = await post('/api/team/login', { slug: form.dataset.slug, pin: form.pin.value });
        location.replace(res.url);
      } else {
        await post(`/api/login/${form.dataset.role}`, { password: form.password.value });
        location.replace(location.pathname);
      }
    } catch (err) {
      error.textContent = err.status === 0 ? 'No connection. Check your internet and try again.' : err.message;
      error.hidden = false;
      button.disabled = false;
      const input = form.querySelector('input');
      if (input) { input.select(); input.focus(); }
    }
  });
}
