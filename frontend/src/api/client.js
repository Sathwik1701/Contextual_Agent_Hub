import { getAccessToken, tryRefreshAccessToken } from '../lib/supabase';

export const API_BASE = import.meta.env.VITE_API_BASE_URL || '/api';

let unauthorizedHandler = null;

export function setUnauthorizedHandler(fn) {
  unauthorizedHandler = typeof fn === 'function' ? fn : null;
}

export function notifyUnauthorized() {
  if (unauthorizedHandler) {
    unauthorizedHandler();
  }
}

export class ApiError extends Error {
  constructor(message, status, payload = null) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.payload = payload;
  }
}

export async function buildAuthHeaders(extraHeaders = {}, tokenOverride = null) {
  const headers = new Headers(extraHeaders || {});
  if (tokenOverride) {
    headers.set('Authorization', `Bearer ${tokenOverride}`);
    return headers;
  }
  if (!headers.has('Authorization')) {
    const token = await getAccessToken();
    if (token) {
      headers.set('Authorization', `Bearer ${token}`);
    }
  }
  return headers;
}

export async function fetchWithAuth(url, options = {}) {
  const headers = await buildAuthHeaders(options.headers);
  let res = await fetch(url, { ...options, headers });

  // On 401, attempt a single shared Supabase token refresh before deciding whether the session is dead.
  // Never wipe localStorage on 403 Forbidden or when Supabase still has a live refreshable session.
  if (res.status === 401) {
    const sentAuth = headers.get('Authorization');
    const latestToken = await getAccessToken();
    if (latestToken && `Bearer ${latestToken}` !== sentAuth) {
      const retryHeaders = await buildAuthHeaders(options.headers, latestToken);
      return fetch(url, { ...options, headers: retryHeaders });
    }
    const { token: freshToken, sessionInvalid } = await tryRefreshAccessToken();
    if (freshToken) {
      const retryHeaders = await buildAuthHeaders(options.headers, freshToken);
      res = await fetch(url, { ...options, headers: retryHeaders });
    } else if (sessionInvalid) {
      notifyUnauthorized();
    }
  }

  return res;
}

export async function apiFetch(path, options = {}) {
  const url = path.startsWith('http') ? path : `${API_BASE}${path}`;
  const res = await fetchWithAuth(url, options);
  const contentType = res.headers.get('content-type') || '';
  let data = null;

  if (contentType.includes('application/json')) {
    data = await res.json().catch(() => null);
  } else {
    const text = await res.text().catch(() => '');
    data = text || null;
  }

  if (!res.ok) {
    const msg =
      (data && (data.detail || data.message || data.error)) ||
      `Request failed (${res.status})`;
    throw new ApiError(msg, res.status, data);
  }

  return data;
}

export async function getGatewayHealth() {
  return apiFetch('/health');
}
