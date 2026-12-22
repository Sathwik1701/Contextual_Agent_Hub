import { apiFetch } from './client';

export function listSessions() {
  return apiFetch('/sessions');
}

export function createSession(title = 'New Chat') {
  return apiFetch('/sessions', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title }),
  });
}

export function getSessionMessages(sessionId) {
  return apiFetch(`/sessions/${encodeURIComponent(sessionId)}/messages`);
}

export function deleteSession(sessionId) {
  return apiFetch(`/sessions/${encodeURIComponent(sessionId)}`, {
    method: 'DELETE',
  });
}
