(function () {
  const state = { csrf: '', deviceId: '', rootId: '', filePath: '', phoneSerial: '', pcTimer: null, phoneTimer: null, screenshotTimer: null };

  async function api(path, options = {}) {
    const method = (options.method || 'GET').toUpperCase();
    const headers = new Headers(options.headers || {});
    let body;
    if (options.body !== undefined) {
      if (options.body instanceof FormData) body = options.body;
      else { headers.set('Content-Type', 'application/json'); body = JSON.stringify(options.body); }
    }
    if (!['GET', 'HEAD', 'OPTIONS'].includes(method) && state.csrf) headers.set('X-CSRF-Token', state.csrf);
    let response;
    try { response = await fetch(path, { method, headers, body, credentials: 'same-origin', cache: 'no-store' }); }
    catch { throw new Error('Could not reach the local server. Check the connection and try again.'); }
    const contentType = response.headers.get('content-type') || '';
    const result = contentType.includes('application/json') ? await response.json() : await response.text();
    if (response.status === 401 && path !== '/api/auth/me') {
      location.assign('/login');
      throw new Error('Your session expired. Sign in again.');
    }
    if (!response.ok) {
      const detail = result && typeof result === 'object' ? result.detail : result;
      throw new Error(typeof detail === 'string' ? detail : 'Request could not be completed.');
    }
    return result;
  }

  function toast(message, kind = '') {
    const region = document.getElementById('toast-region');
    if (!region) return;
    const item = document.createElement('div');
    item.className = `toast ${kind}`;
    item.textContent = message;
    region.appendChild(item);
    window.setTimeout(() => item.remove(), 3600);
  }

  function showView(name) {
    const view = document.getElementById(`view-${name}`);
    if (!view) return;
    document.querySelectorAll('.view').forEach(item => item.classList.toggle('active', item === view));
    document.querySelectorAll('.nav-item').forEach(item => item.classList.toggle('active', item.dataset.view === name));
    document.getElementById('page-title').textContent = view.dataset.title || 'Overview';
    if (name === 'screen') refreshScreenshot();
    if (name === 'phone') refreshPhone();
    if (name === 'files' && !state.rootId) loadRoots();
    if (name === 'devices') { loadDevices(); }
    if (name === 'security') loadAudit();
  }

  async function init() {
    let session;
    try { session = await api('/api/auth/me'); }
    catch { location.replace('/login'); return; }
    state.csrf = session.csrf_token;
    const device = session.device;
    state.deviceId = device.id;
    const relayConfig = window.RELAY_CONFIG || {};
    if (relayConfig.remote || relayConfig.mode === 'firebase-rtdb') {
      const limit = Number(relayConfig.uploadLimitMb || 18);
      const pcHelp = document.querySelector('#file-upload')?.parentElement?.querySelector('small');
      const phoneHelp = document.querySelector('#phone-file-upload')?.parentElement?.querySelector('small');
      if (pcHelp) pcHelp.textContent = `Up to ${limit} MB · no overwrite`;
      if (phoneHelp) phoneHelp.textContent = `Up to ${limit} MB · selected ADB device`;
    }
    document.getElementById('profile-name').textContent = device.name;
    document.getElementById('profile-avatar').textContent = device.name.trim().charAt(0).toUpperCase() || 'R';
    document.getElementById('session-state').textContent = 'Secure session active';
    window.Remote = { api, toast, refreshPhone, refreshPhoneInfo };
    window.RemoteSocket.addEventListener('connection', event => {
      const connected = event.detail.connected;
      const text = connected ? 'Live channel connected' : 'Reconnecting live channel';
      document.getElementById('network-status').textContent = text;
      document.getElementById('side-status').textContent = connected ? 'Live channel' : 'Reconnecting';
      document.getElementById('side-status-dot').classList.toggle('online', connected);
      document.getElementById('side-status-dot').classList.toggle('offline', !connected);
    });
    window.RemoteSocket.connect(session.websocket_ticket || '');
    document.querySelectorAll('[data-view]').forEach(button => button.addEventListener('click', () => showView(button.dataset.view)));
    document.getElementById('signout-button').addEventListener('click', async () => {
      try { await api('/api/auth/logout', { method: 'POST', body: {} }); } catch { /* Session may already have expired. */ }
      window.RemoteSocket.close();
      location.assign('/login');
    });
    document.getElementById('refresh-screenshot').addEventListener('click', refreshScreenshot);
    document.getElementById('fullscreen-screen').addEventListener('click', fullscreenScreenshot);
    document.getElementById('screen-zoom').addEventListener('click', fullscreenScreenshot);
    document.getElementById('screen-image').addEventListener('load', () => {
      document.getElementById('screen-empty').classList.add('hidden');
      document.getElementById('screenshot-updated').textContent = `Updated ${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}`;
    });
    document.getElementById('screen-image').addEventListener('error', () => {
      document.getElementById('screen-empty').classList.remove('hidden');
      document.getElementById('screen-empty').querySelector('small').textContent = 'Capture unavailable in this Windows session';
    });
    document.getElementById('file-root').addEventListener('change', event => { state.rootId = event.target.value; state.filePath = ''; browseFiles(); });
    document.getElementById('refresh-files').addEventListener('click', browseFiles);
    document.getElementById('file-upload').addEventListener('change', uploadPcFile);
    document.getElementById('phone-file-upload').addEventListener('change', event => {
      const file = event.target.files && event.target.files[0];
      if (file) document.querySelector('#phone-file-upload + span strong').textContent = file.name;
    });
    document.getElementById('push-phone-file').addEventListener('click', pushPhoneFile);
    document.getElementById('pull-phone-file').addEventListener('click', pullPhoneFile);
    document.getElementById('create-pair-code').addEventListener('click', createPairCode);
    document.getElementById('hide-pair-code').addEventListener('click', () => document.getElementById('pair-code-card').classList.add('hidden'));
    document.getElementById('refresh-devices').addEventListener('click', loadDevices);
    document.getElementById('refresh-audit').addEventListener('click', loadAudit);
    document.getElementById('footer-clock').textContent = new Date().toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' });

    await Promise.allSettled([refreshPcInfo(), refreshPhone(), loadRoots(), loadDevices()]);
    state.pcTimer = window.setInterval(refreshPcInfo, 15000);
    state.phoneTimer = window.setInterval(refreshPhone, 20000);
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) { clearInterval(state.screenshotTimer); state.screenshotTimer = null; }
      else if (document.getElementById('view-screen').classList.contains('active')) beginScreenshotLoop();
    });
  }

  function getDeviceId() {
    let id = localStorage.getItem('relaydesk-device-id');
    if (!id) {
      id = crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
      localStorage.setItem('relaydesk-device-id', id);
    }
    return id;
  }

  async function refreshPcInfo() {
    try {
      const data = await api('/api/pc/info');
      text('pc-hostname', data.hostname || 'Windows PC');
      text('pc-meta', data.platform || 'Windows desktop');
      text('cpu-value', `${Math.round(data.cpu_percent)}%`);
      text('memory-value', `${Math.round(data.memory_percent)}%`);
      text('display-value', data.display.width ? `${data.display.width} × ${data.display.height}` : '—');
      const pill = document.getElementById('pc-status-pill');
      pill.innerHTML = '<i></i> Online';
      pill.classList.remove('muted');
      document.getElementById('side-device-count').textContent = 'Windows host active';
    } catch (error) {
      text('pc-meta', error.message);
      const pill = document.getElementById('pc-status-pill');
      pill.textContent = 'Unavailable';
      pill.classList.add('muted');
    }
  }

  async function refreshPhone() {
    try {
      const data = await api('/api/phone/status');
      const select = document.getElementById('android-device');
      const previous = state.phoneSerial || select.value;
      select.replaceChildren();
      const active = data.devices.filter(item => item.state === 'device');
      if (!active.length) {
        select.add(new Option('No authorized device', ''));
        state.phoneSerial = '';
        updatePhoneCard(null);
        text('adb-summary', data.devices.length ? 'Android is connected but not authorized' : 'No ADB device detected');
      } else {
        active.forEach(item => select.add(new Option(`${item.serial}${item.details ? ` · ${item.details.slice(0, 45)}` : ''}`, item.serial)));
        select.value = active.some(item => item.serial === previous) ? previous : active[0].serial;
        state.phoneSerial = select.value;
        text('adb-summary', `${active.length} authorized Android device${active.length === 1 ? '' : 's'} connected`);
        await refreshPhoneInfo();
      }
      document.getElementById('side-device-count').textContent = `${active.length} Android · Windows host active`;
    } catch (error) {
      text('adb-summary', error.message);
      updatePhoneCard(null);
    }
  }

  async function refreshPhoneInfo() {
    const serial = document.getElementById('android-device').value;
    state.phoneSerial = serial;
    if (!serial) return;
    try {
      const data = await api(`/api/phone/info/${encodeURIComponent(serial)}`);
      text('phone-model', data.model);
      text('phone-meta', `${data.serial} · Android ${data.android_version}`);
      text('phone-battery', data.battery_percent == null ? '—' : `${data.battery_percent}%`);
      text('phone-version', data.android_version || '—');
      text('phone-link', 'ADB live');
      document.getElementById('phone-status-pill').innerHTML = '<i></i> Connected';
      document.getElementById('phone-status-pill').classList.remove('muted');
      text('android-info', `Display ${data.display.width} × ${data.display.height} · ${data.charging ? 'Charging' : 'Battery'}`);
      ['phone-x', 'swipe-x1', 'swipe-x2'].forEach(id => { document.getElementById(id).max = data.display.width - 1; });
      ['phone-y', 'swipe-y1', 'swipe-y2'].forEach(id => { document.getElementById(id).max = data.display.height - 1; });
    } catch (error) { updatePhoneCard(null); text('android-info', error.message); }
  }

  function updatePhoneCard(data) {
    text('phone-model', data ? data.model : 'Phone not connected');
    text('phone-meta', data ? data.serial : 'Connect with USB or ADB over Wi-Fi');
    text('phone-battery', data && data.battery_percent != null ? `${data.battery_percent}%` : '—');
    text('phone-version', data ? data.android_version : '—');
    text('phone-link', 'ADB');
    document.getElementById('phone-status-pill').textContent = 'Not paired';
    document.getElementById('phone-status-pill').classList.add('muted');
  }

  async function refreshScreenshot() {
    const image = document.getElementById('screen-image');
    image.src = `/api/pc/screenshot?t=${Date.now()}`;
    beginScreenshotLoop();
  }
  function beginScreenshotLoop() {
    if (state.screenshotTimer) clearInterval(state.screenshotTimer);
    if (!document.hidden && document.getElementById('view-screen').classList.contains('active')) {
      const interval = (window.RELAY_CONFIG || {}).mode === 'firebase-rtdb' ? 300000 : 5000;
      state.screenshotTimer = window.setInterval(() => { document.getElementById('screen-image').src = `/api/pc/screenshot?t=${Date.now()}`; }, interval);
    }
  }
  function fullscreenScreenshot() {
    const target = document.getElementById('screen-zoom');
    if (target.requestFullscreen) target.requestFullscreen().catch(() => toast('Full-screen view is unavailable.', 'error'));
    else document.getElementById('screen-image').requestFullscreen?.();
  }

  async function loadRoots() {
    try {
      const data = await api('/api/files/roots');
      const select = document.getElementById('file-root');
      const previous = state.rootId;
      select.replaceChildren();
      if (!data.roots.length) {
        select.add(new Option('No authorized folders configured', ''));
        text('file-crumb', 'Add existing folders to FILE_ROOTS in .env and restart the server.');
        return;
      }
      data.roots.forEach(root => select.add(new Option(root.name, root.id)));
      state.rootId = data.roots.some(root => root.id === previous) ? previous : data.roots[0].id;
      select.value = state.rootId;
      browseFiles();
    } catch (error) { text('file-crumb', error.message); }
  }

  async function browseFiles() {
    if (!state.rootId) return;
    const list = document.getElementById('file-list');
    list.replaceChildren(element('div', 'empty-state', 'Loading folder contents…'));
    const query = new URLSearchParams({ path: state.filePath });
    try {
      const data = await api(`/api/files/browse/${encodeURIComponent(state.rootId)}?${query}`);
      document.getElementById('file-path').value = data.path || '(root folder)';
      text('file-crumb', `${document.getElementById('file-root').selectedOptions[0]?.text || 'Folder'}${data.path ? ` / ${data.path}` : ''}`);
      list.replaceChildren();
      if (data.path) {
        const parent = element('div', 'file-row');
        parent.append(element('span', 'file-kind', '↰'));
        const up = element('button', 'file-name-button', '.. Parent folder');
        up.addEventListener('click', () => { state.filePath = data.path.includes('/') ? data.path.slice(0, data.path.lastIndexOf('/')) : ''; browseFiles(); });
        parent.append(up, element('span', 'file-size', ''), element('span', 'file-date', ''), element('span', ''));
        list.append(parent);
      }
      if (!data.entries.length && !data.path) list.append(element('div', 'empty-state', 'This allowed folder is empty.'));
      for (const item of data.entries) {
        const row = element('div', 'file-row');
        row.append(element('span', 'file-kind', item.directory ? '▱' : '·'));
        const name = element('button', 'file-name-button', item.name);
        if (item.directory) name.addEventListener('click', () => { state.filePath = item.path; browseFiles(); });
        else name.disabled = true;
        row.append(name, element('span', 'file-size', item.directory ? 'Folder' : formatBytes(item.size)), element('span', 'file-date', formatDate(item.modified)));
        const action = item.directory ? element('span', '', '') : element('button', 'file-action', 'Download');
        if (!item.directory) action.addEventListener('click', () => downloadFile(item.path));
        row.append(action);
        list.append(row);
      }
    } catch (error) { list.replaceChildren(element('div', 'empty-state', error.message)); }
  }

  async function downloadFile(path) {
    try {
      const query = new URLSearchParams({ path });
      const response = await fetch(`/api/files/download/${encodeURIComponent(state.rootId)}?${query}`, { credentials: 'same-origin', cache: 'no-store' });
      if (!response.ok) { const body = await response.json().catch(() => ({})); throw new Error(body.detail || 'Download failed.'); }
      const blob = await response.blob();
      const link = document.createElement('a');
      link.href = URL.createObjectURL(blob);
      link.download = path.split('/').pop();
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    } catch (error) { toast(error.message, 'error'); }
  }

  async function uploadPcFile(event) {
    const file = event.target.files && event.target.files[0];
    event.target.value = '';
    if (!file || !state.rootId) return;
    if (!withinTransferLimit(file)) return;
    const form = new FormData(); form.append('root_id', state.rootId); form.append('directory', state.filePath); form.append('file', file);
    try { await api('/api/files/upload', { method: 'POST', body: form }); toast(`${file.name} uploaded.`, 'success'); browseFiles(); }
    catch (error) { toast(error.message, 'error'); }
  }

  async function pushPhoneFile() {
    const fileInput = document.getElementById('phone-file-upload');
    const file = fileInput.files && fileInput.files[0];
    if (!file) return toast('Choose a file first.', 'error');
    if (!withinTransferLimit(file)) return;
    if (!state.phoneSerial) return toast('Connect and select an authorized Android device first.', 'error');
    const form = new FormData(); form.append('serial', state.phoneSerial); form.append('file', file);
    try { await api('/api/phone/files/push', { method: 'POST', body: form }); toast('File sent to the phone Downloads folder.', 'success'); fileInput.value = ''; document.querySelector('#phone-file-upload + span strong').textContent = 'Choose file'; }
    catch (error) { toast(error.message, 'error'); }
  }

  async function pullPhoneFile() {
    const filename = document.getElementById('pull-filename').value.trim();
    if (!filename) return toast('Enter the exact filename from phone Downloads.', 'error');
    if (!state.phoneSerial) return toast('Connect and select an authorized Android device first.', 'error');
    if (!state.rootId) return toast('Choose an authorized PC folder first.', 'error');
    const form = new FormData(); form.append('serial', state.phoneSerial); form.append('filename', filename); form.append('root_id', state.rootId);
    try { await api('/api/phone/files/pull', { method: 'POST', body: form }); toast('Phone file received in the selected PC folder.', 'success'); browseFiles(); }
    catch (error) { toast(error.message, 'error'); }
  }

  async function loadDevices() {
    const list = document.getElementById('device-list');
    try {
      const data = await api('/api/devices');
      list.replaceChildren();
      if (!data.devices.length) { list.append(element('div', 'empty-state', 'No paired browsers yet.')); return; }
      data.devices.forEach(device => {
        const row = element('div', 'registered-device');
        row.append(element('span', 'registered-device-icon', device.kind === 'phone' ? '▯' : '▰'));
        const info = element('div');
        info.append(element('strong', '', device.name));
        const detail = `${device.kind} · ${device.revoked ? 'revoked' : device.online ? 'online' : `last seen ${formatDate(device.last_seen)}`}`;
        info.append(element('small', device.online ? 'device-activity' : '', detail));
        row.append(info);
        if (!device.revoked && device.id !== state.deviceId) {
          const revoke = element('button', 'revoke-button', 'Revoke');
          revoke.addEventListener('click', async () => {
            if (!confirm(`Revoke access for “${device.name}”?`)) return;
            try { await api(`/api/devices/${encodeURIComponent(device.id)}/revoke`, { method: 'POST', body: {} }); toast('Device access revoked.', 'success'); loadDevices(); }
            catch (error) { toast(error.message, 'error'); }
          });
          row.append(revoke);
        } else row.append(element('span'));
        list.append(row);
      });
    } catch (error) { list.replaceChildren(element('div', 'empty-state', error.message)); }
  }

  async function createPairCode() {
    try {
      const result = await api('/api/auth/pair-code', { method: 'POST', body: {} });
      text('pair-code-value', result.code);
      document.getElementById('pair-code-card').classList.remove('hidden');
      loadDevices();
    } catch (error) { toast(error.message, 'error'); }
  }

  async function loadAudit() {
    const list = document.getElementById('audit-list');
    try {
      const data = await api('/api/devices/audit');
      list.replaceChildren();
      if (!data.events.length) { list.append(element('div', 'empty-state', 'No activity recorded yet.')); return; }
      data.events.forEach(event => {
        const row = element('div', 'audit-item');
        row.append(element('span', 'audit-time', formatDate(event.at)), element('span', 'audit-action', event.action), element('span', 'audit-detail', event.detail), element('span', `audit-result${event.succeeded ? '' : ' failed'}`, event.succeeded ? 'OK' : 'Failed'));
        list.append(row);
      });
    } catch (error) { list.replaceChildren(element('div', 'empty-state', error.message)); }
  }

  function element(tag, className = '', value = '') {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (value !== '') node.textContent = String(value);
    return node;
  }
  function text(id, value) { const node = document.getElementById(id); if (node) node.textContent = value == null ? '' : String(value); }
  function formatBytes(size) { if (size == null) return '—'; if (size < 1024) return `${size} B`; const units = ['KB', 'MB', 'GB', 'TB']; let value = size / 1024; let index = 0; while (value >= 1024 && index < units.length - 1) { value /= 1024; index++; } return `${value.toFixed(value >= 10 ? 0 : 1)} ${units[index]}`; }
  function formatDate(timestamp) { if (!timestamp) return '—'; const date = new Date(timestamp * 1000); return Number.isNaN(date.valueOf()) ? '—' : date.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }); }
  function withinTransferLimit(file) {
    const relayConfig = window.RELAY_CONFIG || {};
    const limitMb = Number(relayConfig.remote || relayConfig.mode === 'firebase-rtdb' ? relayConfig.uploadLimitMb || 18 : 50);
    if (file.size > limitMb * 1024 * 1024) {
      toast(`Remote uploads are limited to ${limitMb} MB.`, 'error');
      return false;
    }
    return true;
  }

  document.addEventListener('DOMContentLoaded', init);
})();
