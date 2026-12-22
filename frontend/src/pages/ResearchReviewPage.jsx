import React, { useEffect, useState } from 'react';
import {
  AlertCircle,
  BookOpen,
  CheckCircle,
  CheckSquare,
  Edit3,
  Eye,
  FileText,
  RefreshCw,
  Save,
  Trash2,
} from 'lucide-react';
import { KNOWLEDGE_CATEGORIES } from '../api/knowledgeApi';
import {
  discardResearchDraft,
  editResearchDraft,
  getResearchDraft,
  reconcileResearchDraft,
  saveResearchDraft,
} from '../api/researchApi';
import { Badge } from '../components/ui/Badge';
import { Button } from '../components/ui/Button';
import { Card } from '../components/ui/Card';
import { EmptyState } from '../components/ui/EmptyState';
import { MarkdownView } from '../components/ui/MarkdownView';
import { ConfirmModal } from '../components/ui/Modal';
import { useAppState } from '../hooks/useAppState';

const EDITABLE_STATES = new Set([
  'GENERATED',
  'AWAITING_USER_REVIEW',
  'EDITED',
  'INGESTION_FAILED',
]);

const RECONCILABLE_STATES = new Set([
  'INGESTING',
  'INGESTION_UNKNOWN',
  'INGESTION_CONFLICT',
  'INGESTION_FAILED',
]);

export function ResearchReviewPage() {
  const {
    activeSessionId,
    drafts,
    draftsLoading,
    selectedDraft,
    setSelectedDraftId,
    refreshDrafts,
    discardDraftFromState,
    refreshDocuments,
    appendLiveEvent,
    setActivePage,
  } = useAppState();

  const [viewMode, setViewMode] = useState('rendered'); // 'rendered' | 'original' | 'edit'
  const [editTitle, setEditTitle] = useState('');
  const [editMarkdown, setEditMarkdown] = useState('');
  const [category, setCategory] = useState('research');
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [errorMsg, setErrorMsg] = useState('');
  const [confirmDiscardOpen, setConfirmDiscardOpen] = useState(false);

  useEffect(() => {
    if (!selectedDraft) {
      setEditTitle('');
      setEditMarkdown('');
      setCategory('research');
      return;
    }
    setEditTitle(selectedDraft.edited_title || selectedDraft.topic || '');
    setEditMarkdown(selectedDraft.rendered_markdown || selectedDraft.edited_markdown || '');
    setCategory(selectedDraft.category || 'research');
    setViewMode('rendered');
    setNotice('');
    setErrorMsg('');
  }, [selectedDraft?.draft_id]);

  const reloadDraft = async (draftId) => {
    const fresh = await getResearchDraft(draftId, activeSessionId).catch(() => null);
    if (fresh) {
      setEditTitle(fresh.edited_title || fresh.topic || '');
      setEditMarkdown(fresh.rendered_markdown || fresh.edited_markdown || '');
      setCategory(fresh.category || 'research');
    }
    await refreshDrafts(activeSessionId);
  };

  const handleSaveEdits = async () => {
    if (!selectedDraft || !activeSessionId) return;
    setBusy(true);
    setNotice('');
    setErrorMsg('');
    try {
      const updated = await editResearchDraft(selectedDraft.draft_id, {
        sessionId: activeSessionId,
        editedTitle: editTitle,
        editedMarkdown: editMarkdown,
        category,
      });
      setEditTitle(updated.edited_title || updated.topic);
      setEditMarkdown(updated.rendered_markdown || '');
      setCategory(updated.category || 'research');
      setViewMode('rendered');
      setNotice('Local draft edits saved. Content is NOT yet indexed into Flash RAG until you click Save to Knowledge Base.');
      await refreshDrafts(activeSessionId);
    } catch (err) {
      setErrorMsg(err.message || 'Failed to save draft edits.');
    } finally {
      setBusy(false);
    }
  };

  const handleApproveAndSave = async () => {
    if (!selectedDraft || !activeSessionId) return;
    setBusy(true);
    setNotice('');
    setErrorMsg('');
    try {
      const res = await saveResearchDraft(selectedDraft.draft_id, {
        sessionId: activeSessionId,
        category,
        editedTitle: editTitle || undefined,
      });
      const data = res.data || {};
      appendLiveEvent({
        type: 'phase4_save',
        status: data.status,
        draft_id: selectedDraft.draft_id,
        document_id: data.document_id,
        message: data.message || data.error || data.detail,
      });

      if (data.status === 'SAVED') {
        setNotice(
          `Saved to Personal Knowledge Base (Document ID: ${data.document_id}, v${data.version || 1}).`
        );
        await refreshDocuments().catch(() => {});
      } else {
        setErrorMsg(
          data.message || data.error || data.detail || `Ingestion returned HTTP ${res.httpStatus}`
        );
      }
      await reloadDraft(selectedDraft.draft_id);
    } catch (err) {
      setErrorMsg(err.message || 'Network error while dispatching knowledge ingestion.');
    } finally {
      setBusy(false);
    }
  };

  const handleReconcile = async () => {
    if (!selectedDraft || !activeSessionId) return;
    setBusy(true);
    setNotice('');
    setErrorMsg('');
    try {
      const res = await reconcileResearchDraft(selectedDraft.draft_id, {
        sessionId: activeSessionId,
      });
      const data = res.data || {};
      appendLiveEvent({
        type: 'phase4_reconcile',
        status: data.status,
        draft_id: selectedDraft.draft_id,
        document_id: data.document_id,
        message: data.message || data.error || data.detail,
      });
      if (data.status === 'SAVED') {
        setNotice(`Reconciled as SAVED (Document ID: ${data.document_id}).`);
        await refreshDocuments().catch(() => {});
      } else if (data.status === 'INGESTION_FAILED') {
        setNotice(data.message || 'Reconciliation confirmed no document was written. You may retry or discard.');
      } else {
        setErrorMsg(data.message || data.error || data.detail || `Reconcile status: ${data.status}`);
      }
      await reloadDraft(selectedDraft.draft_id);
    } catch (err) {
      setErrorMsg(err.message || 'Reconciliation request failed.');
    } finally {
      setBusy(false);
    }
  };

  const handleConfirmDiscard = async () => {
    if (!selectedDraft || !activeSessionId) return;
    const discardedId = selectedDraft.draft_id;
    setBusy(true);
    setNotice('');
    setErrorMsg('');
    try {
      await discardResearchDraft(discardedId, { sessionId: activeSessionId });
      discardDraftFromState(discardedId);
      appendLiveEvent({
        type: 'phase4_discard',
        status: 'DISCARDED',
        draft_id: discardedId,
        message: 'Draft discarded without Flash RAG ingestion.',
      });
      setConfirmDiscardOpen(false);
      setNotice('Draft discarded. Nothing was written to Flash RAG, and conversation history remains intact.');
      await refreshDrafts(activeSessionId);
    } catch (err) {
      setErrorMsg(err.message || 'Discard failed.');
      setConfirmDiscardOpen(false);
    } finally {
      setBusy(false);
    }
  };

  const status = selectedDraft?.status || '';
  const canEditOrSave = EDITABLE_STATES.has(status);
  const canReconcile = RECONCILABLE_STATES.has(status);

  return (
    <div className="page-container">
      <div className="page-header">
        <div>
          <h2>Research Review & Knowledge Approval</h2>
          <p>
            Explicit human gate before research enters Flash RAG. Edits preserve original source URLs and references;
            timeouts enter safe reconciliation without duplicate chunks.
          </p>
        </div>

        <Button size="sm" onClick={() => activeSessionId && refreshDrafts(activeSessionId)} disabled={draftsLoading}>
          <RefreshCw size={13} />
          <span>Refresh Drafts</span>
        </Button>
      </div>

      {drafts.length === 0 ? (
        <EmptyState
          icon={CheckSquare}
          title="No research drafts in this session"
          description="Run an external research query in Chat or Research to inspect and approve its draft here."
          action={
            <Button variant="primary" size="sm" onClick={() => setActivePage('research')}>
              Go to Research
            </Button>
          }
        />
      ) : (
        <>
          {/* Draft Selector Bar */}
          <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
            {drafts.map((d) => {
              const active = selectedDraft?.draft_id === d.draft_id;
              return (
                <button
                  key={d.draft_id}
                  type="button"
                  className={`ui-badge ${active ? 'solid' : ''}`}
                  style={{ cursor: 'pointer', padding: '5px 11px' }}
                  onClick={() => setSelectedDraftId(d.draft_id)}
                >
                  <span>{d.edited_title || d.topic}</span>
                  <span className="mono" style={{ opacity: 0.85 }}>{d.status}</span>
                </button>
              );
            })}
          </div>

          {selectedDraft && (
            <>
              {/* Lifecycle Status & Controls */}
              <Card style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '12px', flexWrap: 'wrap' }}>
                  <div>
                    <div style={{ fontSize: '1.02rem', fontWeight: 600 }}>
                      {selectedDraft.edited_title || selectedDraft.topic}
                    </div>
                    <div className="mono" style={{ fontSize: '0.72rem', color: 'var(--text-muted)', marginTop: '3px' }}>
                      Draft ID: {selectedDraft.draft_id}
                      {selectedDraft.target_document_id ? ` · Target Doc: ${selectedDraft.target_document_id}` : ''}
                    </div>
                  </div>
                  <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
                    <Badge variant="accent" className="mono">{selectedDraft.status}</Badge>
                    <Badge>{selectedDraft.category}</Badge>
                    {selectedDraft.saved_version && <Badge className="mono">v{selectedDraft.saved_version}</Badge>}
                  </div>
                </div>

                {/* Action Toolbar */}
                <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
                  <div style={{ minWidth: '170px' }}>
                    <select
                      className="ui-select"
                      aria-label="Knowledge Category"
                      value={category}
                      onChange={(e) => setCategory(e.target.value)}
                      disabled={!canEditOrSave || busy}
                    >
                      {KNOWLEDGE_CATEGORIES.map((c) => (
                        <option key={c} value={c}>
                          Category: {c}
                        </option>
                      ))}
                    </select>
                  </div>

                  {canEditOrSave && (
                    <>
                      <Button variant="primary" onClick={handleApproveAndSave} disabled={busy}>
                        <Save size={14} />
                        <span>{status === 'INGESTION_FAILED' ? 'Retry Save (Frozen Snapshot)' : 'Save to Knowledge Base'}</span>
                      </Button>

                      <Button
                        onClick={() => setViewMode((m) => (m === 'edit' ? 'rendered' : 'edit'))}
                        disabled={busy}
                      >
                        <Edit3 size={14} />
                        <span>{viewMode === 'edit' ? 'Cancel Edit' : 'Edit Report'}</span>
                      </Button>

                      <Button variant="danger" onClick={() => setConfirmDiscardOpen(true)} disabled={busy}>
                        <Trash2 size={14} />
                        <span>Discard</span>
                      </Button>
                    </>
                  )}

                  {canReconcile && (
                    <Button variant="primary" onClick={handleReconcile} disabled={busy}>
                      <RefreshCw size={14} />
                      <span>Reconcile Status</span>
                    </Button>
                  )}

                  {status === 'SAVED' && (
                    <>
                      <Button onClick={() => setActivePage('documents')}>
                        <FileText size={14} />
                        <span>View in Documents</span>
                      </Button>
                      <Button onClick={() => setActivePage('chat')}>
                        <BookOpen size={14} />
                        <span>Ask in Chat</span>
                      </Button>
                    </>
                  )}
                </div>

                {(notice || errorMsg || selectedDraft.ingestion_error || selectedDraft.error_message) && (
                  <Card
                    elevated
                    style={{
                      padding: '10px 12px',
                      borderColor: errorMsg || selectedDraft.ingestion_error ? 'var(--status-err-border)' : 'var(--accent-border)',
                      display: 'flex',
                      alignItems: 'center',
                      gap: '8px',
                      fontSize: '0.82rem',
                    }}
                  >
                    {errorMsg || selectedDraft.ingestion_error || selectedDraft.error_message ? (
                      <AlertCircle size={15} />
                    ) : (
                      <CheckCircle size={15} />
                    )}
                    <span>
                      {errorMsg || notice || selectedDraft.ingestion_error || selectedDraft.error_message}
                    </span>
                  </Card>
                )}

                {/* Frozen Snapshot / Ingestion Metadata */}
                {(selectedDraft.pending_snapshot_hash || selectedDraft.saved_document_id || selectedDraft.ingestion_started_at) && (
                  <div className="mono" style={{ fontSize: '0.72rem', color: 'var(--text-muted)', display: 'flex', gap: '14px', flexWrap: 'wrap' }}>
                    {selectedDraft.saved_document_id && <span>Saved Doc ID: {selectedDraft.saved_document_id}</span>}
                    {selectedDraft.pending_snapshot_hash && (
                      <span>Snapshot SHA-256: {selectedDraft.pending_snapshot_hash.slice(0, 16)}…</span>
                    )}
                    {selectedDraft.pending_filename && <span>Filename: {selectedDraft.pending_filename}</span>}
                  </div>
                )}
              </Card>

              {/* View Mode Toggle: Prepared Markdown vs Original Report vs Edit */}
              <div style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
                <Button
                  size="sm"
                  variant={viewMode === 'rendered' ? 'primary' : 'default'}
                  onClick={() => setViewMode('rendered')}
                >
                  <Eye size={13} />
                  <span>{selectedDraft.edited_markdown ? 'Edited Snapshot Preview' : 'Markdown Preview'}</span>
                </Button>
                <Button
                  size="sm"
                  variant={viewMode === 'original' ? 'primary' : 'default'}
                  onClick={() => setViewMode('original')}
                >
                  <FileText size={13} />
                  <span>Original Report & Metadata</span>
                </Button>
                {canEditOrSave && (
                  <Button
                    size="sm"
                    variant={viewMode === 'edit' ? 'primary' : 'default'}
                    onClick={() => setViewMode('edit')}
                  >
                    <Edit3 size={13} />
                    <span>Edit Markdown</span>
                  </Button>
                )}
              </div>

              {viewMode === 'edit' && canEditOrSave ? (
                <Card style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
                  <div>
                    <label className="ui-label" htmlFor="draft-edit-title">Document Title</label>
                    <input
                      id="draft-edit-title"
                      className="ui-input"
                      value={editTitle}
                      onChange={(e) => setEditTitle(e.target.value)}
                    />
                  </div>
                  <div>
                    <label className="ui-label" htmlFor="draft-edit-md">
                      Edited Markdown (original report, source URLs, and dates remain preserved by the backend)
                    </label>
                    <textarea
                      id="draft-edit-md"
                      className="ui-textarea mono"
                      rows={16}
                      value={editMarkdown}
                      onChange={(e) => setEditMarkdown(e.target.value)}
                    />
                  </div>
                  <div style={{ display: 'flex', gap: '8px' }}>
                    <Button variant="primary" onClick={handleSaveEdits} disabled={busy || !editMarkdown.trim()}>
                      Apply Local Edits
                    </Button>
                    <Button variant="ghost" onClick={() => setViewMode('rendered')} disabled={busy}>
                      Cancel
                    </Button>
                  </div>
                </Card>
              ) : viewMode === 'original' ? (
                <Card style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
                  <div className="section-heading">Original Research Output (Unmodified)</div>
                  {selectedDraft.report ? (
                    <>
                      <div style={{ fontSize: '0.96rem', fontWeight: 600 }}>{selectedDraft.report.topic}</div>
                      <p style={{ fontSize: '0.86rem' }}>{selectedDraft.report.executive_summary}</p>
                      {Array.isArray(selectedDraft.report.key_findings) && (
                        <ul style={{ paddingLeft: '18px', fontSize: '0.84rem', display: 'flex', flexDirection: 'column', gap: '6px' }}>
                          {selectedDraft.report.key_findings.map((kf, i) => (
                            <li key={i}>{kf.finding}</li>
                          ))}
                        </ul>
                      )}
                      {Array.isArray(selectedDraft.sources) && selectedDraft.sources.length > 0 && (
                        <div>
                          <div className="section-heading" style={{ marginBottom: '6px' }}>
                            Preserved Source Metadata ({selectedDraft.sources.length})
                          </div>
                          <ul style={{ paddingLeft: '18px', fontSize: '0.8rem', color: 'var(--text-secondary)' }}>
                            {selectedDraft.sources.map((s, idx) => (
                              <li key={s.url || idx}>
                                <a href={s.url} target="_blank" rel="noreferrer">{s.title || s.url}</a>
                                {' '}({s.published_date || 'Undated'})
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}
                    </>
                  ) : (
                    <div style={{ fontSize: '0.82rem', color: 'var(--text-muted)' }}>
                      No structured JSON report stored for this draft.
                    </div>
                  )}
                </Card>
              ) : (
                <Card>
                  <div className="section-heading" style={{ marginBottom: '10px' }}>
                    {selectedDraft.edited_markdown ? 'Edited Draft Snapshot (Distinguished from Original)' : 'Generated Markdown Preview'}
                  </div>
                  <MarkdownView content={selectedDraft.rendered_markdown || ''} />
                </Card>
              )}
            </>
          )}
        </>
      )}

      <ConfirmModal
        open={confirmDiscardOpen}
        title="Discard research draft?"
        description="Discarding marks this draft DISCARDED without writing any chunks to Flash RAG. Your conversation messages remain intact."
        confirmLabel="Discard Draft"
        busy={busy}
        onCancel={() => setConfirmDiscardOpen(false)}
        onConfirm={handleConfirmDiscard}
      />
    </div>
  );
}
