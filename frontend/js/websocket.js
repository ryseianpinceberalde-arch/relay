(function () {
  class RemoteSocket extends EventTarget {
    constructor() {
      super();
      this.socket = null;
      this.pending = new Map();
      this.retry = 0;
      this.closedByUser = false;
      this.counter = 0;
      this.authenticated = false;
      this.ticket = '';
      this.freeStatusTimer = null;
    }

    connect(ticket = '') {
      if (this.socket && (this.socket.readyState === WebSocket.OPEN || this.socket.readyState === WebSocket.CONNECTING)) return;
      if (ticket) this.ticket = ticket;
      this.closedByUser = false;
      this.authenticated = false;
      const relay = window.RELAY_CONFIG || {};
      if (relay.mode === 'supabase-poll') {
        window.SupabaseRelay.ensureAuth().then(() => {
          if (this.closedByUser) return;
          this.authenticated = true;
          window.SupabaseRelay.isOnline();
          if (!this.freeStatusTimer) this.freeStatusTimer = window.setInterval(() => window.SupabaseRelay.isOnline(), 15000);
        }).catch(error => {
          this.authenticated = false;
          this.dispatchEvent(new CustomEvent('connection', { detail: { connected: false, error: error.message } }));
          if (!this.closedByUser) window.setTimeout(() => this.connect(), 3000);
        });
        return;
      }
      const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
      const base = relay.websocketUrl || `${scheme}//${location.host}`;
      const socket = new WebSocket(`${base.replace(/\/$/, '')}/ws${relay.remote ? '/browser' : ''}`);
      this.socket = socket;
      socket.addEventListener('open', () => {
        this.retry = 0;
        if (relay.remote) {
          if (!this.ticket) { socket.close(4401, 'Missing relay ticket'); return; }
          socket.send(JSON.stringify({ type: 'auth', ticket: this.ticket }));
        } else {
          this.authenticated = true;
          this.dispatchEvent(new CustomEvent('connection', { detail: { connected: true } }));
        }
      });
      socket.addEventListener('message', event => {
        let message;
        try { message = JSON.parse(event.data); } catch { return; }
        if (message.type === 'auth.ok') {
          this.authenticated = true;
          this.dispatchEvent(new CustomEvent('connection', { detail: { connected: true } }));
          return;
        }
        if (message.type === 'ack') {
          const pending = this.pending.get(message.id);
          if (pending) {
            clearTimeout(pending.timer);
            this.pending.delete(message.id);
            message.ok ? pending.resolve(message.result) : pending.reject(new Error(message.error || 'Command failed.'));
          }
        } else {
          this.dispatchEvent(new CustomEvent(message.type || 'event', { detail: message }));
        }
      });
      socket.addEventListener('close', event => {
        if (this.socket === socket) this.socket = null;
        for (const [, pending] of this.pending) {
          clearTimeout(pending.timer);
          pending.reject(new Error('Connection closed.'));
        }
        this.pending.clear();
        this.authenticated = false;
        this.dispatchEvent(new CustomEvent('connection', { detail: { connected: false, code: event.code } }));
        if (!this.closedByUser) {
          const delay = Math.min(15000, 700 * (2 ** Math.min(this.retry++, 5)));
          window.setTimeout(() => {
            const relay = window.RELAY_CONFIG || {};
            if (relay.remote && window.Remote?.api) {
              window.Remote.api('/api/auth/me').then(session => this.connect(session.websocket_ticket)).catch(() => this.connect());
            } else this.connect();
          }, delay);
        }
      });
      socket.addEventListener('error', () => socket.close());
    }

    send(type, data = {}) {
      const relay = window.RELAY_CONFIG || {};
      if (relay.mode === 'supabase-poll') {
        if (!this.authenticated || !window.SupabaseRelay.online) return Promise.reject(new Error('Windows control channel is offline.'));
        const id = `${Date.now().toString(36)}-${(++this.counter).toString(36)}`;
        return window.SupabaseRelay.sendControl({ id, type, data }, 10000).then(ack => {
          if (ack && ack.ok) return ack.result;
          throw new Error(ack?.error || 'Command failed.');
        });
      }
      if (!this.socket || this.socket.readyState !== WebSocket.OPEN || !this.authenticated) return Promise.reject(new Error('Live connection is offline.'));
      const id = `${Date.now().toString(36)}-${(++this.counter).toString(36)}`;
      return new Promise((resolve, reject) => {
        const timer = window.setTimeout(() => {
          this.pending.delete(id);
          reject(new Error('Command acknowledgement timed out.'));
        }, 7000);
        this.pending.set(id, { resolve, reject, timer });
        this.socket.send(JSON.stringify({ id, type, data }));
      });
    }

    close() {
      this.closedByUser = true;
      if (this.freeStatusTimer) window.clearInterval(this.freeStatusTimer);
      this.freeStatusTimer = null;
      window.SupabaseRelay?.close();
      if (this.socket) this.socket.close();
    }
  }

  window.RemoteSocket = new RemoteSocket();
})();
