import React, { useState } from 'react';
import {
  AlertCircle,
  CheckSquare,
  ChevronLeft,
  ChevronRight,
  FileText,
  Globe,
  MessageSquare,
  Plus,
  RotateCcw,
  Trash2,
  X,
} from 'lucide-react';
import { NAV_PAGES, useAppState } from '../../hooks/useAppState';
import { ConfirmModal } from '../ui/Modal';

const NAV_ICONS = {
  chat: MessageSquare,
  research: Globe,
  review: CheckSquare,
  documents: FileText,
};

function formatSessionDate(iso) {
  if (!iso) return '';
  const raw = String(iso).trim();
  if (!raw) return '';
  const isoLike = /^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}/.test(raw) ? raw.replace(/\s+/, 'T') : raw;
  const normalized = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(isoLike) ? isoLike : `${isoLike}Z`;
  const parsed = new Date(normalized);
  if (Number.isNaN(parsed.getTime())) return '';
  return parsed.toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export function Sidebar() {
  const {
    activePage,
    setActivePage,
    uiPrefs,
    updateUiPref,
    mobileNavOpen,
    setMobileNavOpen,
    sessions,
    sessionsLoading,
    sessionsError,
    refreshSessions,
    creatingSession,
    activeSessionId,
    setActiveSessionId,
    startNewSession,
    removeSession,
  } = useAppState();

  const [deleteTarget, setDeleteTarget] = useState(null);
  const [deleting, setDeleting] = useState(false);
  const collapsed = uiPrefs.sidebarCollapsed && !mobileNavOpen;

  const handleConfirmDelete = async () => {
    if (!deleteTarget) return;
    setDeleting(true);
    try {
      await removeSession(deleteTarget.id);
      setDeleteTarget(null);
    } finally {
      setDeleting(false);
    }
  };

  return (
    <>
      <aside
        className={`sidebar ${collapsed ? 'collapsed' : ''} ${mobileNavOpen ? 'mobile-open' : ''}`}
        aria-label="Primary Navigation"
      >
        <div className="sidebar-header">
          <div className="brand-mark">
            <div className="brand-glyph" aria-hidden="true">
              <span style={{ fontSize: '0.72rem', fontWeight: 700, letterSpacing: '0.02em' }}>OS</span>
            </div>
            {!collapsed && (
              <div style={{ minWidth: 0 }}>
                <div className="brand-title">CONTEXTUAL AGENT HUB</div>
                <div className="brand-sub">Unified Workspace</div>
              </div>
            )}
          </div>

          {mobileNavOpen ? (
            <button
              type="button"
              className="ui-btn ghost icon-only sm"
              onClick={() => setMobileNavOpen(false)}
              aria-label="Close navigation"
            >
              <X size={16} />
            </button>
          ) : (
            <button
              type="button"
              className="ui-btn ghost icon-only sm"
              onClick={() => updateUiPref('sidebarCollapsed', !uiPrefs.sidebarCollapsed)}
              title={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
              aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
            >
              {collapsed ? <ChevronRight size={15} /> : <ChevronLeft size={15} />}
            </button>
          )}
        </div>

        <nav className="sidebar-nav">
          {NAV_PAGES.map((item) => {
            const Icon = NAV_ICONS[item.id] || MessageSquare;
            const isActive = activePage === item.id;
            return (
              <button
                key={item.id}
                type="button"
                className={`nav-item ${isActive ? 'active' : ''}`}
                onClick={() => setActivePage(item.id)}
                title={collapsed ? `${item.num} ${item.label}` : undefined}
              >
                <Icon size={16} style={{ flexShrink: 0 }} />
                {!collapsed && (
                  <>
                    <span style={{ flex: 1 }}>{item.label}</span>
                    <span
                      className="mono"
                      style={{ fontSize: '0.66rem', color: isActive ? 'var(--accent)' : 'var(--text-muted)' }}
                    >
                      {item.num}
                    </span>
                  </>
                )}
              </button>
            );
          })}
        </nav>

        {!collapsed && (
          <div className="sidebar-sessions">
            <div className="sidebar-section-head">
              <span>Recent Sessions</span>
              <button
                type="button"
                className="ui-btn ghost sm"
                onClick={() => startNewSession('New Session')}
                disabled={creatingSession}
                title="Start new conversation"
                style={{ padding: '2px 6px' }}
              >
                <Plus size={13} />
                <span>New</span>
              </button>
            </div>

            <div className="sessions-scroll">
              {sessionsLoading && sessions.length === 0 ? (
                <div style={{ padding: '8px', fontSize: '0.78rem', color: 'var(--text-muted)' }}>
                  Loading sessions...
                </div>
              ) : sessionsError && sessions.length === 0 ? (
                <div
                  style={{
                    margin: '6px 4px',
                    padding: '10px',
                    borderRadius: 'var(--radius-md)',
                    border: '1px solid var(--status-err-border)',
                    background: 'var(--status-err-bg)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '8px',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'flex-start', gap: '6px', fontSize: '0.76rem', color: 'var(--text-primary)' }}>
                    <AlertCircle size={14} style={{ flexShrink: 0, marginTop: '1px' }} />
                    <span>{sessionsError}</span>
                  </div>
                  <button
                    type="button"
                    className="ui-btn sm"
                    onClick={() => refreshSessions()}
                    disabled={sessionsLoading}
                    style={{ alignSelf: 'flex-start' }}
                  >
                    <RotateCcw size={12} />
                    <span>{sessionsLoading ? 'Retrying...' : 'Retry'}</span>
                  </button>
                </div>
              ) : sessions.length === 0 ? (
                <div style={{ padding: '8px', fontSize: '0.78rem', color: 'var(--text-muted)' }}>
                  No persisted sessions yet.
                </div>
              ) : (
                sessions.map((s) => {
                  const isCurrent = s.id === activeSessionId;
                  return (
                    <div
                      key={s.id}
                      className={`session-row ${isCurrent ? 'active' : ''}`}
                      onClick={() => setActiveSessionId(s.id)}
                      role="button"
                      tabIndex={0}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault();
                          setActiveSessionId(s.id);
                        }
                      }}
                    >
                      <div style={{ minWidth: 0, flex: 1 }}>
                        <div className="session-row-title">{s.title || s.id.slice(0, 8)}</div>
                        <div className="session-row-meta">
                          {formatSessionDate(s.created_at)}
                        </div>
                      </div>
                      <button
                        type="button"
                        className="ui-btn ghost icon-only sm"
                        onClick={(e) => {
                          e.stopPropagation();
                          setDeleteTarget(s);
                        }}
                        title="Delete session"
                        aria-label={`Delete session ${s.title || s.id}`}
                        style={{ padding: '4px', opacity: 0.7 }}
                      >
                        <Trash2 size={13} />
                      </button>
                    </div>
                  );
                })
              )}
            </div>
          </div>
        )}
      </aside>

      <ConfirmModal
        open={Boolean(deleteTarget)}
        title="Delete session?"
        description={`This permanently removes "${deleteTarget?.title || deleteTarget?.id}" and its persisted conversation messages and research drafts. Saved documents in Flash RAG are not affected.`}
        confirmLabel="Delete Session"
        busy={deleting}
        onCancel={() => setDeleteTarget(null)}
        onConfirm={handleConfirmDelete}
      />
    </>
  );
}
