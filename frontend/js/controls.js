(function () {
  function initControls() {
    const R = window.Remote;
    if (!R) return;
    window.initTouchpad(window.RemoteSocket, R.toast);

    document.querySelectorAll('[data-mouse-click]').forEach(button => button.addEventListener('click', () => {
      const choice = button.dataset.mouseClick;
      const payload = choice === 'double' ? { button: 'left', clicks: 2 } : { button: choice, clicks: 1 };
      window.RemoteSocket.send('pc.mouse.click', payload).then(() => R.toast('Click sent.', 'success')).catch(error => R.toast(error.message, 'error'));
    }));
    document.querySelectorAll('[data-scroll]').forEach(button => button.addEventListener('click', () => {
      window.RemoteSocket.send('pc.mouse.scroll', { amount: Number(button.dataset.scroll) }).catch(error => R.toast(error.message, 'error'));
    }));
    document.querySelectorAll('[data-key]').forEach(button => button.addEventListener('click', () => sendKey(button.dataset.key)));
    document.querySelectorAll('[data-hotkey]').forEach(button => button.addEventListener('click', () => sendHotkey(button.dataset.hotkey)));

    const textInput = document.getElementById('pc-text');
    document.getElementById('send-pc-text').addEventListener('click', () => {
      if (!textInput.value) return;
      R.api('/api/pc/keyboard/type', { method: 'POST', body: { text: textInput.value } })
        .then(() => { textInput.value = ''; R.toast('Text sent to PC.', 'success'); })
        .catch(error => R.toast(error.message, 'error'));
    });
    textInput.addEventListener('keydown', event => { if (event.key === 'Enter') document.getElementById('send-pc-text').click(); });

    document.getElementById('refresh-phone').addEventListener('click', () => R.refreshPhone());
    document.getElementById('android-device').addEventListener('change', () => R.refreshPhoneInfo());
    document.querySelectorAll('[data-phone-nav]').forEach(button => button.addEventListener('click', () => phoneAction('/api/phone/navigation', { serial: serial(), action: button.dataset.phoneNav }, 'Phone navigation sent.')));
    document.getElementById('phone-tap').addEventListener('click', () => phoneAction('/api/phone/tap', { serial: serial(), x: Number(value('phone-x')), y: Number(value('phone-y')) }, 'Tap sent to phone.'));
    document.getElementById('phone-swipe').addEventListener('click', () => phoneAction('/api/phone/swipe', { serial: serial(), x1: Number(value('swipe-x1')), y1: Number(value('swipe-y1')), x2: Number(value('swipe-x2')), y2: Number(value('swipe-y2')), duration_ms: 350 }, 'Swipe sent to phone.'));
    document.getElementById('send-phone-text').addEventListener('click', () => {
      const text = value('phone-text');
      if (!text) return;
      phoneAction('/api/phone/type', { serial: serial(), text }, 'Text sent to phone.').then(() => { document.getElementById('phone-text').value = ''; });
    });
    document.getElementById('open-phone-app').addEventListener('click', () => {
      const packageName = value('phone-package');
      if (packageName) phoneAction('/api/phone/open-app', { serial: serial(), package: packageName }, 'App launch requested.');
    });
    document.getElementById('start-mirror').addEventListener('click', () => phoneAction('/api/phone/mirror', { serial: serial() }, 'scrcpy launch requested.'));

    let powerAction = null;
    const dialog = document.getElementById('power-confirm');
    document.querySelectorAll('[data-power]').forEach(button => button.addEventListener('click', () => {
      const action = button.dataset.power;
      if (action === 'shutdown' || action === 'restart') {
        powerAction = action;
        document.getElementById('confirm-title').textContent = action === 'shutdown' ? 'Shut down this PC?' : 'Restart this PC?';
        document.getElementById('confirm-copy').textContent = `The PC will ${action === 'shutdown' ? 'shut down' : 'restart'} in 30 seconds. You can cancel the request from this dashboard.`;
        document.getElementById('confirm-continue').textContent = action === 'shutdown' ? 'Confirm shutdown' : 'Confirm restart';
        dialog.showModal();
      } else if (window.confirm(`Send ${action} request to this Windows PC?`)) sendPower(action);
    }));
    document.getElementById('confirm-cancel').addEventListener('click', () => dialog.close());
    document.getElementById('confirm-continue').addEventListener('click', () => { dialog.close(); if (powerAction) sendPower(powerAction); });
    document.getElementById('cancel-power').addEventListener('click', () => sendPower('cancel'));
    document.getElementById('send-wol').addEventListener('click', () => {
      R.api('/api/power/wake', { method: 'POST', body: { mac_address: value('wol-mac'), broadcast_ip: value('wol-broadcast') || '255.255.255.255', port: 9 } })
        .then(() => R.toast('Wake-on-LAN packet sent.', 'success')).catch(error => R.toast(error.message, 'error'));
    });

    function value(id) { return document.getElementById(id).value.trim(); }
    function serial() {
      const selected = value('android-device');
      if (!selected) { R.toast('Connect and select an authorized Android device first.', 'error'); return ''; }
      return selected;
    }
    async function phoneAction(path, body, successText) {
      if (!body.serial) return;
      try { await R.api(path, { method: 'POST', body }); R.toast(successText, 'success'); }
      catch (error) { if (error.message !== 'No Android device selected.') R.toast(error.message, 'error'); }
    }
    function sendKey(key) {
      window.RemoteSocket.send('pc.keyboard.press', { key }).then(() => R.toast('Key sent.', 'success')).catch(error => R.toast(error.message, 'error'));
    }
    function sendHotkey(value) {
      const keys = value.split('+').map(item => item.trim());
      window.RemoteSocket.send('pc.keyboard.hotkey', { keys }).then(() => R.toast('Shortcut sent.', 'success')).catch(error => R.toast(error.message, 'error'));
    }
    function sendPower(action) {
      R.api('/api/power/action', { method: 'POST', body: { action } })
        .then(result => R.toast(result.status === 'scheduled' ? `${action} scheduled in 30 seconds. You can cancel it below.` : `Power action ${result.status}.`, 'success'))
        .catch(error => R.toast(error.message, 'error'));
    }
  }

  document.addEventListener('DOMContentLoaded', initControls);
})();
