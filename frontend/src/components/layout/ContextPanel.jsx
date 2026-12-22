import React from 'react';
import { X } from 'lucide-react';
import { useAppState } from '../../hooks/useAppState';
import { Badge } from '../ui/Badge';
import { Button } from '../ui/Button';

export function ContextPanel() {
  const {
    setActivePage,
    uiPrefs,
    updateUiPref,
    activeSession,
    messages,
    drafts,
    selectedDraft,
    lastChatMeta,
    liveEvents,
  } = useAppState();

  if (!uiPrefs.contextPanelOpen) return null;

  const activeCitations = lastChatMeta.citations || [];
  const activeDocuments = lastChatMeta.activeDocuments || [];
  const workflowSteps = lastChatMeta.workflowSteps || [];
  const latestStep = workflowSteps.length > 0 ? workflowSteps[workflowSteps.length - 1] : null;

  return (
    <aside className="context-panel" aria-label="Context Panel">
      <div className="context-panel-head">
        <span>Context Inspector</span>
        <Button
          variant="ghost"
          size="sm"
          iconOnly
          onClick={() => updateUiPref('contextPanelOpen', false)}
          aria-label="Close context panel"
        >
          <X size={14} />
        </Button>
      </div>

      <div className="context-panel-body">
        <div>
          <div className="section-heading" style={{ marginBottom: '8px' }}>
            Active Session
          </div>
          {activeSession ? (
            <div className="ui-card" style={{ padding: '12px', display: 'flex', flexDirection: 'column', gap: '6px' }}>
              <div style={{ fontSize: '0.84rem', fontWeight: 500 }}>{activeSession.title}</div>
              <div className="mono" style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>
                {activeSession.id}
              </div>
              <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', marginTop: '4px' }}>
                <Badge>{messages.length} msgs</Badge>
                <Badge>{drafts.length} drafts</Badge>
              </div>
            </div>
          ) : (
            <div style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>No session selected.</div>
          )}
        </div>

        {(lastChatMeta.route || latestStep) && (
          <div>
            <div className="section-heading" style={{ marginBottom: '8px' }}>
              Orchestration Route
            </div>
            <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', alignItems: 'center' }}>
              {lastChatMeta.route && (
                <Badge variant="accent" className="mono">
                  {lastChatMeta.route}
                </Badge>
              )}
              {latestStep && (
                <Badge className="mono">
                  {latestStep.node}
                  {latestStep.stage ? `: ${latestStep.stage}` : ''}
                </Badge>
              )}
            </div>
          </div>
        )}

        <div>
          <div className="section-heading" style={{ marginBottom: '8px' }}>
            Active Documents ({activeDocuments.length})
          </div>
          {activeDocuments.length > 0 ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
              {activeDocuments.map((doc) => (
                <div key={doc.document_id || doc.filename} className="ui-card" style={{ padding: '8px 10px' }}>
                  <div style={{ fontSize: '0.78rem', fontWeight: 500 }}>{doc.filename || 'Document'}</div>
                  <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', marginTop: '4px' }}>
                    {doc.category && <Badge className="mono">{doc.category}</Badge>}
                    {doc.chunk_count != null && <Badge>{doc.chunk_count} chunks</Badge>}
                    {doc.version != null && <Badge className="mono">v{doc.version}</Badge>}
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div style={{ fontSize: '0.78rem', color: 'var(--text-muted)' }}>
              No documents attached to the current LLM context.
            </div>
          )}
        </div>

        <div>
          <div className="section-heading" style={{ marginBottom: '8px' }}>
            Retrieved Citations ({activeCitations?.length || 0})
          </div>
          {activeCitations && activeCitations.length > 0 ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
              {activeCitations.map((c, idx) => (
                <div key={c.chunk_id || idx} className="ui-card" style={{ padding: '10px 12px' }}>
                  <div style={{ fontSize: '0.78rem', fontWeight: 500, display: 'flex', justifyContent: 'space-between', gap: '6px' }}>
                    <span>{c.filename || 'Document'}</span>
                    {c.page_number != null && (
                      <span className="mono" style={{ fontSize: '0.68rem', color: 'var(--accent)', flexShrink: 0 }}>
                        p.{c.page_number}
                      </span>
                    )}
                  </div>
                  {c.section_header && (
                    <div style={{ fontSize: '0.72rem', color: 'var(--text-secondary)', marginTop: '2px' }}>
                      {c.section_header}
                    </div>
                  )}
                  {c.preview_text && (
                    <div
                      style={{
                        fontSize: '0.74rem',
                        color: 'var(--text-muted)',
                        marginTop: '4px',
                        display: '-webkit-box',
                        WebkitLineClamp: 3,
                        WebkitBoxOrient: 'vertical',
                        overflow: 'hidden',
                      }}
                    >
                      {c.preview_text}
                    </div>
                  )}
                </div>
              ))}
            </div>
          ) : (
            <div style={{ fontSize: '0.78rem', color: 'var(--text-muted)' }}>
              No personal knowledge citations in the current context.
            </div>
          )}
        </div>

        {selectedDraft && (
          <div>
            <div className="section-heading" style={{ marginBottom: '8px' }}>
              Current Session Draft
            </div>
            <div className="ui-card" style={{ padding: '12px', display: 'flex', flexDirection: 'column', gap: '8px' }}>
              <div style={{ fontSize: '0.82rem', fontWeight: 500 }}>
                {selectedDraft.edited_title || selectedDraft.topic}
              </div>
              <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
                <Badge variant="accent" className="mono">{selectedDraft.status}</Badge>
                <Badge>{selectedDraft.category}</Badge>
              </div>
              <Button size="sm" onClick={() => setActivePage('review')}>
                Open in Review
              </Button>
            </div>
          </div>
        )}

        <div>
          <div className="section-heading" style={{ marginBottom: '8px' }}>
            Live Events ({liveEvents.length})
          </div>
          {liveEvents.length === 0 ? (
            <div style={{ fontSize: '0.78rem', color: 'var(--text-muted)' }}>
              No runtime workflow events observed yet.
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
              {liveEvents.slice(0, 6).map((ev) => (
                <div
                  key={ev.id}
                  style={{
                    fontSize: '0.74rem',
                    padding: '6px 8px',
                    borderRadius: 'var(--radius-sm)',
                    background: 'var(--bg-elevated)',
                    border: '1px solid var(--border-subtle)',
                  }}
                >
                  <div className="mono" style={{ fontSize: '0.68rem', color: 'var(--accent)' }}>
                    {ev.type}
                    {ev.stage ? ` · ${ev.stage}` : ev.node ? ` · ${ev.node}` : ''}
                  </div>
                  {(ev.message || ev.route) && (
                    <div style={{ color: 'var(--text-secondary)', marginTop: '2px' }}>
                      {ev.message || ev.route}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </aside>
  );
}
