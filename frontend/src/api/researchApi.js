import { API_BASE, apiFetch, fetchWithAuth } from './client';

export function listSessionDrafts(sessionId, { includeDiscarded = false } = {}) {
  const qs = `?include_discarded=${includeDiscarded ? 'true' : 'false'}`;
  return apiFetch(`/research/session/${encodeURIComponent(sessionId)}${qs}`);
}

export function getResearchDraft(draftId, sessionId) {
  const qs = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : '';
  return apiFetch(`/research/${encodeURIComponent(draftId)}${qs}`);
}

export function editResearchDraft(draftId, { sessionId, editedTitle, editedMarkdown, category }) {
  return apiFetch(`/research/${encodeURIComponent(draftId)}/edit`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      session_id: sessionId,
      edited_title: editedTitle,
      edited_markdown: editedMarkdown,
      category,
    }),
  });
}

async function postPhase4Transition(path, body) {
  const res = await fetchWithAuth(`${API_BASE}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  return { ok: res.ok, httpStatus: res.status, data };
}

export function saveResearchDraft(draftId, { sessionId, category, editedTitle }) {
  return postPhase4Transition(`/research/${encodeURIComponent(draftId)}/save`, {
    session_id: sessionId,
    category,
    edited_title: editedTitle,
  });
}

export function reconcileResearchDraft(draftId, { sessionId }) {
  return postPhase4Transition(`/research/${encodeURIComponent(draftId)}/reconcile`, {
    session_id: sessionId,
  });
}

export function discardResearchDraft(draftId, { sessionId }) {
  return apiFetch(`/research/${encodeURIComponent(draftId)}/discard`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ session_id: sessionId }),
  });
}
