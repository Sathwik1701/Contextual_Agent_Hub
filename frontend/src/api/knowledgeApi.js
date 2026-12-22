import { apiFetch } from './client';

export const KNOWLEDGE_CATEGORIES = [
  'research',
  'learning_notes',
  'projects',
  'skills',
  'interests',
  'profile',
  'resume',
  'general',
];

export function listKnowledgeDocuments(category = '') {
  const qs = category ? `?category=${encodeURIComponent(category)}` : '';
  return apiFetch(`/knowledge/documents${qs}`);
}

export function getKnowledgeDocument(documentId) {
  return apiFetch(`/knowledge/documents/${encodeURIComponent(documentId)}`);
}

export function uploadKnowledgeDocument({ file, category = 'general', sourceUrls = [] }) {
  const formData = new FormData();
  formData.append('file', file);
  formData.append('category', category);
  if (sourceUrls.length > 0) {
    formData.append('source_urls', JSON.stringify(sourceUrls));
  }
  return apiFetch('/knowledge/documents/upload', {
    method: 'POST',
    body: formData,
  });
}

export function updateKnowledgeDocument(documentId, { content, filename, category, sourceUrls }) {
  return apiFetch(`/knowledge/documents/${encodeURIComponent(documentId)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      content,
      filename,
      category,
      source_urls: sourceUrls,
    }),
  });
}

export function deleteKnowledgeDocument(documentId) {
  return apiFetch(`/knowledge/documents/${encodeURIComponent(documentId)}`, {
    method: 'DELETE',
  });
}
