import React, { useEffect } from 'react';
import { AppShell } from './components/layout/AppShell';
import { ErrorBoundary } from './components/ui/ErrorBoundary';
import { AppStateProvider, useAppState } from './hooks/useAppState';
import { AuthProvider, useAuth } from './hooks/useAuth';
import { AuthPage } from './pages/AuthPage';
import { ChatPage } from './pages/ChatPage';
import { DocumentsPage } from './pages/DocumentsPage';
import { ResearchPage } from './pages/ResearchPage';
import { ResearchReviewPage } from './pages/ResearchReviewPage';

function ActivePageView() {
  const { activePage } = useAppState();
  const renderPage = () => {
    switch (activePage) {
      case 'chat':
        return <ChatPage />;
      case 'research':
        return <ResearchPage />;
      case 'review':
        return <ResearchReviewPage />;
      case 'documents':
        return <DocumentsPage />;
      default:
        return <ChatPage />;
    }
  };

  return <ErrorBoundary key={activePage}>{renderPage()}</ErrorBoundary>;
}

function AuthGate() {
  const { session, user, loading } = useAuth();

  useEffect(() => {
    if (loading) return;
    if (!session && window.location.hash !== '#/login') {
      window.location.hash = '#/login';
    } else if (session && window.location.hash === '#/login') {
      window.location.hash = '#/chat';
    }
  }, [loading, session]);

  if (loading) {
    return (
      <div
        style={{
          minHeight: '100vh',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          background: 'var(--bg-canvas)',
          color: 'var(--text-secondary)',
          fontSize: '0.85rem',
        }}
      >
        Verifying session...
      </div>
    );
  }

  if (!session) {
    return <AuthPage />;
  }

  return (
    <AppStateProvider key={user?.id || 'authenticated'}>
      <AppShell>
        <ActivePageView />
      </AppShell>
    </AppStateProvider>
  );
}

export default function App() {
  return (
    <ErrorBoundary>
      <AuthProvider>
        <AuthGate />
      </AuthProvider>
    </ErrorBoundary>
  );
}
