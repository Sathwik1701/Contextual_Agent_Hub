import React from 'react';
import { LogOut, Menu, PanelRight, RefreshCw } from 'lucide-react';
import { NAV_PAGES, useAppState } from '../../hooks/useAppState';
import { useAuth } from '../../hooks/useAuth';
import { Badge } from '../ui/Badge';
import { Button } from '../ui/Button';

export function TopBar() {
  const {
    activePage,
    activeSession,
    serviceStatus,
    refreshServiceStatus,
    uiPrefs,
    updateUiPref,
    setMobileNavOpen,
  } = useAppState();
  const { user, signOut } = useAuth();

  const pageMeta = NAV_PAGES.find((p) => p.id === activePage) || NAV_PAGES[0];
  const gwOnline = serviceStatus.gateway.status === 'online';
  const ragOnline = serviceStatus.flashRag.status === 'online';

  return (
    <header className="topbar">
      <div className="topbar-left">
        <button
          type="button"
          className="ui-btn ghost icon-only sm mobile-menu-btn"
          onClick={() => setMobileNavOpen(true)}
          aria-label="Open navigation"
        >
          <Menu size={16} />
        </button>

        <div style={{ minWidth: 0 }}>
          <div className="topbar-title">{pageMeta.label}</div>
        </div>

        {activeSession && (
          <Badge className="mono">
            <span>Session:</span>
            <span style={{ color: 'var(--text-primary)' }}>
              {activeSession.title || activeSession.id.slice(0, 8)}
            </span>
          </Badge>
        )}
      </div>

      <div className="topbar-right">
        <Badge variant={gwOnline ? 'accent' : 'dashed'}>
          <span className={`dot ${gwOnline ? 'live' : ''}`} />
          <span>Gateway {gwOnline ? 'OK' : serviceStatus.gateway.status}</span>
        </Badge>

        <Badge variant={ragOnline ? 'accent' : 'dashed'}>
          <span className={`dot ${ragOnline ? 'live' : ''}`} />
          <span>Flash RAG {ragOnline ? 'OK' : serviceStatus.flashRag.status}</span>
        </Badge>

        <Button
          variant="ghost"
          size="sm"
          iconOnly
          onClick={() => refreshServiceStatus()}
          title="Refresh backend connectivity"
          aria-label="Refresh backend connectivity"
        >
          <RefreshCw size={14} />
        </Button>

        <Button
          variant="ghost"
          size="sm"
          iconOnly
          onClick={() => updateUiPref('contextPanelOpen', !uiPrefs.contextPanelOpen)}
          title={uiPrefs.contextPanelOpen ? 'Hide context panel' : 'Show context panel'}
          aria-label="Toggle context panel"
        >
          <PanelRight size={15} />
        </Button>

        {user?.email && (
          <Badge className="mono" title={user.email}>
            <span style={{ maxWidth: '140px', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              {user.email}
            </span>
          </Badge>
        )}

        <Button
          variant="ghost"
          size="sm"
          iconOnly
          onClick={() => signOut()}
          title="Sign out"
          aria-label="Sign out"
        >
          <LogOut size={14} />
        </Button>
      </div>
    </header>
  );
}
