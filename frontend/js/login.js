(function () {
  function identity() {
    let id = localStorage.getItem('relaydesk-device-id');
    if (!id) {
      id = crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
      localStorage.setItem('relaydesk-device-id', id);
    }
    const mobile = /Android|iPhone|iPad|Mobile/i.test(navigator.userAgent);
    return { device_id: id, kind: mobile ? 'phone' : 'desktop', device_name: mobile ? 'Android browser' : 'Windows browser' };
  }

  document.addEventListener('DOMContentLoaded', async () => {
    if ((window.RELAY_CONFIG || {}).mode !== 'firebase-rtdb') {
      try {
        const response = await fetch('/api/auth/me', { credentials: 'same-origin', cache: 'no-store' });
        if (response.ok) { location.replace('/'); return; }
      } catch { /* The form shows an actionable error if the server cannot be reached. */ }
    }

    const forms = { password: document.getElementById('password-form'), pair: document.getElementById('pair-form') };
    const error = document.getElementById('login-error');
    document.querySelectorAll('[data-login-mode]').forEach(button => button.addEventListener('click', () => {
      const mode = button.dataset.loginMode;
      document.querySelectorAll('.login-tab').forEach(item => item.classList.toggle('active', item === button));
      forms.password.classList.toggle('hidden', mode !== 'password');
      forms.pair.classList.toggle('hidden', mode !== 'pair');
      error.textContent = '';
    }));

    forms.password.addEventListener('submit', event => {
      event.preventDefault();
      submit('/api/auth/login', { password: document.getElementById('password').value, ...identity() });
    });
    forms.pair.addEventListener('submit', event => {
      event.preventDefault();
      submit('/api/auth/pair', { code: document.getElementById('pair-code').value, ...identity() });
    });

    async function submit(url, body) {
      const buttons = document.querySelectorAll('.login-submit');
      buttons.forEach(button => { button.disabled = true; });
      error.textContent = '';
      try {
        const response = await fetch(url, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        const result = await response.json();
        if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Sign in failed.');
        location.replace('/');
      } catch (issue) { error.textContent = issue.message || 'Could not connect to the local server.'; }
      finally { buttons.forEach(button => { button.disabled = false; }); }
    }
  });
})();
