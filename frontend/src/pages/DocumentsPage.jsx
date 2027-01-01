import React, { useEffect, useState } from 'react';
import {
  AlertCircle,
  CheckCircle,
  Edit3,
  FileText,
  RefreshCw,
  Trash2,
  Upload,
} from 'lucide-react';
import {
  KNOWLEDGE_CATEGORIES,
  deleteKnowledgeDocument,
  getKnowledgeDocument,
  updateKnowledgeDocument,
  uploadKnowledgeDocument,
} from '../api/knowledgeApi';
import { Badge } from '../components/ui/Badge';
import { Button } from '../components/ui/Button';
import { Card } from '../components/ui/Card';
import { EmptyState } from '../components/ui/EmptyState';
import { ConfirmModal } from '../components/ui/Modal';
import { useAppState } from '../hooks/useAppState';

const MAX_UPLOAD_BYTES = 25 * 1024 * 1024;
const ALLOWED_EXTENSIONS = ['.pdf', '.txt', '.md'];

export function DocumentsPage() {
  const {
    documents,
    documentsLoading,
    refreshDocuments,
    appendLiveEvent,
  } = useAppState();

  const [categoryFilter, setCategoryFilter] = useState('');
  const [filteredDocs, setFilteredDocs] = useState([]);
  const [selectedDocId, setSelectedDocId] = useState(null);
  const [docDetail, setDocDetail] = useState(null);
  const [detailLoading, setDetailLoading] = useState(false);

  // Upload state
  const [uploadCategory, setUploadCategory] = useState('general');
  const [uploadSourceUrls, setUploadSourceUrls] = useState('');
  const [uploading, setUploading] = useState(false);
  const [uploadNotice, setUploadNotice] = useState('');
  const [docError, setDocError] = useState('');

  // Versioned edit state
  const [editing, setEditing] = useState(false);
  const [editFilename, setEditFilename] = useState('');
  const [editCategory, setEditCategory] = useState('general');
  const [editSourceUrls, setEditSourceUrls] = useState('');
  const [editContent, setEditContent] = useState('');
  const [savingUpdate, setSavingUpdate] = useState(false);

  // Delete confirm modal
  const [deleteTarget, setDeleteTarget] = useState(null);
  const [deleting, setDeleting] = useState(false);

  const loadList = async (cat = categoryFilter) => {
    setDocError('');
    try {
      const list = await refreshDocuments(cat);
      setFilteredDocs(Array.isArray(list) ? list : []);
    } catch (err) {
      setDocError(err.message || 'Failed to load documents from Flash RAG.');
    }
  };

  useEffect(() => {
    loadList(categoryFilter);
  }, [categoryFilter]);

  useEffect(() => {
    if (!categoryFilter) {
      setFilteredDocs(documents);
    }
  }, [documents, categoryFilter]);

  const handleSelectDoc = async (docId) => {
    setSelectedDocId(docId);
    setDetailLoading(true);
    setDocError('');
    setEditing(false);
    try {
      const detail = await getKnowledgeDocument(docId);
      setDocDetail(detail);
      setEditFilename(detail.filename || '');
      setEditCategory(detail.category || 'general');
      setEditSourceUrls(Array.isArray(detail.source_urls) ? detail.source_urls.join(', ') : '');
      setEditContent(detail.content || '');
    } catch (err) {
      setDocError(err.message || 'Failed to inspect document details.');
    } finally {
      setDetailLoading(false);
    }
  };

  const handleFileUpload = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;

    setDocError('');
    setUploadNotice('');

    const lower = file.name.toLowerCase();
    if (!ALLOWED_EXTENSIONS.some((ext) => lower.endsWith(ext))) {
      setDocError('Unsupported file format. Accepted formats: .pdf, .txt, .md');
      return;
    }
    if (file.size === 0) {
      setDocError('Uploaded file cannot be empty.');
      return;
    }
    if (file.size > MAX_UPLOAD_BYTES) {
      setDocError('File exceeds the 25 MB maximum upload limit.');
      return;
    }

    const parsedUrls = uploadSourceUrls
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);

    setUploading(true);
    try {
      const res = await uploadKnowledgeDocument({
        file,
        category: uploadCategory,
        sourceUrls: parsedUrls,
      });
      appendLiveEvent({
        type: 'document_upload',
        document_id: res.document_id,
        filename: res.filename,
        version: res.version,
        message: res.message,
      });
      setUploadNotice(
        res.is_duplicate
          ? `Duplicate content matched existing document (${res.document_id}, v${res.version}).`
          : `Ingested "${res.filename}" (${res.total_chunks} chunks, v${res.version}).`
      );
      setUploadSourceUrls('');
      await loadList(categoryFilter);
      if (res.document_id) {
        await handleSelectDoc(res.document_id);
      }
    } catch (err) {
      setDocError(err.message || 'Document upload failed.');
      // Always re-sync list in case proxy timed out after backend committed to Qdrant
      await loadList(categoryFilter).catch(() => {});
    } finally {
      setUploading(false);
    }
  };

  const handleSaveUpdate = async (e) => {
    e.preventDefault();
    if (!docDetail || !editContent.trim()) return;
    setSavingUpdate(true);
    setDocError('');
    setUploadNotice('');
    try {
      const urls = editSourceUrls
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean);
      const upd = await updateKnowledgeDocument(docDetail.document_id, {
        content: editContent,
        filename: editFilename.trim() || docDetail.filename,
        category: editCategory,
        sourceUrls: urls,
      });
      appendLiveEvent({
        type: 'document_update',
        document_id: upd.document_id,
        version: upd.version,
        message: upd.message,
      });
      setEditing(false);
      setUploadNotice(`Updated to version ${upd.version} (${upd.total_chunks} active chunks).`);
      await loadList(categoryFilter);
      await handleSelectDoc(docDetail.document_id);
    } catch (err) {
      setDocError(err.message || 'Failed to update document.');
    } finally {
      setSavingUpdate(false);
    }
  };

  const handleConfirmDelete = async () => {
    if (!deleteTarget) return;
    setDeleting(true);
    setDocError('');
    setUploadNotice('');
    try {
      await deleteKnowledgeDocument(deleteTarget.document_id);
      appendLiveEvent({
        type: 'document_delete',
        document_id: deleteTarget.document_id,
        filename: deleteTarget.filename,
        message: 'Document deleted from Flash RAG.',
      });
      if (selectedDocId === deleteTarget.document_id) {
        setSelectedDocId(null);
        setDocDetail(null);
      }
      setDeleteTarget(null);
      setUploadNotice(`Deleted "${deleteTarget.filename}" from Flash RAG.`);
      await loadList(categoryFilter);
    } catch (err) {
      setDocError(err.message || 'Failed to delete document.');
      setDeleteTarget(null);
    } finally {
      setDeleting(false);
    }
  };

  return (
    <div className="page-container">
      <div className="page-header">
        <div>
          <h2>Documents</h2>
          <p>
            Manage active stored documents in Flash RAG via gateway proxy (<code className="mono">/api/knowledge/documents</code>):
            upload, inspect metadata & chunks, create versioned updates, and delete.
          </p>
        </div>

        <div style={{ display: 'flex', gap: '8px' }}>
          <Button size="sm" onClick={() => loadList(categoryFilter)} disabled={documentsLoading}>
            <RefreshCw size={13} />
            <span>Refresh</span>
          </Button>
        </div>
      </div>

      {/* Upload Bar */}
      <Card style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <div className="section-heading">Upload Document (.pdf, .txt, .md — Max 25 MB)</div>
        <div style={{ display: 'flex', gap: '10px', flexWrap: 'wrap', alignItems: 'center' }}>
          <select
            className="ui-select"
            style={{ width: '170px' }}
            aria-label="Upload category"
            value={uploadCategory}
            onChange={(e) => setUploadCategory(e.target.value)}
            disabled={uploading}
          >
            {KNOWLEDGE_CATEGORIES.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>

          <input
            type="text"
            className="ui-input"
            style={{ flex: 1, minWidth: '220px' }}
            value={uploadSourceUrls}
            onChange={(e) => setUploadSourceUrls(e.target.value)}
            placeholder="Optional source URLs (comma-separated)"
            disabled={uploading}
          />

          <label
            className="ui-btn primary"
            style={{ cursor: uploading ? 'not-allowed' : 'pointer', opacity: uploading ? 0.55 : 1 }}
          >
            <Upload size={14} />
            <span>{uploading ? 'Uploading & Indexing...' : 'Select File to Upload'}</span>
            <input
              type="file"
              accept=".pdf,.txt,.md"
              onChange={handleFileUpload}
              disabled={uploading}
              style={{ display: 'none' }}
            />
          </label>
        </div>
      </Card>

      {(docError || uploadNotice) && (
        <Card
          elevated
          style={{
            padding: '10px 14px',
            borderColor: docError ? 'var(--status-err-border)' : 'var(--accent-border)',
            display: 'flex',
            alignItems: 'center',
            gap: '8px',
            fontSize: '0.82rem',
          }}
        >
          {docError ? <AlertCircle size={15} /> : <CheckCircle size={15} />}
          <span>{docError || uploadNotice}</span>
        </Card>
      )}

      {/* Master-Detail Documents Workspace */}
      <div className="grid-2" style={{ alignItems: 'start' }}>
        {/* Left: Inventory */}
        <Card style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
            <div className="section-heading">Active Documents ({filteredDocs.length})</div>
            <select
              className="ui-select"
              style={{ width: '160px', padding: '5px 8px', fontSize: '0.78rem' }}
              aria-label="Filter documents by category"
              value={categoryFilter}
              onChange={(e) => setCategoryFilter(e.target.value)}
            >
              <option value="">All Categories</option>
              {KNOWLEDGE_CATEGORIES.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </div>

          {documentsLoading && filteredDocs.length === 0 ? (
            <div style={{ fontSize: '0.82rem', color: 'var(--text-muted)' }}>Loading active documents...</div>
          ) : filteredDocs.length === 0 ? (
            <EmptyState
              icon={FileText}
              title="No active documents found"
              description="Upload a .pdf, .txt, or .md file above, or approve a research draft in Review."
            />
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
              {filteredDocs.map((doc) => {
                const selected = selectedDocId === doc.document_id;
                return (
                  <div
                    key={doc.document_id}
                    role="button"
                    tabIndex={0}
                    onClick={() => handleSelectDoc(doc.document_id)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        handleSelectDoc(doc.document_id);
                      }
                    }}
                    style={{
                      padding: '10px 12px',
                      borderRadius: 'var(--radius-md)',
                      border: `1px solid ${selected ? 'var(--accent-border)' : 'var(--border-subtle)'}`,
                      background: selected ? 'var(--accent-soft)' : 'var(--bg-elevated)',
                      cursor: 'pointer',
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      gap: '10px',
                    }}
                  >
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <div style={{ fontSize: '0.84rem', fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {doc.filename}
                      </div>
                      <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', marginTop: '4px' }}>
                        <Badge>{doc.category}</Badge>
                        <Badge className="mono">v{doc.version || 1}</Badge>
                        <Badge className="mono">active</Badge>
                        <Badge className="mono">{doc.total_chunks} chunks</Badge>
                      </div>
                    </div>
                    <Button
                      size="sm"
                      variant="ghost"
                      iconOnly
                      aria-label={`Delete ${doc.filename}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        setDeleteTarget(doc);
                      }}
                    >
                      <Trash2 size={14} />
                    </Button>
                  </div>
                );
              })}
            </div>
          )}
        </Card>

        {/* Right: Document Detail & Versioned Editor */}
        <Card style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
          <div className="section-heading">Document Detail</div>

          {detailLoading ? (
            <div style={{ fontSize: '0.82rem', color: 'var(--text-muted)' }}>Loading document details...</div>
          ) : !docDetail ? (
            <EmptyState
              icon={FileText}
              title="Select a document"
              description="Inspect metadata, version info, source URLs, active chunks, or publish a versioned update."
            />
          ) : editing ? (
            <form onSubmit={handleSaveUpdate} style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              <div className="grid-2">
                <div>
                  <label className="ui-label" htmlFor="doc-edit-fn">Filename</label>
                  <input
                    id="doc-edit-fn"
                    className="ui-input"
                    value={editFilename}
                    onChange={(e) => setEditFilename(e.target.value)}
                  />
                </div>
                <div>
                  <label className="ui-label" htmlFor="doc-edit-cat">Category</label>
                  <select
                    id="doc-edit-cat"
                    className="ui-select"
                    value={editCategory}
                    onChange={(e) => setEditCategory(e.target.value)}
                  >
                    {KNOWLEDGE_CATEGORIES.map((c) => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div>
                <label className="ui-label" htmlFor="doc-edit-urls">Source URLs (comma-separated)</label>
                <input
                  id="doc-edit-urls"
                  className="ui-input"
                  value={editSourceUrls}
                  onChange={(e) => setEditSourceUrls(e.target.value)}
                />
              </div>

              <div>
                <label className="ui-label" htmlFor="doc-edit-content">
                  Document Content (creates new version v{(docDetail.version || 1) + 1} cleanly in Qdrant)
                </label>
                <textarea
                  id="doc-edit-content"
                  className="ui-textarea mono"
                  rows={12}
                  value={editContent}
                  onChange={(e) => setEditContent(e.target.value)}
                  required
                />
              </div>

              <div style={{ display: 'flex', gap: '8px' }}>
                <Button type="submit" variant="primary" disabled={savingUpdate || !editContent.trim()}>
                  {savingUpdate ? 'Updating Version...' : `Publish v${(docDetail.version || 1) + 1}`}
                </Button>
                <Button type="button" variant="ghost" onClick={() => setEditing(false)} disabled={savingUpdate}>
                  Cancel
                </Button>
              </div>
            </form>
          ) : (
            <>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '10px', flexWrap: 'wrap' }}>
                <div>
                  <div style={{ fontSize: '1rem', fontWeight: 600 }}>{docDetail.filename}</div>
                  <div className="mono" style={{ fontSize: '0.7rem', color: 'var(--text-muted)', marginTop: '2px' }}>
                    ID: {docDetail.document_id}
                  </div>
                </div>
                <div style={{ display: 'flex', gap: '8px' }}>
                  <Button size="sm" onClick={() => setEditing(true)}>
                    <Edit3 size={13} />
                    <span>Edit / New Version</span>
                  </Button>
                  <Button size="sm" variant="danger" onClick={() => setDeleteTarget(docDetail)}>
                    <Trash2 size={13} />
                    <span>Delete</span>
                  </Button>
                </div>
              </div>

              <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
                <Badge variant="accent">{docDetail.category}</Badge>
                <Badge className="mono">v{docDetail.version || 1}</Badge>
                <Badge className="mono">scope: {docDetail.knowledge_scope}</Badge>
                <Badge className="mono">{docDetail.total_pages} pages</Badge>
                <Badge className="mono">{docDetail.total_chunks} chunks</Badge>
              </div>

              <div className="mono" style={{ fontSize: '0.71rem', color: 'var(--text-muted)', display: 'flex', flexDirection: 'column', gap: '2px' }}>
                <div>SHA-256: {docDetail.file_hash}</div>
                {docDetail.created_at && <div>Created: {docDetail.created_at}</div>}
                {docDetail.updated_at && <div>Updated: {docDetail.updated_at}</div>}
              </div>

              {Array.isArray(docDetail.source_urls) && docDetail.source_urls.length > 0 && (
                <div>
                  <div className="section-heading" style={{ marginBottom: '4px' }}>Source URLs</div>
                  <ul style={{ paddingLeft: '18px', fontSize: '0.78rem' }}>
                    {docDetail.source_urls.map((u) => (
                      <li key={u}>
                        <a href={u} target="_blank" rel="noreferrer">{u}</a>
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              <div>
                <div className="section-heading" style={{ marginBottom: '6px' }}>Indexed Content Preview</div>
                <pre
                  className="mono"
                  style={{
                    whiteSpace: 'pre-wrap',
                    fontSize: '0.76rem',
                    background: '#050505',
                    border: '1px solid var(--border-subtle)',
                    borderRadius: 'var(--radius-md)',
                    padding: '12px',
                    maxHeight: '280px',
                    overflowY: 'auto',
                    color: 'var(--text-primary)',
                  }}
                >
                  {docDetail.content}
                </pre>
              </div>
            </>
          )}
        </Card>
      </div>

      <ConfirmModal
        open={Boolean(deleteTarget)}
        title="Delete document from Personal Knowledge Base?"
        description={`This permanently removes "${deleteTarget?.filename}" (${deleteTarget?.document_id}) and all its indexed vectors from Qdrant.`}
        confirmLabel="Delete Document"
        busy={deleting}
        onCancel={() => setDeleteTarget(null)}
        onConfirm={handleConfirmDelete}
      />
    </div>
  );
}
