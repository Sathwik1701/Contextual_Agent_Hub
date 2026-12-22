import React, { useState } from 'react';
import { Lock, LogIn } from 'lucide-react';
import { Button } from '../components/ui/Button';
import { useAuth } from '../hooks/useAuth';

const DEMO_EMAIL = (import.meta.env.VITE_DEMO_EMAIL || '').trim();
const DEMO_PASSWORD = (import.meta.env.VITE_DEMO_PASSWORD || '').trim();
const isDemoConfigured = Boolean(DEMO_EMAIL && DEMO_PASSWORD);

export function AuthPage() {
  const { signIn, isConfigured } = useAuth();
  const [demoSubmitting, setDemoSubmitting] = useState(false);
  const [error, setError] = useState('');

  const handleDemoLogin = async () => {
    if (!isDemoConfigured || !isConfigured || demoSubmitting) return;
    setError('');
    setDemoSubmitting(true);
    try {
      await signIn(DEMO_EMAIL, DEMO_PASSWORD);
    } catch (err) {
      setError(err?.message || 'Demo login failed. Verify demo account credentials.');
    } finally {
      setDemoSubmitting(false);
    }
  };

  return (
    <div
      style={{
        minHeight: '100vh',
        width: '100vw',
        background: 'var(--bg-canvas)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '24px',
      }}
    >
      <div
        style={{
          width: '100%',
          maxWidth: '400px',
          background: 'var(--bg-secondary)',
          border: '1px solid var(--border-subtle)',
          borderRadius: 'var(--radius-lg)',
          padding: '28px',
          display: 'flex',
          flexDirection: 'column',
          gap: '20px',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
          <div className="brand-glyph">
            <Lock size={15} />
          </div>
          <div>
            <h1 style={{ fontSize: '1.05rem', fontWeight: 600, color: 'var(--text-primary)' }}>
              Contextual Agent Hub
            </h1>
            <p style={{ fontSize: '0.78rem', color: 'var(--text-secondary)' }}>
              Enter your workspace
            </p>
          </div>
        </div>

        {!isConfigured && (
          <div
            style={{
              padding: '10px 12px',
              borderRadius: 'var(--radius-md)',
              border: '1px solid var(--status-warn-border)',
              background: 'var(--bg-elevated)',
              fontSize: '0.78rem',
              color: 'var(--text-secondary)',
            }}
          >
            Supabase client keys are not configured. Set <code>VITE_SUPABASE_URL</code> and{' '}
            <code>VITE_SUPABASE_ANON_KEY</code> (or <code>SUPABASE_URL</code> /{' '}
            <code>SUPABASE_ANON_KEY</code> in root <code>.env</code>).
          </div>
        )}

        {isConfigured && !isDemoConfigured && (
          <div
            style={{
              padding: '10px 12px',
              borderRadius: 'var(--radius-md)',
              border: '1px solid var(--status-warn-border)',
              background: 'var(--bg-elevated)',
              fontSize: '0.78rem',
              color: 'var(--text-secondary)',
            }}
          >
            Demo credentials are not configured. Set <code>VITE_DEMO_EMAIL</code> and{' '}
            <code>VITE_DEMO_PASSWORD</code> in <code>frontend/.env</code>.
          </div>
        )}

        {error && (
          <div
            role="alert"
            style={{
              padding: '9px 12px',
              borderRadius: 'var(--radius-md)',
              border: '1px solid var(--status-err-border)',
              background: 'var(--status-err-bg)',
              color: 'var(--text-primary)',
              fontSize: '0.8rem',
            }}
          >
            {error}
          </div>
        )}

        <Button
          type="button"
          variant="primary"
          onClick={handleDemoLogin}
          disabled={demoSubmitting || !isConfigured || !isDemoConfigured}
          style={{
            width: '100%',
            justifyContent: 'center',
            padding: '10px 14px',
            background: 'var(--accent)',
            color: 'var(--text-inverse)',
            fontWeight: 600,
            borderColor: 'var(--accent)',
          }}
        >
          <LogIn size={15} />
          <span>{demoSubmitting ? 'Signing in as Demo User...' : 'Continue as Demo User'}</span>
        </Button>
      </div>
    </div>
  );
}
