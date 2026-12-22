import { API_BASE, apiFetch, fetchWithAuth } from './client';

export function sendChatMessage({ sessionId, text, documentIds = [] }) {
  return apiFetch('/chat/message', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      session_id: sessionId,
      text,
      document_ids: documentIds,
      stream: false,
    }),
  });
}

/**
 * Streams events from POST /api/chat/message with stream=true.
 * Yields backend events: workflow_step, research_progress, citations, report_ready, token, done.
 */
export async function streamChatMessage({
  sessionId,
  text,
  documentIds = [],
  signal,
  onEvent,
}) {
  const res = await fetchWithAuth(`${API_BASE}/chat/message`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      session_id: sessionId,
      text,
      document_ids: documentIds,
      stream: true,
    }),
    signal,
  });

  if (!res.ok) {
    const errData = await res.json().catch(() => ({}));
    throw new Error(errData.detail || `Chat stream failed (${res.status})`);
  }

  if (!res.body) {
    throw new Error('Streaming response body unavailable.');
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let receivedDone = false;
  let streamErrorMessage = null;

  const dispatchEvent = (parsed) => {
    if (!parsed || typeof parsed !== 'object') return;
    if (parsed.type === 'done') {
      receivedDone = true;
    } else if (parsed.type === 'error') {
      streamErrorMessage = parsed.message || 'Response generation failed.';
    }
    onEvent?.(parsed);
  };

  while (true) {
    const { value, done } = await reader.read();
    if (done) {
      buffer += decoder.decode();
      buffer = buffer.replace(/\r\n/g, '\n');
      if (buffer.trim()) {
        const tailLines = buffer
          .split('\n')
          .filter((l) => l.startsWith('data:'))
          .map((l) => l.slice(5).trimStart());
        if (tailLines.length > 0) {
          try {
            dispatchEvent(JSON.parse(tailLines.join('\n')));
          } catch (e) {
            // Ignore incomplete non-JSON tail
          }
        }
      }
      break;
    }
    buffer = (buffer + decoder.decode(value, { stream: true })).replace(/\r\n/g, '\n');

    let sepIndex;
    while ((sepIndex = buffer.indexOf('\n\n')) !== -1) {
      const rawBlock = buffer.slice(0, sepIndex);
      buffer = buffer.slice(sepIndex + 2);
      const dataLines = rawBlock
        .split('\n')
        .filter((l) => l.startsWith('data:'))
        .map((l) => l.slice(5).trimStart());
      if (dataLines.length === 0) continue;
      const payloadStr = dataLines.join('\n');
      try {
        const parsed = JSON.parse(payloadStr);
        dispatchEvent(parsed);
      } catch (e) {
        // Ignore non-JSON SSE keepalives
      }
    }
  }

  if (!signal?.aborted) {
    if (streamErrorMessage) {
      throw new Error(streamErrorMessage);
    }
    if (!receivedDone) {
      throw new Error('Response stream closed unexpectedly before completion.');
    }
  }
}
