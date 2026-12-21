(function () {
  const config = window.RELAY_CONFIG || {};
  if (config.mode !== 'supabase-poll') return;

  const AUTH_KEY = 'relaydesk-supabase-anon';
  const MAX_BODY_BYTES = 6 * 1024 * 1024;
  const POLL_INTERVAL_MS = 350;

  class SupabaseRelay {
    constructor() {
      this.auth = null;
      this.authPromise = null;
      this.refreshTimer = null;
      this.online = false;
    }

    async ensureAuth(forceRefresh = false) {
      if (this.authPromise) return this.authPromise;
      this.authPromise = this._ensureAuth(forceRefresh);
      try { return await this.authPromise; }
      finally { this.authPromise = null; }
    }

    async _ensureAuth(forceRefresh) {
      if (!this.auth) {
        try { this.auth = JSON.parse(localStorage.getItem(AUTH_KEY) || 'null'); }
        catch { this.auth = null; }
      }
      if (!this.auth || !this.auth.refreshToken || !this.auth.userId) {
        this.auth = await this._signInAnonymously();
      } else if (forceRefresh || !this.auth.accessToken || this.auth.expiresAt < Date.now() + 120000) {
        try { this.auth = await this._refreshAuth(); }
        catch { this.auth = await this._signInAnonymously(); }
      }
      if (!this.refreshTimer) {
        this.refreshTimer = window.setInterval(() => {
          this.ensureAuth(true).catch(() => this._setOnline(false));
        }, 45 * 60 * 1000);
      }
      return this.auth;
    }

    async _authRequest(path, body) {
      const response = await fetch(`${config.supabaseUrl.replace(/\/$/, '')}/auth/v1/${path}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', apikey: config.publishableKey },
        body: JSON.stringify(body),
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(result.msg || result.message || result.error_description || result.error || `Supabase sign-in failed (${response.status}).`);
      return result;
    }

    async _signInAnonymously() {
      localStorage.removeItem(AUTH_KEY);
      const result = await this._authRequest('signup', { data: {} });
      return this._saveAuth(result);
    }

    async _refreshAuth() {
      const result = await this._authRequest('token?grant_type=refresh_token', { refresh_token: this.auth.refreshToken });
      return this._saveAuth(result);
    }

    _saveAuth(result) {
      const auth = {
        userId: result.user?.id || result.user_id,
        accessToken: result.access_token,
        refreshToken: result.refresh_token,
        expiresAt: Date.now() + Number(result.expires_in || 3600) * 1000,
      };
      if (!auth.userId || !auth.accessToken || !auth.refreshToken) throw new Error('Supabase returned an incomplete anonymous sign-in response.');
      localStorage.setItem(AUTH_KEY, JSON.stringify(auth));
      return auth;
    }

    _tableUrl(table, params = {}) {
      const url = new URL(`${config.supabaseUrl.replace(/\/$/, '')}/rest/v1/${table}`);
      for (const [name, value] of Object.entries(params)) url.searchParams.set(name, value);
      return url;
    }

    async _request(method, table, { params = {}, body, prefer = '' } = {}, retry = true) {
      const auth = await this.ensureAuth();
      const headers = {
        apikey: config.publishableKey,
        Authorization: `Bearer ${auth.accessToken}`,
      };
      if (body !== undefined) headers['Content-Type'] = 'application/json';
      if (prefer) headers.Prefer = prefer;
      const response = await fetch(this._tableUrl(table, params), {
        method, headers,
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      if (response.status === 401 && retry) {
        await this.ensureAuth(true);
        return this._request(method, table, { params, body, prefer }, false);
      }
      if (!response.ok) throw new Error(`Supabase relay returned HTTP ${response.status}.`);
      const text = await response.text();
      return text ? JSON.parse(text) : null;
    }

    async _enqueue(packet, timeoutMs = 60000) {
      const auth = await this.ensureAuth();
      const id = crypto.randomUUID
        ? crypto.randomUUID()
        : 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, char => {
          const random = Math.random() * 16 | 0;
          return (char === 'x' ? random : (random & 0x3 | 0x8)).toString(16);
        });
      await this._request('POST', 'relay_requests', {
        body: { request_id: id, user_id: auth.userId, payload: packet },
        prefer: 'return=minimal',
      });
      const expiresAt = Date.now() + timeoutMs;
      while (Date.now() < expiresAt) {
        const rows = await this._request('GET', 'relay_requests', {
          params: {
            select: 'response',
            request_id: `eq.${id}`,
            user_id: `eq.${auth.userId}`,
            limit: '1',
          },
        });
        if (Array.isArray(rows) && rows.length && rows[0].response) {
          await this._request('DELETE', 'relay_requests', {
            params: { request_id: `eq.${id}`, user_id: `eq.${auth.userId}` },
          });
          return rows[0].response;
        }
        await new Promise(resolve => window.setTimeout(resolve, POLL_INTERVAL_MS));
      }
      this._request('DELETE', 'relay_requests', {
        params: { request_id: `eq.${id}`, user_id: `eq.${auth.userId}` },
      }).catch(() => {});
      throw new Error('Windows PC did not answer. Check that run.bat and run-remote-agent.bat are running.');
    }

    async fetchApi(input, init) {
      const request = input instanceof Request
        ? new Request(input, init)
        : new Request(new URL(String(input), location.href), init);
      const method = request.method.toUpperCase();
      const url = new URL(request.url);
      const bytes = method === 'GET' || method === 'HEAD' ? new Uint8Array() : new Uint8Array(await request.arrayBuffer());
      if (bytes.byteLength > MAX_BODY_BYTES) throw new Error('Free Supabase relay requests are limited to 4 MB.');
      const packet = await this._enqueue({
        kind: 'http', method,
        path: url.pathname + url.search,
        content_type: request.headers.get('content-type') || '',
        body: this._toBase64(bytes),
      });
      const responseBytes = this._fromBase64(packet.body || '');
      return new Response(method === 'HEAD' || packet.status === 204 ? null : responseBytes, {
        status: Number(packet.status || 502),
        headers: new Headers(packet.headers || {}),
      });
    }

    async sendControl(message, timeoutMs = 10000) {
      return this._enqueue({ kind: 'ws', message }, timeoutMs);
    }

    async isOnline() {
      try {
        const rows = await this._request('GET', 'relay_status', {
          params: { select: 'online,updated_at', status_id: 'eq.agent', limit: '1' },
        });
        const status = Array.isArray(rows) ? rows[0] : null;
        const online = Boolean(status?.online && Date.now() - Date.parse(status.updated_at) < 60000);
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
      if (this.refreshTimer) window.clearInterval(this.refreshTimer);
      this.refreshTimer = null;
    }

    _toBase64(bytes) {
      let binary = '';
      for (let start = 0; start < bytes.length; start += 0x8000) {
        binary += String.fromCharCode(...bytes.subarray(start, start + 0x8000));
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

  const relay = new SupabaseRelay();
  const originalFetch = window.fetch.bind(window);
  window.fetch = (input, init) => {
    try {
      const url = input instanceof Request ? new URL(input.url) : new URL(String(input), location.href);
      if (url.origin === location.origin && url.pathname.startsWith('/api/')) return relay.fetchApi(input, init);
    } catch { /* Preserve the browser's normal fetch error for invalid inputs. */ }
    return originalFetch(input, init);
  };
  window.SupabaseRelay = relay;
})();
