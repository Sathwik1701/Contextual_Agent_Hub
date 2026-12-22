import React from 'react';
import { useAppState } from '../../hooks/useAppState';
import { ContextPanel } from './ContextPanel';
import { Sidebar } from './Sidebar';
import { TopBar } from './TopBar';

export function AppShell({ children }) {
  const { mobileNavOpen, setMobileNavOpen } = useAppState();

  return (
    <div className="app-shell">
      <div
        className={`mobile-backdrop ${mobileNavOpen ? 'visible' : ''}`}
        onClick={() => setMobileNavOpen(false)}
      />
      <Sidebar />
      <div className="shell-body">
        <TopBar />
        <div className="workspace-row">
          <main className="main-workspace">{children}</main>
          <ContextPanel />
        </div>
      </div>
    </div>
  );
}
