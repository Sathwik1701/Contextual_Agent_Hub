import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import { sendChatMessage, streamChatMessage } from '../api/chatApi';
import { getGatewayHealth } from '../api/client';
import { listKnowledgeDocuments } from '../api/knowledgeApi';
import { listSessionDrafts } from '../api/researchApi';
import {
  createSession,
  deleteSession,
  getSessionMessages,
  listSessions,
} from '../api/sessionsApi';

export const NAV_PAGES = [
  { id: 'chat', num: '01', label: 'Chat', subtitle: 'Conversational AI' },
  { id: 'research', num: '02', label: 'Research', subtitle: 'External intelligence' },
  { id: 'review', num: '03', label: 'Review', subtitle: 'Knowledge approval' },
  { id: 'documents', num: '04', label: 'Documents', subtitle: 'Document management' },
];

const VALID_PAGE_IDS = new Set(NAV_PAGES.map((p) => p.id));
const PREFS_STORAGE_KEY = 'personal_ai_os_ui_prefs_v1';
const DEFAULT_SESSION_TITLES = new Set(['New Chat', 'New Session', 'New Voice Session']);

function deriveClientSessionTitle(rawText, maxLen = 42) {
  const clean = String(rawText || '').replace(/\s+/g, ' ').trim();
  if (!clean) return 'New Chat';
  if (clean.length <= maxLen) return clean;
  const idx = clean.lastIndexOf(' ', maxLen);
  const clipped = (idx > 0 ? clean.slice(0, idx) : clean.slice(0, maxLen)).trim();
  return `${clipped}...`;
}

function readInitialPrefs() {
  try {
    const raw = localStorage.getItem(PREFS_STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      return {
        sidebarCollapsed: Boolean(parsed.sidebarCollapsed),
        contextPanelOpen: parsed.contextPanelOpen !== false,
        chatStreamEnabled: parsed.chatStreamEnabled !== false,
      };
    }
  } catch (e) {}
  return {
    sidebarCollapsed: false,
    contextPanelOpen: true,
    chatStreamEnabled: true,
  };
}

function parseHashPage() {
  const raw = window.location.hash.replace(/^#\/?/, '').trim().toLowerCase();
  return VALID_PAGE_IDS.has(raw) ? raw : 'chat';
}

const AppStateContext = createContext(null);

export function AppStateProvider({ children }) {
  const [activePage, setActivePageState] = useState(parseHashPage);
  const [uiPrefs, setUiPrefs] = useState(readInitialPrefs);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);

  // Sessions & Chat state
  const [sessions, setSessions] = useState([]);
  const [sessionsLoading, setSessionsLoading] = useState(true);
  const [sessionsError, setSessionsError] = useState('');
  const [creatingSession, setCreatingSession] = useState(false);
  const [activeSessionId, setActiveSessionId] = useState(null);
  const [messages, setMessages] = useState([]);
  const [messagesLoading, setMessagesLoading] = useState(false);
  const [chatTurnsBySession, setChatTurnsBySession] = useState({});

  // Last chat turn metadata (contextual panel + activity)
  const [lastChatMeta, setLastChatMeta] = useState({
    route: null,
    citations: [],
    activeDocuments: [],
    workflowSteps: [],
    ragUnavailable: false,
    ragError: null,
  });

  // Research & Phase 4 Drafts
  const [drafts, setDrafts] = useState([]);
  const [draftsLoading, setDraftsLoading] = useState(false);
  const [selectedDraftId, setSelectedDraftId] = useState(null);
  const [liveResearchState, setLiveResearchState] = useState({
    sessionId: null,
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
  });

  // Knowledge Base / Documents
  const [documents, setDocuments] = useState([]);
  const [documentsLoading, setDocumentsLoading] = useState(false);

  // Backend & Service Telemetry (strictly real endpoint responses)
  const [serviceStatus, setServiceStatus] = useState({
    gateway: { status: 'checking', service: null, error: null },
    flashRag: { status: 'checking', docCount: null, error: null },
    lastCheckedAt: null,
  });

  // Live Runtime Event Log (distinct from persisted SQLite/Qdrant records)
  const [liveEvents, setLiveEvents] = useState([]);

  const activeSessionIdRef = useRef(activeSessionId);
  activeSessionIdRef.current = activeSessionId;
  const sessionsRef = useRef(sessions);
  sessionsRef.current = sessions;
  const uiPrefsRef = useRef(uiPrefs);
  uiPrefsRef.current = uiPrefs;
  const liveResearchStateRef = useRef(liveResearchState);
  liveResearchStateRef.current = liveResearchState;
  const chatTurnsBySessionRef = useRef(chatTurnsBySession);
  chatTurnsBySessionRef.current = chatTurnsBySession;
  const chatAbortControllersRef = useRef(new Map());
  const messagesCacheRef = useRef(new Map());
  const draftsCacheRef = useRef(new Map());
  const messagesReqSeqRef = useRef(0);
  const draftsReqSeqRef = useRef(0);
  const sessionsLoadedOnceRef = useRef(false);
  const sessionsInFlightRef = useRef(null);
  const serviceStatusInFlightRef = useRef(null);
  const creatingSessionPromiseRef = useRef(null);

  const appendLiveEvent = useCallback((ev) => {
    const entry = {
      id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
      timestamp: new Date().toISOString(),
      ...ev,
    };
    setLiveEvents((prev) => [entry, ...prev].slice(0, 120));
  }, []);

  const setActivePage = useCallback((pageId) => {
    if (!VALID_PAGE_IDS.has(pageId)) return;
    setActivePageState(pageId);
    setMobileNavOpen(false);
    const targetHash = `#/${pageId}`;
    if (window.location.hash !== targetHash) {
      window.location.hash = targetHash;
    }
  }, []);

  useEffect(() => {
    const onHash = () => setActivePageState(parseHashPage());
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  const updateUiPref = useCallback((key, value) => {
    setUiPrefs((prev) => {
      const next = { ...prev, [key]: value };
      try {
        localStorage.setItem(PREFS_STORAGE_KEY, JSON.stringify(next));
      } catch (e) {}
      return next;
    });
  }, []);

  const refreshServiceStatus = useCallback(async () => {
    if (serviceStatusInFlightRef.current) {
      return serviceStatusInFlightRef.current;
    }
    const promise = (async () => {
      const now = new Date().toISOString();
      const [gwRes, docsRes] = await Promise.allSettled([
        getGatewayHealth(),
        listKnowledgeDocuments(),
      ]);

      const gateway =
        gwRes.status === 'fulfilled'
          ? { status: 'online', service: gwRes.value?.service || 'Gateway', error: null }
          : { status: 'offline', service: null, error: gwRes.reason?.message || 'Unreachable' };

      let flashRag;
      if (docsRes.status === 'fulfilled' && Array.isArray(docsRes.value)) {
        setDocuments(docsRes.value);
        flashRag = { status: 'online', docCount: docsRes.value.length, error: null };
      } else {
        flashRag = {
          status: 'offline',
          docCount: null,
          error: docsRes.status === 'rejected' ? docsRes.reason?.message : 'Unavailable',
        };
      }

      setServiceStatus({
        gateway,
        flashRag,
        lastCheckedAt: now,
      });
    })().finally(() => {
      serviceStatusInFlightRef.current = null;
    });
    serviceStatusInFlightRef.current = promise;
    return promise;
  }, []);

  const refreshDocuments = useCallback(async (category = '') => {
    setDocumentsLoading(true);
    try {
      const docs = await listKnowledgeDocuments(category);
      if (!category) setDocuments(docs);
      setServiceStatus((prev) => ({
        ...prev,
        flashRag: { status: 'online', docCount: category ? prev.flashRag.docCount : docs.length, error: null },
      }));
      return docs;
    } catch (err) {
      setServiceStatus((prev) => ({
        ...prev,
        flashRag: { status: 'offline', docCount: null, error: err.message },
      }));
      throw err;
    } finally {
      setDocumentsLoading(false);
    }
  }, []);

  const refreshMessages = useCallback(
    async (sid = activeSessionIdRef.current, { silent = false, onBeforeCommit = null } = {}) => {
      if (!sid) return [];
      const reqId = ++messagesReqSeqRef.current;
      const hasCached = messagesCacheRef.current.has(sid);
      if (!silent && !hasCached) {
        setMessagesLoading(true);
      }
      try {
        const data = await getSessionMessages(sid);
        const list = Array.isArray(data) ? data : [];
        messagesCacheRef.current.set(sid, list);
        if (activeSessionIdRef.current === sid && reqId === messagesReqSeqRef.current) {
          onBeforeCommit?.(list);
          setMessages(list);
        }
        return list;
      } finally {
        if (activeSessionIdRef.current === sid && reqId === messagesReqSeqRef.current) {
          setMessagesLoading(false);
        }
      }
    },
    []
  );

  const refreshDrafts = useCallback(
    async (sid = activeSessionIdRef.current, { silent = false } = {}) => {
      if (!sid) return [];
      const reqId = ++draftsReqSeqRef.current;
      const hasCached = draftsCacheRef.current.has(sid);
      if (!silent && !hasCached) {
        setDraftsLoading(true);
      }
      try {
        const data = await listSessionDrafts(sid, { includeDiscarded: false });
        const list = Array.isArray(data)
          ? data.filter((d) => d && d.status !== 'DISCARDED')
          : [];
        draftsCacheRef.current.set(sid, list);
        if (activeSessionIdRef.current === sid && reqId === draftsReqSeqRef.current) {
          setDrafts(list);
          setSelectedDraftId((prev) => {
            if (prev && list.some((d) => d.draft_id === prev)) return prev;
            return list[0]?.draft_id || null;
          });
        }
        return list;
      } finally {
        if (activeSessionIdRef.current === sid && reqId === draftsReqSeqRef.current) {
          setDraftsLoading(false);
        }
      }
    },
    []
  );

  const discardDraftFromState = useCallback((draftId) => {
    setDrafts((prev) => {
      const remaining = prev.filter((d) => d.draft_id !== draftId);
      setSelectedDraftId((curr) =>
        curr === draftId ? (remaining[0]?.draft_id || null) : curr
      );
      return remaining;
    });
    setLiveResearchState((prev) =>
      prev.draftId === draftId
        ? {
            ...prev,
            report: null,
            draftId: null,
            researchTriggered: null,
            message: 'Research draft discarded.',
          }
        : prev
    );
  }, []);

  const applySessionTitleLocally = useCallback((sid, rawFirstText) => {
    const nextTitle = deriveClientSessionTitle(rawFirstText);
    setSessions((prev) =>
      prev.map((s) =>
        s.id === sid && DEFAULT_SESSION_TITLES.has(s.title)
          ? { ...s, title: nextTitle }
          : s
      )
    );
  }, []);

  const startNewSession = useCallback(async (title = 'New Session') => {
    if (creatingSessionPromiseRef.current) {
      return creatingSessionPromiseRef.current;
    }
    setCreatingSession(true);
    const promise = (async () => {
      try {
        const created = await createSession(title);
        setSessionsError('');
        messagesCacheRef.current.set(created.id, []);
        draftsCacheRef.current.set(created.id, []);
        setSessions((prev) => (prev.some((s) => s.id === created.id) ? prev : [created, ...prev]));
        setActiveSessionId(created.id);
        setMessages([]);
        setDrafts([]);
        setSelectedDraftId(null);
        setLastChatMeta({
          route: null,
          citations: [],
          activeDocuments: [],
          workflowSteps: [],
          ragUnavailable: false,
          ragError: null,
        });
        return created;
      } finally {
        creatingSessionPromiseRef.current = null;
        setCreatingSession(false);
      }
    })();
    creatingSessionPromiseRef.current = promise;
    return promise;
  }, []);

  const refreshSessions = useCallback(
    async ({ silent = false } = {}) => {
      if (sessionsInFlightRef.current) {
        return sessionsInFlightRef.current;
      }
      const promise = (async () => {
        if (!silent && !sessionsLoadedOnceRef.current) {
          setSessionsLoading(true);
        }
        setSessionsError('');
        try {
          const data = await listSessions();
          const list = Array.isArray(data) ? data : [];
          sessionsLoadedOnceRef.current = true;
          setSessions(list);
          if (list.length > 0) {
            setActiveSessionId((prev) => (prev && list.some((s) => s.id === prev) ? prev : list[0].id));
          } else {
            await startNewSession('New Session');
          }
        } catch (err) {
          console.warn('Unable to load sessions:', err);
          setSessionsError(err?.message || 'Unable to load sessions. Check backend connectivity and retry.');
        } finally {
          setSessionsLoading(false);
        }
      })().finally(() => {
        sessionsInFlightRef.current = null;
      });
      sessionsInFlightRef.current = promise;
      return promise;
    },
    [startNewSession]
  );

  const updateChatTurn = useCallback((sid, patchOrUpdater) => {
    if (!sid) return;
    setChatTurnsBySession((prev) => {
      const curr = prev[sid] || {};
      const nextTurn =
        typeof patchOrUpdater === 'function' ? patchOrUpdater(curr) : { ...curr, ...patchOrUpdater };
      if (!nextTurn) {
        if (!prev[sid]) return prev;
        const copy = { ...prev };
        delete copy[sid];
        return copy;
      }
      return { ...prev, [sid]: nextTurn };
    });
  }, []);

  const abortChatTurn = useCallback(
    (sid = activeSessionIdRef.current, { silent = false } = {}) => {
      if (!sid) return;
      const controller = chatAbortControllersRef.current.get(sid);
      if (controller) {
        chatAbortControllersRef.current.delete(sid);
        controller.abort();
      }
      if (silent) {
        updateChatTurn(sid, () => null);
        return;
      }
      updateChatTurn(sid, {
        sending: false,
        liveStage: 'Aborted in browser (note: server SSE stream stops on disconnect).',
      });
      if (liveResearchStateRef.current.running && liveResearchStateRef.current.sessionId === sid) {
        setLiveResearchState((prev) =>
          prev.running && prev.sessionId === sid
            ? { ...prev, running: false, message: 'Research stream stopped in browser.' }
            : prev
        );
      }
      refreshMessages(sid, {
        silent: true,
        onBeforeCommit: () => {
          updateChatTurn(sid, (curr) =>
            curr && !curr.sending ? { ...curr, pendingUserText: '', streamingText: '' } : curr
          );
        },
      })
        .then(() => {
          updateChatTurn(sid, (curr) =>
            curr && !curr.sending ? { ...curr, pendingUserText: '', streamingText: '' } : curr
          );
        })
        .catch(() => {});
    },
    [refreshMessages, updateChatTurn]
  );

  const sendChatTurn = useCallback(
    async ({ sessionId = activeSessionIdRef.current, text, documentIds = [], channel = 'chat' }) => {
      const trimmed = String(text || '').trim();
      if (!trimmed || !sessionId || chatAbortControllersRef.current.has(sessionId)) return;

      const isResearchChannel = channel === 'research';
      const emptyMeta = {
        route: null,
        citations: [],
        activeDocuments: [],
        workflowSteps: [],
        ragUnavailable: false,
        ragError: null,
      };
      updateChatTurn(sessionId, {
        sending: true,
        pendingUserText: trimmed,
        streamingText: '',
        liveStage: 'Dispatching turn...',
        error: '',
        lastFailedText: '',
        latestDraftLink: null,
        meta: emptyMeta,
      });
      if (isResearchChannel) {
        setLiveResearchState({
          sessionId,
          running: true,
          submittedTopic: trimmed,
          actualRoute: null,
          researchTriggered: null,
          stage: '',
          message: 'Submitting prompt to LangGraph orchestrator...',
          completedQueries: 0,
          totalQueries: 0,
          error: '',
          report: null,
          draftId: null,
          nonResearchReply: '',
        });
      }
      applySessionTitleLocally(sessionId, trimmed);
      if (activeSessionIdRef.current === sessionId) {
        setLastChatMeta(emptyMeta);
      }

      const controller = new AbortController();
      chatAbortControllersRef.current.set(sessionId, controller);

      const syncMeta = (nextMeta) => {
        updateChatTurn(sessionId, { meta: nextMeta });
        if (activeSessionIdRef.current === sessionId) {
          setLastChatMeta(nextMeta);
        }
      };

      try {
        const useStream = isResearchChannel || uiPrefsRef.current.chatStreamEnabled;
        let shouldRefreshDrafts = false;
        if (useStream) {
          let localMeta = { ...emptyMeta };
          let accText = '';
          let routeObserved = null;
          let reportGenerated = false;

          await streamChatMessage({
            sessionId,
            text: trimmed,
            documentIds,
            signal: controller.signal,
            onEvent: (ev) => {
              if (controller.signal.aborted || chatAbortControllersRef.current.get(sessionId) !== controller) {
                return;
              }
              if (ev.type !== 'token') {
                appendLiveEvent({ ...ev, channel, session_id: sessionId });
              }
              if (ev.type === 'workflow_step') {
                const nextSteps = [...localMeta.workflowSteps, ev];
                const label = ev.stage ? `${ev.node}: ${ev.stage}` : ev.node;
                updateChatTurn(sessionId, { liveStage: label || 'Orchestrating...' });
                if (ev.route === 'EXTERNAL_RESEARCH') {
                  shouldRefreshDrafts = true;
                }
                if (ev.node === 'classify_request' && ev.route) {
                  routeObserved = ev.route;
                  if (isResearchChannel) {
                    setLiveResearchState((prev) => ({
                      ...prev,
                      sessionId,
                      actualRoute: ev.route,
                      researchTriggered: ev.route === 'EXTERNAL_RESEARCH',
                      message:
                        ev.route === 'EXTERNAL_RESEARCH'
                          ? 'Route classified as EXTERNAL_RESEARCH — starting pipeline...'
                          : `Route classified as ${ev.route} — external research was NOT triggered.`,
                    }));
                  }
                }
                const nextUnavailable =
                  localMeta.ragUnavailable ||
                  (ev.node === 'retrieve_personal_knowledge' && ev.stage === 'unavailable');
                const nextRagError =
                  ev.node === 'retrieve_personal_knowledge' && ev.stage === 'unavailable'
                    ? ev.error || 'Personal knowledge service unavailable.'
                    : localMeta.ragError;
                localMeta = {
                  ...localMeta,
                  route: ev.route || localMeta.route,
                  workflowSteps: nextSteps,
                  ragUnavailable: nextUnavailable,
                  ragError: nextRagError,
                };
                syncMeta(localMeta);
              } else if (ev.type === 'research_progress') {
                shouldRefreshDrafts = true;
                updateChatTurn(sessionId, {
                  liveStage: ev.message || `Research: ${ev.stage}`,
                });
                setLiveResearchState((prev) => ({
                  ...prev,
                  sessionId,
                  running: ev.stage !== 'preparing_report' && ev.stage !== 'rate_limited',
                  submittedTopic: trimmed,
                  actualRoute: 'EXTERNAL_RESEARCH',
                  researchTriggered: true,
                  stage: ev.stage || prev.stage,
                  message: ev.message || prev.message,
                  completedQueries: ev.completed_queries ?? prev.completedQueries,
                  totalQueries: ev.total_queries ?? prev.totalQueries,
                  error: ev.stage === 'rate_limited' ? ev.message || 'Rate limited' : prev.error,
                }));
              } else if (ev.type === 'citations') {
                const citations = Array.isArray(ev.payload)
                  ? ev.payload
                  : Array.isArray(ev.citations)
                  ? ev.citations
                  : [];
                const activeDocuments = Array.isArray(ev.active_documents) ? ev.active_documents : [];
                localMeta = {
                  ...localMeta,
                  citations,
                  activeDocuments,
                };
                syncMeta(localMeta);
              } else if (ev.type === 'report_ready') {
                reportGenerated = true;
                shouldRefreshDrafts = true;
                const did = ev.draft_id || ev.research_draft_id || null;
                if (did) {
                  updateChatTurn(sessionId, { latestDraftLink: did });
                  setSelectedDraftId(did);
                }
                setLiveResearchState((prev) => ({
                  ...prev,
                  sessionId,
                  running: false,
                  actualRoute: 'EXTERNAL_RESEARCH',
                  researchTriggered: true,
                  report: ev.report || prev.report,
                  draftId: did || prev.draftId,
                }));
              } else if (ev.type === 'token') {
                if (ev.content) {
                  accText += ev.content;
                  updateChatTurn(sessionId, { streamingText: accText });
                }
              } else if (ev.type === 'done') {
                if (ev.route) routeObserved = ev.route;
                if (ev.route === 'EXTERNAL_RESEARCH') shouldRefreshDrafts = true;
                const nextCitations =
                  Array.isArray(ev.citations) &&
                  (ev.citations.length > 0 || localMeta.citations.length === 0)
                    ? ev.citations
                    : localMeta.citations;
                const nextActiveDocs =
                  Array.isArray(ev.active_documents) &&
                  (ev.active_documents.length > 0 || localMeta.activeDocuments.length === 0)
                    ? ev.active_documents
                    : localMeta.activeDocuments;
                localMeta = {
                  ...localMeta,
                  route: ev.route || localMeta.route,
                  citations: nextCitations,
                  activeDocuments: nextActiveDocs,
                  ragUnavailable:
                    typeof ev.rag_unavailable === 'boolean'
                      ? ev.rag_unavailable
                      : localMeta.ragUnavailable,
                  ragError: ev.rag_error !== undefined ? ev.rag_error : localMeta.ragError,
                };
                syncMeta(localMeta);
              }
            },
          });

          if (controller.signal.aborted || chatAbortControllersRef.current.get(sessionId) !== controller) {
            return;
          }
          syncMeta(localMeta);
          if (isResearchChannel) {
            const finalRoute = routeObserved || localMeta.route;
            const triggered = finalRoute === 'EXTERNAL_RESEARCH';
            setLiveResearchState((prev) => ({
              ...prev,
              sessionId,
              running: false,
              actualRoute: finalRoute || prev.actualRoute,
              researchTriggered: finalRoute ? triggered : prev.researchTriggered,
              nonResearchReply: finalRoute && !triggered ? accText.trim() : '',
              message: triggered
                ? reportGenerated
                  ? 'Research report generated and awaiting your review.'
                  : 'External research turn completed without generating a draft report.'
                : `Orchestrator routed this request to ${finalRoute || 'another branch'}; external research did not run.`,
            }));
          }
        } else {
          const res = await sendChatMessage({
            sessionId,
            text: trimmed,
            documentIds,
          });
          if (controller.signal.aborted || chatAbortControllersRef.current.get(sessionId) !== controller) {
            return;
          }
          if (res.research_draft_id || res.research_report || res.route === 'EXTERNAL_RESEARCH') {
            shouldRefreshDrafts = true;
          }
          syncMeta({
            route: res.route,
            citations: res.citations || [],
            activeDocuments: res.active_documents || [],
            workflowSteps: res.workflow_steps || [],
            ragUnavailable: Boolean(res.rag_unavailable),
            ragError: res.rag_error || null,
          });
          if (res.research_draft_id) {
            updateChatTurn(sessionId, { latestDraftLink: res.research_draft_id });
            setSelectedDraftId(res.research_draft_id);
          }
          if (res.research_report) {
            setLiveResearchState((prev) => ({
              ...prev,
              running: false,
              submittedTopic: trimmed,
              actualRoute: res.route,
              researchTriggered: res.route === 'EXTERNAL_RESEARCH',
              report: res.research_report,
              draftId: res.research_draft_id || null,
            }));
          }
        }

        if (controller.signal.aborted || chatAbortControllersRef.current.get(sessionId) !== controller) {
          return;
        }

        const postTurnRefreshes = [
          refreshMessages(sessionId, {
            silent: true,
            onBeforeCommit: () => {
              if (!controller.signal.aborted && chatAbortControllersRef.current.get(sessionId) === controller) {
                updateChatTurn(sessionId, {
                  pendingUserText: '',
                  streamingText: '',
                  liveStage: '',
                });
              }
            },
          }),
          refreshSessions({ silent: true }),
        ];
        if (shouldRefreshDrafts) {
          postTurnRefreshes.push(refreshDrafts(sessionId, { silent: true }));
        }
        await Promise.all(postTurnRefreshes);

        if (!controller.signal.aborted && chatAbortControllersRef.current.get(sessionId) === controller) {
          updateChatTurn(sessionId, {
            pendingUserText: '',
            streamingText: '',
            liveStage: '',
          });
        }
      } catch (err) {
        if (err.name === 'AbortError' || controller.signal.aborted) {
          return;
        }
        if (chatAbortControllersRef.current.get(sessionId) === controller) {
          updateChatTurn(sessionId, {
            error: err.message || 'Chat request failed.',
            lastFailedText: trimmed,
            liveStage: '',
          });
          if (isResearchChannel) {
            setLiveResearchState((prev) => ({
              ...prev,
              sessionId,
              running: false,
              error: err.message || 'Research request failed.',
            }));
          }
          refreshMessages(sessionId, {
            silent: true,
            onBeforeCommit: (list) => {
              const hasUserMsg =
                Array.isArray(list) && list.some((m) => m.role === 'user' && m.content === trimmed);
              if (hasUserMsg) {
                updateChatTurn(sessionId, { pendingUserText: '', streamingText: '' });
              }
            },
          })
            .then((list) => {
              const hasUserMsg =
                Array.isArray(list) && list.some((m) => m.role === 'user' && m.content === trimmed);
              if (hasUserMsg) {
                updateChatTurn(sessionId, { pendingUserText: '', streamingText: '' });
              }
            })
            .catch(() => {});
        }
      } finally {
        if (chatAbortControllersRef.current.get(sessionId) === controller) {
          chatAbortControllersRef.current.delete(sessionId);
          updateChatTurn(sessionId, { sending: false });
        }
      }
    },
    [
      appendLiveEvent,
      applySessionTitleLocally,
      refreshDrafts,
      refreshMessages,
      refreshSessions,
      updateChatTurn,
    ]
  );

  const removeSession = useCallback(
    async (id) => {
      abortChatTurn(id, { silent: true });
      await deleteSession(id);
      messagesCacheRef.current.delete(id);
      draftsCacheRef.current.delete(id);
      setSessions((prev) => prev.filter((s) => s.id !== id));
      if (activeSessionIdRef.current === id) {
        const remaining = sessionsRef.current.filter((s) => s.id !== id);
        if (remaining.length > 0) {
          setActiveSessionId(remaining[0].id);
        } else {
          await startNewSession('New Session');
        }
      }
    },
    [abortChatTurn, startNewSession]
  );

  // Initial load
  useEffect(() => {
    refreshSessions();
    refreshServiceStatus();
  }, [refreshSessions, refreshServiceStatus]);

  // Reload persisted messages & drafts on session switch without flashing stale messages
  useEffect(() => {
    if (!activeSessionId) return;
    activeSessionIdRef.current = activeSessionId;

    const cachedMessages = messagesCacheRef.current.get(activeSessionId);
    const cachedDrafts = draftsCacheRef.current.get(activeSessionId);
    setMessages(cachedMessages || []);
    setDrafts(cachedDrafts || []);
    setMessagesLoading(!cachedMessages);
    setDraftsLoading(!cachedDrafts);
    const activeTurnMeta = chatTurnsBySessionRef.current[activeSessionId]?.meta;
    setLastChatMeta(
      activeTurnMeta || {
        route: null,
        citations: [],
        activeDocuments: [],
        workflowSteps: [],
        ragUnavailable: false,
        ragError: null,
      }
    );

    refreshMessages(activeSessionId, { silent: Boolean(cachedMessages) }).catch(() => {});
    refreshDrafts(activeSessionId, { silent: Boolean(cachedDrafts) }).catch(() => {});
  }, [activeSessionId, refreshMessages, refreshDrafts]);

  const activeSession = sessions.find((s) => s.id === activeSessionId) || null;
  const selectedDraft = drafts.find((d) => d.draft_id === selectedDraftId) || drafts[0] || null;

  return (
    <AppStateContext.Provider
      value={{
        activePage,
        setActivePage,
        uiPrefs,
        updateUiPref,
        mobileNavOpen,
        setMobileNavOpen,
        sessions,
        sessionsLoading,
        sessionsError,
        creatingSession,
        activeSessionId,
        activeSession,
        setActiveSessionId,
        startNewSession,
        removeSession,
        refreshSessions,
        applySessionTitleLocally,
        messages,
        messagesLoading,
        refreshMessages,
        chatTurnsBySession,
        sendChatTurn,
        abortChatTurn,
        lastChatMeta,
        setLastChatMeta,
        drafts,
        draftsLoading,
        selectedDraftId,
        selectedDraft,
        setSelectedDraftId,
        refreshDrafts,
        discardDraftFromState,
        liveResearchState,
        setLiveResearchState,
        documents,
        documentsLoading,
        refreshDocuments,
        serviceStatus,
        refreshServiceStatus,
        liveEvents,
        appendLiveEvent,
      }}
    >
      {children}
    </AppStateContext.Provider>
  );
}

export function useAppState() {
  const ctx = useContext(AppStateContext);
  if (!ctx) throw new Error('useAppState must be used inside AppStateProvider');
  return ctx;
}
