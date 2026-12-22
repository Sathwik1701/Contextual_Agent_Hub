import React, { useEffect, useRef, useState } from 'react';
import {
  AlertCircle,
  CheckSquare,
  FileText,
  Globe,
  Plus,
  RotateCcw,
  Send,
  Square,
} from 'lucide-react';
import { Badge } from '../components/ui/Badge';
import { Button } from '../components/ui/Button';
import { Card } from '../components/ui/Card';
import { EmptyState } from '../components/ui/EmptyState';
import { MarkdownView } from '../components/ui/MarkdownView';
import { useAppState } from '../hooks/useAppState';

function formatMessageTime(iso) {
  if (!iso) return '';
  const raw = String(iso).trim();
  const normalized = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(raw) ? raw : `${raw}Z`;
  const parsed = new Date(normalized);
  if (Number.isNaN(parsed.getTime())) return '';
  return parsed.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

function routeLabel(route) {
  if (!route) return null;
  if (route === 'PERSONAL_RAG' || route === 'RAG_PLUS_LLM') return 'Personal RAG';
  if (route === 'QUICK_WEB_SEARCH') return 'Quick Web Search';
  if (route === 'EXTERNAL_RESEARCH') return 'External Research';
  if (route === 'DIRECT_CONVERSATION' || route === 'DIRECT_LLM') return 'Direct Conversation';
  return route;
}

export function ChatPage() {
  const {
    activeSessionId,
    activeSession,
    sessionsLoading,
    sessionsError,
    refreshSessions,
    startNewSession,
    creatingSession,
    messages,
    messagesLoading,
    documents,
    lastChatMeta,
    chatTurnsBySession,
    sendChatTurn,
    abortChatTurn,
    setActivePage,
    uiPrefs,
  } = useAppState();

  const [inputText, setInputText] = useState('');
  const [selectedDocIds, setSelectedDocIds] = useState([]);
  const [showDocFilter, setShowDocFilter] = useState(false);

  const bottomRef = useRef(null);

  const activeTurn = (activeSessionId && chatTurnsBySession[activeSessionId]) || {};
  const sending = Boolean(activeTurn.sending);
  const streamingText = activeTurn.streamingText || '';
  const liveStage = activeTurn.liveStage || '';
  const pendingUserText = activeTurn.pendingUserText || '';
  const chatError = activeTurn.error || '';
  const lastFailedText = activeTurn.lastFailedText || '';
  const latestDraftLink = activeTurn.latestDraftLink || null;

  useEffect(() => {
    bottomRef.current?.scrollIntoView({
      behavior: streamingText || pendingUserText ? 'auto' : 'smooth',
    });
  }, [messages.length, streamingText, pendingUserText]);

  const toggleDocScope = (docId) => {
    setSelectedDocIds((prev) =>
      prev.includes(docId) ? prev.filter((id) => id !== docId) : [...prev, docId]
    );
  };

  const handleAbort = () => {
    abortChatTurn(activeSessionId);
  };

  const executeSend = (rawText) => {
    if (!activeSessionId || sending) return;
    sendChatTurn({
      sessionId: activeSessionId,
      text: rawText,
      documentIds: selectedDocIds,
    });
  };

  const handleSubmit = (e) => {
    e.preventDefault();
    const toSend = inputText;
    if (!toSend.trim()) return;
    setInputText('');
    executeSend(toSend);
  };

  const handleKeyDown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSubmit(e);
    }
  };

  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        height: '100%',
        maxWidth: '960px',
        margin: '0 auto',
        padding: '16px 24px',
        gap: '12px',
      }}
    >
      {/* Header Bar */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: '12px',
          flexWrap: 'wrap',
          paddingBottom: '10px',
          borderBottom: '1px solid var(--border-subtle)',
        }}
      >
        <div>
          <div style={{ fontSize: '0.98rem', fontWeight: 600 }}>
            {activeSession?.title || 'Conversation'}
          </div>
          <div style={{ fontSize: '0.76rem', color: 'var(--text-secondary)' }}>
            Unified LangGraph orchestration · {uiPrefs.chatStreamEnabled ? 'SSE streaming' : 'Standard REST'}
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
          <Button
            size="sm"
            onClick={() => setShowDocFilter((v) => !v)}
            title="Optionally restrict PERSONAL_RAG retrieval to selected documents"
          >
            <FileText size={13} />
            <span>
              {selectedDocIds.length > 0 ? `Scoped (${selectedDocIds.length})` : 'Scope Docs'}
            </span>
          </Button>
          <Button size="sm" onClick={() => startNewSession('New Chat')} disabled={creatingSession}>
            <Plus size={13} />
            <span>New Chat</span>
          </Button>
        </div>
      </div>

      {/* Optional Document Scope Filter */}
      {showDocFilter && (
        <Card style={{ padding: '12px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' }}>
            <span style={{ fontSize: '0.78rem', fontWeight: 500 }}>
              Restrict Personal RAG retrieval to specific documents (sent as <code className="mono">document_ids</code>)
            </span>
            {selectedDocIds.length > 0 && (
              <Button size="sm" variant="ghost" onClick={() => setSelectedDocIds([])}>
                Clear
              </Button>
            )}
          </div>
          {documents.length === 0 ? (
            <div style={{ fontSize: '0.76rem', color: 'var(--text-muted)' }}>
              No documents indexed in Flash RAG yet.
            </div>
          ) : (
            <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
              {documents.map((doc) => {
                const selected = selectedDocIds.includes(doc.document_id);
                return (
                  <button
                    key={doc.document_id}
                    type="button"
                    className={`ui-badge ${selected ? 'solid' : ''}`}
                    style={{ cursor: 'pointer' }}
                    onClick={() => toggleDocScope(doc.document_id)}
                  >
                    {doc.filename} ({doc.category})
                  </button>
                );
              })}
            </div>
          )}
        </Card>
      )}

      {/* Session Bootstrap Failure Recovery */}
      {sessionsError && !activeSessionId && (
        <Card
          style={{
            padding: '12px 14px',
            borderColor: 'var(--status-err-border)',
            background: 'var(--status-err-bg)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '10px',
            flexWrap: 'wrap',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: '0.82rem' }}>
            <AlertCircle size={15} />
            <span>{sessionsError}</span>
          </div>
          <Button
            size="sm"
            onClick={() => refreshSessions()}
            disabled={sessionsLoading}
          >
            <RotateCcw size={13} />
            <span>{sessionsLoading ? 'Retrying...' : 'Retry'}</span>
          </Button>
        </Card>
      )}

      {/* Warnings / Errors */}
      {(chatError || lastChatMeta.ragUnavailable) && (
        <Card
          style={{
            padding: '10px 14px',
            borderColor: 'var(--status-err-border)',
            background: 'var(--status-err-bg)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '10px',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: '0.82rem' }}>
            <AlertCircle size={15} />
            <span>{chatError || lastChatMeta.ragError}</span>
          </div>
          {lastFailedText && (
            <Button
              size="sm"
              onClick={() => executeSend(lastFailedText)}
              disabled={sending}
            >
              <RotateCcw size={13} />
              <span>Retry</span>
            </Button>
          )}
        </Card>
      )}

      {/* Message History */}
      <div
        style={{
          flex: 1,
          minHeight: 0,
          overflowY: 'auto',
          display: 'flex',
          flexDirection: 'column',
          gap: '12px',
          paddingRight: '4px',
        }}
      >
        {messagesLoading && messages.length === 0 ? (
          <div style={{ fontSize: '0.82rem', color: 'var(--text-muted)', padding: '16px 0' }}>
            Loading conversation history...
          </div>
        ) : messages.length === 0 && !pendingUserText ? (
          <EmptyState
            icon={Send}
            title="Start a conversation"
            description="Ask a general question, query your personal knowledge documents, or request structured external research."
          />
        ) : (
          messages.map((m) => {
            const isUser = m.role === 'user';
            const badgeText = routeLabel(m.intent_used);
            return (
              <div
                key={m.id}
                style={{
                  display: 'flex',
                  flexDirection: 'column',
                  alignItems: isUser ? 'flex-end' : 'flex-start',
                  flexShrink: 0,
                }}
              >
                <div
                  style={{
                    maxWidth: '86%',
                    background: isUser ? 'var(--bg-elevated)' : 'var(--bg-secondary)',
                    border: `1px solid ${isUser ? 'var(--border-strong)' : 'var(--border-subtle)'}`,
                    borderRadius: 'var(--radius-lg)',
                    padding: '12px 15px',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '8px',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                    <span
                      style={{
                        fontSize: '0.7rem',
                        fontWeight: 600,
                        letterSpacing: '0.05em',
                        textTransform: 'uppercase',
                        color: isUser ? 'var(--accent)' : 'var(--text-secondary)',
                      }}
                    >
                      {isUser ? 'You' : 'Contextual Agent Hub'}
                    </span>
                    {!isUser && badgeText && <Badge className="mono">{badgeText}</Badge>}
                    {m.created_at && (
                      <span style={{ fontSize: '0.68rem', color: 'var(--text-muted)' }}>
                        {formatMessageTime(m.created_at)}
                      </span>
                    )}
                  </div>
                  {isUser ? (
                    <div style={{ fontSize: '0.88rem', whiteSpace: 'pre-wrap' }}>{m.content}</div>
                  ) : (
                    <MarkdownView content={m.content} />
                  )}
                </div>
              </div>
            );
          })
        )}

        {/* Active Turn Streaming Bubble */}
        {pendingUserText && (
          <>
            <div style={{ display: 'flex', justifyContent: 'flex-end', flexShrink: 0 }}>
              <div
                style={{
                  maxWidth: '86%',
                  background: 'var(--bg-elevated)',
                  border: '1px solid var(--border-strong)',
                  borderRadius: 'var(--radius-lg)',
                  padding: '12px 15px',
                }}
              >
                <div style={{ fontSize: '0.7rem', fontWeight: 600, color: 'var(--accent)', marginBottom: '4px' }}>
                  YOU
                </div>
                <div style={{ fontSize: '0.88rem', whiteSpace: 'pre-wrap' }}>{pendingUserText}</div>
              </div>
            </div>

            <div style={{ display: 'flex', justifyContent: 'flex-start', flexShrink: 0 }}>
              <div
                style={{
                  maxWidth: '86%',
                  background: 'var(--bg-secondary)',
                  border: '1px solid var(--accent-border)',
                  borderRadius: 'var(--radius-lg)',
                  padding: '12px 15px',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: '8px',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <span className="dot pulse" />
                  <span className="mono" style={{ fontSize: '0.74rem', color: 'var(--accent)' }}>
                    {liveStage || 'Processing...'}
                  </span>
                </div>
                {streamingText && <MarkdownView content={streamingText} />}
              </div>
            </div>
          </>
        )}

        {/* Latest Turn Citations & Draft Link */}
        {!sending && (lastChatMeta.citations?.length > 0 || latestDraftLink) && (
          <Card
            style={{
              padding: '12px 14px',
              display: 'flex',
              flexDirection: 'column',
              gap: '12px',
              flexShrink: 0,
              minWidth: 0,
              width: '100%',
            }}
          >
            {lastChatMeta.citations?.length > 0 && (
              <div style={{ minWidth: 0, width: '100%' }}>
                <div className="section-heading" style={{ marginBottom: '8px' }}>
                  Citations Used
                </div>
                <div
                  style={{
                    display: 'flex',
                    gap: '6px',
                    flexWrap: 'wrap',
                    minWidth: 0,
                    width: '100%',
                  }}
                >
                  {lastChatMeta.citations.map((c, idx) => {
                    const label = `${c.filename || 'Document'}${c.section_header ? ` · ${c.section_header}` : ''}`;
                    return (
                      <Badge
                        key={c.chunk_id || idx}
                        variant="accent"
                        className="citation-chip"
                        title={label}
                      >
                        <FileText size={11} style={{ flexShrink: 0 }} />
                        <span
                          style={{
                            minWidth: 0,
                            whiteSpace: 'normal',
                            wordBreak: 'break-word',
                            overflowWrap: 'anywhere',
                          }}
                        >
                          {label}
                        </span>
                      </Badge>
                    );
                  })}
                </div>
              </div>
            )}

            {latestDraftLink && (
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: '10px',
                  flexWrap: 'wrap',
                  minWidth: 0,
                  width: '100%',
                }}
              >
                <span
                  style={{
                    fontSize: '0.8rem',
                    color: 'var(--text-secondary)',
                    flex: '1 1 220px',
                    minWidth: 0,
                    lineHeight: 1.4,
                  }}
                >
                  External research generated a draft awaiting human approval.
                </span>
                <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', flexShrink: 0 }}>
                  <Button
                    size="sm"
                    onClick={() => setActivePage('research')}
                    style={{ flexShrink: 0 }}
                  >
                    <Globe size={13} />
                    <span>View Report</span>
                  </Button>
                  <Button
                    size="sm"
                    variant="primary"
                    onClick={() => setActivePage('review')}
                    style={{ flexShrink: 0 }}
                  >
                    <CheckSquare size={13} />
                    <span>Review & Approve</span>
                  </Button>
                </div>
              </div>
            )}
          </Card>
        )}

        <div ref={bottomRef} />
      </div>

      {/* Composer */}
      <form
        onSubmit={handleSubmit}
        style={{
          background: 'var(--bg-secondary)',
          border: '1px solid var(--border-subtle)',
          borderRadius: 'var(--radius-lg)',
          padding: '10px 12px',
          display: 'flex',
          flexDirection: 'column',
          gap: '8px',
          flexShrink: 0,
        }}
      >
        <textarea
          className="ui-textarea"
          rows={2}
          value={inputText}
          onChange={(e) => setInputText(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder="Ask anything, query your personal knowledge base, or start a research task... (Enter to send, Shift+Enter for newline)"
          disabled={!activeSessionId || sending}
          style={{
            border: 'none',
            background: 'transparent',
            padding: '4px',
            resize: 'none',
          }}
        />
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px', flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', gap: '6px' }}>
            <Button type="button" size="sm" variant="ghost" onClick={() => setActivePage('research')}>
              <Globe size={13} />
              <span>Research Workspace</span>
            </Button>
          </div>

          <div style={{ display: 'flex', gap: '8px' }}>
            {sending && (
              <Button type="button" size="sm" onClick={handleAbort}>
                <Square size={12} />
                <span>Stop</span>
              </Button>
            )}
            <Button
              type="submit"
              size="sm"
              variant="primary"
              disabled={!activeSessionId || sending || !inputText.trim()}
            >
              <Send size={13} />
              <span>{sending ? 'Running...' : 'Send'}</span>
            </Button>
          </div>
        </div>
      </form>
    </div>
  );
}
