(function () {
  const config = window.RELAY_CONFIG || {};
  if (config.mode !== 'firebase-rtdb') return;

  const AUTH_KEY = 'relaydesk-firebase-anon';
  const TOKEN_URL = 'https://securetoken.googleapis.com/v1/token';
  const SIGN_UP_URL = 'https://identitytoolkit.googleapis.com/v1/accounts:signUp';
  const MAX_BODY_BYTES = 6 * 1024 * 1024;

  class FirebaseRelay {
    constructor() {
      this.auth = null;
      this.responseStream = null;
      this.streamToken = '';
      this.pending = new Map();
      this.refreshTimer = null;
      this.online = false;
    }

    async ensureAuth(forceRefresh = false) {
      if (!this.auth) {
        try { this.auth = JSON.parse(localStorage.getItem(AUTH_KEY) || 'null'); }
        catch { this.auth = null; }
      }
      if (!this.auth || !this.auth.refreshToken) {
        const response = await fetch(`${SIGN_UP_URL}?key=${encodeURIComponent(config.apiKey)}`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ returnSecureToken: true }),
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error?.message || 'Firebase anonymous sign-in is unavailable.');
        this.auth = this._saveAuth(result);
      } else if (forceRefresh || !this.auth.idToken || this.auth.expiresAt < Date.now() + 120000) {
        const response = await fetch(`${TOKEN_URL}?key=${encodeURIComponent(config.apiKey)}`, {
          method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
          body: new URLSearchParams({ grant_type: 'refresh_token', refresh_token: this.auth.refreshToken }),
        });
        const result = await response.json();
        if (!response.ok) {
          this.auth = null;
          localStorage.removeItem(AUTH_KEY);
          return this.ensureAuth();
        }
        this.auth = this._saveAuth(result);
      }
      this._openResponseStream();
      if (!this.refreshTimer) {
        this.refreshTimer = window.setInterval(() => {
          this.ensureAuth(true).catch(() => this._setOnline(false));
        }, 45 * 60 * 1000);
      }
      return this.auth;
    }

    _saveAuth(result) {
      const auth = {
        uid: result.localId || result.user_id || result.userId,
        idToken: result.idToken || result.id_token,
        refreshToken: result.refreshToken || result.refresh_token,
        expiresAt: Date.now() + Number(result.expiresIn || result.expires_in || 3600) * 1000,
      };
      if (!auth.uid || !auth.idToken || !auth.refreshToken) throw new Error('Firebase returned an incomplete sign-in response.');
      localStorage.setItem(AUTH_KEY, JSON.stringify(auth));
      return auth;
    }

    _databaseUrl(path) {
      return `${config.databaseUrl.replace(/\/$/, '')}/${path}.json`;
    }

    async _databaseRequest(method, path, value) {
      const auth = await this.ensureAuth();
      const url = new URL(this._databaseUrl(path));
      url.searchParams.set('auth', auth.idToken);
      const response = await fetch(url, {
        method,
        headers: value === undefined ? {} : { 'Content-Type': 'application/json' },
        body: value === undefined ? undefined : JSON.stringify(value),
      });
      if (!response.ok) throw new Error(`Firebase relay returned HTTP ${response.status}.`);
      return response;
    }

    _openResponseStream() {
      if (!this.auth || (this.responseStream && this.streamToken === this.auth.idToken)) return;
      if (this.responseStream) this.responseStream.close();
      this.streamToken = this.auth.idToken;
      const url = new URL(this._databaseUrl(`responses/${this.auth.uid}`));
      url.searchParams.set('auth', this.auth.idToken);
      const stream = new EventSource(url);
      this.responseStream = stream;
      stream.addEventListener('put', event => this._receiveResponses(event));
      stream.addEventListener('patch', event => this._receiveResponses(event));
      stream.onerror = () => {
        if (this.responseStream !== stream) return;
        stream.close();
        this.responseStream = null;
        window.setTimeout(() => this.ensureAuth(true).catch(() => {}), 2000);
      };
    }

    _receiveResponses(event) {
      let packet;
      try { packet = JSON.parse(event.data); } catch { return; }
      const path = String(packet.path || '/');
      const data = packet.data;
      if (data == null) return;
      if (path === '/' && typeof data === 'object') {
        for (const [id, result] of Object.entries(data)) this._resolve(id, result);
        return;
      }
      const parts = path.split('/').filter(Boolean);
      if (parts.length === 1) this._resolve(parts[0], data);
      else if (parts.length === 0 && typeof data === 'object') {
        for (const [id, result] of Object.entries(data)) this._resolve(id, result);
      }
    }

    _resolve(id, result) {
      const pending = this.pending.get(id);
      if (!pending || !result || typeof result !== 'object') return;
      clearTimeout(pending.timer);
      this.pending.delete(id);
      pending.resolve(result);
      this._databaseRequest('DELETE', `responses/${this.auth.uid}/${id}`).catch(() => {});
    }

    async _enqueue(packet, timeoutMs = 60000) {
      const auth = await this.ensureAuth();
      const id = crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
      const response = new Promise((resolve, reject) => {
        const timer = window.setTimeout(() => {
          this.pending.delete(id);
          this._databaseRequest('DELETE', `requests/${auth.uid}/${id}`).catch(() => {});
          reject(new Error('Windows PC did not answer. Check that run.bat and run-remote-agent.bat are running.'));
        }, timeoutMs);
        this.pending.set(id, { resolve, reject, timer });
      });
      try {
        await this._databaseRequest('PUT', `requests/${auth.uid}/${id}`, packet);
      } catch (error) {
        const item = this.pending.get(id);
        if (item) clearTimeout(item.timer);
        this.pending.delete(id);
        throw error;
      }
      return response;
    }

    async fetchApi(input, init) {
      const request = input instanceof Request
        ? new Request(input, init)
        : new Request(new URL(String(input), location.href), init);
      const method = request.method.toUpperCase();
      const url = new URL(request.url);
      const bytes = method === 'GET' || method === 'HEAD' ? new Uint8Array() : new Uint8Array(await request.arrayBuffer());
      if (bytes.byteLength > MAX_BODY_BYTES) throw new Error('Free Firebase relay requests are limited to 4 MB.');
      const packet = await this._enqueue({
        kind: 'http', method,
        path: url.pathname + url.search,
        content_type: request.headers.get('content-type') || '',
        body: this._toBase64(bytes),
      });
      const responseBytes = this._fromBase64(packet.body || '');
      const headers = new Headers(packet.headers || {});
      return new Response(method === 'HEAD' || packet.status === 204 ? null : responseBytes, {
        status: Number(packet.status || 502), headers,
      });
    }

    async sendControl(message, timeoutMs = 10000) {
      return this._enqueue({ kind: 'ws', message }, timeoutMs);
    }

    async isOnline() {
      try {
        const response = await this._databaseRequest('GET', 'status/agent');
        const status = await response.json();
        const online = Boolean(status && status.online && Date.now() - Number(status.last_seen || 0) < 60000);
        this._setOnline(online);
        return online;
      } catch {
        this._setOnline(false);
        return false;
      }
    }

    _setOnline(online) {
      if (this.online === online) return;
      this.online = online;
      window.RemoteSocket?.dispatchEvent(new CustomEvent('connection', { detail: { connected: online } }));
    }

    close() {
      if (this.responseStream) this.responseStream.close();
      this.responseStream = null;
      if (this.refreshTimer) window.clearInterval(this.refreshTimer);
      this.refreshTimer = null;
      for (const item of this.pending.values()) {
        clearTimeout(item.timer);
        item.reject(new Error('Relay connection closed.'));
      }
      this.pending.clear();
    }

    _toBase64(bytes) {
      let binary = '';
      const chunk = 0x8000;
      for (let start = 0; start < bytes.length; start += chunk) {
        binary += String.fromCharCode(...bytes.subarray(start, start + chunk));
      }
      return btoa(binary);
    }

    _fromBase64(value) {
      const binary = atob(value);
      const bytes = new Uint8Array(binary.length);
      for (let index = 0; index < binary.length; index++) bytes[index] = binary.charCodeAt(index);
      return bytes;
    }
  }

  const relay = new FirebaseRelay();
  const originalFetch = window.fetch.bind(window);
  window.fetch = (input, init) => {
    try {
      const url = input instanceof Request ? new URL(input.url) : new URL(String(input), location.href);
      if (url.origin === location.origin && url.pathname.startsWith('/api/')) return relay.fetchApi(input, init);
    } catch { /* Preserve the browser's normal fetch error for invalid inputs. */ }
    return originalFetch(input, init);
  };
  window.FirebaseRelay = relay;
})();
