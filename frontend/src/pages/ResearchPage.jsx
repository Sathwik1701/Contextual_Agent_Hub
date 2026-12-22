import React, { useMemo, useState } from 'react';
import {
  AlertCircle,
  CheckSquare,
  ExternalLink,
  Globe,
  Search,
  Square,
} from 'lucide-react';
import { Badge } from '../components/ui/Badge';
import { Button } from '../components/ui/Button';
import { Card } from '../components/ui/Card';
import { EmptyState } from '../components/ui/EmptyState';
import { MarkdownView } from '../components/ui/MarkdownView';
import { useAppState } from '../hooks/useAppState';

const PIPELINE_STAGES = [
  { key: 'planning', label: '1. Research Planning' },
  { key: 'searching', label: '2. External Search' },
  { key: 'extracting', label: '3. Source Extraction' },
  { key: 'evaluating', label: '4. Source Evaluation' },
  { key: 'synthesizing', label: '5. Report Synthesis' },
];

function stageIndex(stage) {
  if (!stage) return -1;
  if (stage === 'preparing_report') return 4;
  return PIPELINE_STAGES.findIndex((s) => s.key === stage);
}

export function ResearchPage() {
  const {
    activeSessionId,
    drafts,
    selectedDraft,
    setSelectedDraftId,
    liveResearchState,
    chatTurnsBySession,
    sendChatTurn,
    abortChatTurn,
    setActivePage,
  } = useAppState();

  const [topicInput, setTopicInput] = useState('');

  const activeTurn = (activeSessionId && chatTurnsBySession[activeSessionId]) || {};
  const isTurnSending = Boolean(activeTurn.sending);
  const scopedResearch =
    !liveResearchState.sessionId || liveResearchState.sessionId === activeSessionId
      ? liveResearchState
      : {
          sessionId: activeSessionId,
          running: false,
          submittedTopic: '',
          actualRoute: null,
          researchTriggered: null,
          stage: '',
          message: '',
          completedQueries: 0,
          totalQueries: 0,
          error: '',
          report: null,
          draftId: null,
          nonResearchReply: '',
        };
  const isRunning = Boolean(scopedResearch.running || isTurnSending);
  const nonResearchReply = scopedResearch.nonResearchReply || '';

  const activeReport = selectedDraft?.report || scopedResearch.report || null;
  const adaptiveMarkdown =
    typeof activeReport?.adaptive_markdown === 'string'
      ? activeReport.adaptive_markdown.trim()
      : '';
  const currentStageIdx = stageIndex(scopedResearch.stage);

  const refNumberByUrl = useMemo(() => {
    const map = new Map();
    const refs = Array.isArray(activeReport?.references) ? activeReport.references : [];
    for (const r of refs) {
      if (r?.url && r?.id != null) {
        map.set(r.url, r.id);
      }
    }
    return map;
  }, [activeReport]);

  const formatCiteTags = (urls) => {
    if (!Array.isArray(urls) || urls.length === 0) return '';
    const nums = urls
      .map((u) => refNumberByUrl.get(u))
      .filter((n) => n != null);
    if (nums.length === 0) return '';
    return Array.from(new Set(nums))
      .sort((a, b) => a - b)
      .map((n) => `[${n}]`)
      .join(' ');
  };

  const mergedSources = useMemo(() => {
    const byUrl = new Map();
    const rawSources = Array.isArray(selectedDraft?.sources) ? selectedDraft.sources : [];
    for (const s of rawSources) {
      if (s?.url) byUrl.set(s.url, { ...s });
    }
    const refs = Array.isArray(activeReport?.references) ? activeReport.references : [];
    for (const r of refs) {
      if (!r?.url) continue;
      const existing = byUrl.get(r.url) || {};
      byUrl.set(r.url, { ...r, ...existing });
    }
    return Array.from(byUrl.values());
  }, [selectedDraft, activeReport]);

  const handleStop = () => {
    abortChatTurn(activeSessionId);
  };

  const handleRunResearch = (e) => {
    e.preventDefault();
    const trimmed = topicInput.trim();
    if (!trimmed || !activeSessionId || isRunning) return;
    sendChatTurn({
      sessionId: activeSessionId,
      text: trimmed,
      channel: 'research',
    });
  };

  return (
    <div className="page-container">
      <div className="page-header">
        <div>
          <h2>External Research</h2>
          <p>
            Submits queries through the unified LangGraph orchestrator (<code className="mono">/api/chat/message</code>).
            No automatic writes occur to your Personal Knowledge Base.
          </p>
        </div>

        {selectedDraft && (
          <Button variant="primary" size="sm" onClick={() => setActivePage('review')}>
            <CheckSquare size={14} />
            <span>Open Draft in Review</span>
          </Button>
        )}
      </div>

      {/* Prompt Input & Honest Routing Notice */}
      <Card style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <form onSubmit={handleRunResearch} style={{ display: 'flex', gap: '10px', flexWrap: 'wrap' }}>
          <input
            type="text"
            className="ui-input"
            style={{ flex: 1, minWidth: '240px' }}
            value={topicInput}
            onChange={(e) => setTopicInput(e.target.value)}
            placeholder="Enter a research topic (e.g., 'Research Qdrant vs pgvector trade-offs for hybrid search')"
            disabled={!activeSessionId || isRunning}
          />
          {isRunning && (
            <Button type="button" onClick={handleStop}>
              <Square size={13} />
              <span>Stop</span>
            </Button>
          )}
          <Button
            type="submit"
            variant="primary"
            disabled={!activeSessionId || isRunning || !topicInput.trim()}
          >
            <Search size={14} />
            <span>{isRunning ? 'Executing...' : 'Submit Research Query'}</span>
          </Button>
        </form>

        <div style={{ fontSize: '0.76rem', color: 'var(--text-muted)' }}>
          Note: There is no dedicated Force Research endpoint. LangGraph classifies each prompt dynamically—external search only runs when routed to <code className="mono">EXTERNAL_RESEARCH</code>.
        </div>
      </Card>

      {/* Honest Execution & Routing Outcome Card */}
      {scopedResearch.submittedTopic && (
        <Card style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <div className="section-heading">Execution & Classification Outcome</div>
          <div className="grid-cards">
            <div className="ui-card elevated" style={{ padding: '10px 12px' }}>
              <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>Request Submitted</div>
              <div style={{ fontSize: '0.84rem', fontWeight: 500, marginTop: '3px' }}>
                {scopedResearch.submittedTopic}
              </div>
            </div>
            <div className="ui-card elevated" style={{ padding: '10px 12px' }}>
              <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>Actual Route Returned</div>
              <div className="mono" style={{ fontSize: '0.84rem', marginTop: '3px', color: 'var(--accent)' }}>
                {scopedResearch.actualRoute || 'Classifying...'}
              </div>
            </div>
            <div className="ui-card elevated" style={{ padding: '10px 12px' }}>
              <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>External Research</div>
              <div style={{ fontSize: '0.84rem', marginTop: '3px' }}>
                {scopedResearch.researchTriggered === null
                  ? 'Pending classification'
                  : scopedResearch.researchTriggered
                  ? 'Triggered'
                  : 'Not Triggered'}
              </div>
            </div>
            <div className="ui-card elevated" style={{ padding: '10px 12px' }}>
              <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>Report Status</div>
              <div style={{ fontSize: '0.84rem', marginTop: '3px' }}>
                {scopedResearch.report
                  ? 'Generated (Review Required)'
                  : scopedResearch.running
                  ? 'In Progress'
                  : 'Not Generated'}
              </div>
            </div>
          </div>

          {scopedResearch.error && (
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: '0.82rem', color: 'var(--text-primary)' }}>
              <AlertCircle size={15} />
              <span>{scopedResearch.error}</span>
            </div>
          )}

          {nonResearchReply && scopedResearch.researchTriggered === false && (
            <Card elevated style={{ padding: '12px' }}>
              <div className="section-heading" style={{ marginBottom: '6px' }}>
                Non-Research Response ({scopedResearch.actualRoute})
              </div>
              <div style={{ fontSize: '0.84rem', color: 'var(--text-secondary)' }}>{nonResearchReply}</div>
            </Card>
          )}
        </Card>
      )}

      {/* 5-Stage Research Progress Pipeline */}
      {(scopedResearch.running || scopedResearch.researchTriggered) && (
        <Card style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
            <div className="section-heading">Research Pipeline Stages</div>
            {scopedResearch.message && (
              <span className="mono" style={{ fontSize: '0.74rem', color: 'var(--accent)' }}>
                {scopedResearch.message}
              </span>
            )}
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '8px' }}>
            {PIPELINE_STAGES.map((st, idx) => {
              const completed =
                Boolean(scopedResearch.report) ||
                (currentStageIdx > idx && scopedResearch.stage !== 'rate_limited');
              const current = scopedResearch.running && currentStageIdx === idx;
              return (
                <div
                  key={st.key}
                  style={{
                    padding: '10px 12px',
                    borderRadius: 'var(--radius-md)',
                    border: `1px solid ${current || completed ? 'var(--accent-border)' : 'var(--border-subtle)'}`,
                    background: current ? 'var(--accent-soft)' : 'var(--bg-elevated)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '4px',
                  }}
                >
                  <div style={{ fontSize: '0.78rem', fontWeight: 500, color: completed || current ? 'var(--text-primary)' : 'var(--text-muted)' }}>
                    {st.label}
                  </div>
                  <div className="mono" style={{ fontSize: '0.68rem', color: completed || current ? 'var(--accent)' : 'var(--text-muted)' }}>
                    {completed ? 'Reported complete' : current ? 'Active...' : 'Waiting'}
                  </div>
                </div>
              );
            })}
          </div>
        </Card>
      )}

      {/* Persisted Session Draft Switcher */}
      {drafts.length > 0 && (
        <div style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
          <span className="section-heading">Session Research Reports:</span>
          {drafts.map((d) => {
            const active = selectedDraft?.draft_id === d.draft_id;
            return (
              <button
                key={d.draft_id}
                type="button"
                className={`ui-badge ${active ? 'solid' : ''}`}
                style={{ cursor: 'pointer' }}
                onClick={() => setSelectedDraftId(d.draft_id)}
              >
                <span>{d.edited_title || d.topic}</span>
                <span className="mono" style={{ opacity: 0.8 }}>({d.status})</span>
              </button>
            );
          })}
        </div>
      )}

      {/* Research Report + Untrusted Sources */}
      {activeReport ? (
        <div className="grid-2" style={{ alignItems: 'start' }}>
          <Card style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '10px', flexWrap: 'wrap' }}>
              <div>
                <h3 style={{ fontSize: '1.05rem', fontWeight: 600 }}>{activeReport.topic}</h3>
                <div style={{ fontSize: '0.74rem', color: 'var(--text-muted)', marginTop: '2px' }}>
                  Domain: {activeReport.domain} · Generated: {activeReport.generated_at}
                </div>
              </div>
              {selectedDraft && <Badge variant="accent" className="mono">{selectedDraft.status}</Badge>}
            </div>

            {Array.isArray(activeReport.warnings) && activeReport.warnings.length > 0 && (
              <Card elevated style={{ padding: '10px 12px' }}>
                <div className="section-heading" style={{ marginBottom: '4px' }}>Warnings</div>
                <ul style={{ paddingLeft: '18px', fontSize: '0.8rem', color: 'var(--text-secondary)' }}>
                  {activeReport.warnings.map((w, idx) => (
                    <li key={idx}>{w}</li>
                  ))}
                </ul>
              </Card>
            )}

            {activeReport.executive_summary && (
              <div>
                <div className="section-heading" style={{ marginBottom: '6px' }}>Executive Summary</div>
                <p style={{ fontSize: '0.86rem', color: 'var(--text-primary)' }}>
                  {activeReport.executive_summary}
                </p>
              </div>
            )}

            {adaptiveMarkdown ? (
              <MarkdownView content={adaptiveMarkdown} />
            ) : (
              <>
                {Array.isArray(activeReport.key_findings) && activeReport.key_findings.length > 0 && (
                  <div>
                    <div className="section-heading" style={{ marginBottom: '6px' }}>Core Findings</div>
                    <ul style={{ paddingLeft: '18px', display: 'flex', flexDirection: 'column', gap: '8px', fontSize: '0.84rem' }}>
                      {activeReport.key_findings.map((kf, idx) => {
                        const cites = formatCiteTags(kf.supporting_urls);
                        return (
                          <li key={idx}>
                            <div>
                              {kf.finding}{' '}
                              {cites && (
                                <span className="mono" style={{ fontSize: '0.74rem', color: 'var(--accent)' }}>
                                  {cites}
                                </span>
                              )}
                            </div>
                            <div className="mono" style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>
                              basis: {kf.evidence_basis} · recency: {kf.recency}
                            </div>
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                )}

                {Array.isArray(activeReport.technology_comparison) && activeReport.technology_comparison.length > 0 && (
                  <div>
                    <div className="section-heading" style={{ marginBottom: '6px' }}>Methodology & Trade-off Comparison</div>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                      {activeReport.technology_comparison.map((row, idx) => (
                        <Card key={idx} elevated style={{ padding: '10px 12px', fontSize: '0.8rem' }}>
                          <div style={{ fontWeight: 600 }}>{row.name}</div>
                          {row.strengths && <div style={{ color: 'var(--text-secondary)' }}>Strengths: {row.strengths}</div>}
                          {row.limitations && <div style={{ color: 'var(--text-muted)' }}>Limitations: {row.limitations}</div>}
                          {row.best_for && <div style={{ color: 'var(--accent)' }}>Best for: {row.best_for}</div>}
                        </Card>
                      ))}
                    </div>
                  </div>
                )}

                {Array.isArray(activeReport.conflicting_findings) && activeReport.conflicting_findings.length > 0 && (
                  <div>
                    <div className="section-heading" style={{ marginBottom: '6px' }}>Conflicting Findings</div>
                    <ul style={{ paddingLeft: '18px', display: 'flex', flexDirection: 'column', gap: '6px', fontSize: '0.82rem' }}>
                      {activeReport.conflicting_findings.map((cf, idx) => {
                        const cites = formatCiteTags(cf.source_urls);
                        return (
                          <li key={idx}>
                            <strong>{cf.topic}:</strong> {(cf.positions || []).join(' vs. ')}{' '}
                            {cites && (
                              <span className="mono" style={{ fontSize: '0.74rem', color: 'var(--accent)' }}>
                                {cites}
                              </span>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                )}

                {(activeReport.advantages_and_limitations?.advantages?.length > 0 ||
                  activeReport.advantages_and_limitations?.limitations?.length > 0) && (
                  <div>
                    <div className="section-heading" style={{ marginBottom: '6px' }}>Advantages & Limitations</div>
                    <ul style={{ paddingLeft: '18px', display: 'flex', flexDirection: 'column', gap: '5px', fontSize: '0.82rem' }}>
                      {(activeReport.advantages_and_limitations?.advantages || []).map((a, idx) => (
                        <li key={`adv-${idx}`}>
                          <strong>Advantage:</strong> {a}
                        </li>
                      ))}
                      {(activeReport.advantages_and_limitations?.limitations || []).map((lim, idx) => (
                        <li key={`lim-${idx}`} style={{ color: 'var(--text-secondary)' }}>
                          <strong>Limitation:</strong> {lim}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {Array.isArray(activeReport.recommendations) && activeReport.recommendations.length > 0 && (
                  <div>
                    <div className="section-heading" style={{ marginBottom: '6px' }}>Actionable Takeaways</div>
                    <ul style={{ paddingLeft: '18px', display: 'flex', flexDirection: 'column', gap: '5px', fontSize: '0.82rem' }}>
                      {activeReport.recommendations.map((rec, idx) => (
                        <li key={idx}>{rec}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </>
            )}
          </Card>

          {/* Sources Panel */}
          <Card style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
            <div>
              <div className="section-heading">Sources ({mergedSources.length})</div>
              <div style={{ fontSize: '0.74rem', color: 'var(--text-muted)', marginTop: '3px' }}>
                External reference material returned by the research pipeline — untrusted until reviewed.
              </div>
            </div>

            {mergedSources.length === 0 ? (
              <div style={{ fontSize: '0.82rem', color: 'var(--text-muted)' }}>
                No source records attached to this report.
              </div>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
                {mergedSources.map((src, idx) => (
                  <Card key={src.url || idx} elevated style={{ padding: '12px', display: 'flex', flexDirection: 'column', gap: '6px' }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '8px' }}>
                      <a
                        href={src.url}
                        target="_blank"
                        rel="noreferrer"
                        style={{ fontSize: '0.84rem', fontWeight: 500, display: 'inline-flex', alignItems: 'center', gap: '5px' }}
                      >
                        {src.id != null && (
                          <span className="mono" style={{ color: 'var(--accent)', fontSize: '0.78rem' }}>
                            [{src.id}]
                          </span>
                        )}
                        <span>{src.title || src.url}</span>
                        <ExternalLink size={12} />
                      </a>
                    </div>

                    <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
                      {src.domain && <Badge>{src.domain}</Badge>}
                      {src.source_type && <Badge className="mono">{src.source_type}</Badge>}
                      {src.content_depth && <Badge className="mono">{src.content_depth}</Badge>}
                    </div>

                    <div className="mono" style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>
                      Published: {src.published_date || 'Undated'}
                      {src.retrieved_date || src.retrieved_at
                        ? ` · Retrieved: ${src.retrieved_date || src.retrieved_at}`
                        : ''}
                    </div>

                    {Array.isArray(src.evidence_excerpts) && src.evidence_excerpts.length > 0 && (
                      <div style={{ fontSize: '0.78rem', color: 'var(--text-secondary)', borderLeft: '2px solid var(--border-strong)', paddingLeft: '8px' }}>
                        {src.evidence_excerpts[0]}
                      </div>
                    )}
                  </Card>
                ))}
              </div>
            )}
          </Card>
        </div>
      ) : (
        <EmptyState
          icon={Globe}
          title="No research report generated yet in this session"
          description="Submit a research query above. Generated reports stay unindexed until you explicitly approve them on the Review page."
        />
      )}
    </div>
  );
}
