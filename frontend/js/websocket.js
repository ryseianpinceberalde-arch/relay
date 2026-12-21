(function () {
  class RemoteSocket extends EventTarget {
    constructor() {
      super();
      this.socket = null;
      this.pending = new Map();
      this.retry = 0;
      this.closedByUser = false;
      this.counter = 0;
    }

    connect() {
      if (this.socket && (this.socket.readyState === WebSocket.OPEN || this.socket.readyState === WebSocket.CONNECTING)) return;
      this.closedByUser = false;
      const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
      const socket = new WebSocket(`${scheme}//${location.host}/ws`);
      this.socket = socket;
      socket.addEventListener('open', () => {
        this.retry = 0;
        this.dispatchEvent(new CustomEvent('connection', { detail: { connected: true } }));
      });
      socket.addEventListener('message', event => {
        let message;
        try { message = JSON.parse(event.data); } catch { return; }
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
        this.dispatchEvent(new CustomEvent('connection', { detail: { connected: false, code: event.code } }));
        if (!this.closedByUser) {
          const delay = Math.min(15000, 700 * (2 ** Math.min(this.retry++, 5)));
          window.setTimeout(() => this.connect(), delay);
        }
      });
      socket.addEventListener('error', () => socket.close());
    }

    send(type, data = {}) {
      if (!this.socket || this.socket.readyState !== WebSocket.OPEN) return Promise.reject(new Error('Live connection is offline.'));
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
      if (this.socket) this.socket.close();
    }
  }

  window.RemoteSocket = new RemoteSocket();
})();
