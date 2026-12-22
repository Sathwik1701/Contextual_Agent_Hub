import React from 'react';
import { AlertCircle, RotateCcw } from 'lucide-react';
import { Button } from './Button';
import { Card } from './Card';

export class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error) {
    return { hasError: true, error };
  }

  componentDidCatch(error, info) {
    console.error('[ErrorBoundary] Uncaught render error:', error, info);
  }

  handleReset = () => {
    this.setState({ hasError: false, error: null });
    if (typeof this.props.onReset === 'function') {
      this.props.onReset();
    }
  };

  handleReload = () => {
    window.location.reload();
  };

  render() {
    if (!this.state.hasError) {
      return this.props.children;
    }

    const message =
      this.state.error?.message || 'An unexpected rendering error occurred in this view.';

    return (
      <div
        style={{
          padding: '28px',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          minHeight: '280px',
          background: 'var(--bg-canvas)',
          color: 'var(--text-primary)',
        }}
      >
        <Card
          elevated
          style={{
            maxWidth: '520px',
            width: '100%',
            padding: '20px',
            borderColor: 'var(--status-err-border)',
            background: 'var(--status-err-bg)',
            display: 'flex',
            flexDirection: 'column',
            gap: '12px',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontWeight: 600 }}>
            <AlertCircle size={16} />
            <span>Something went wrong rendering this view</span>
          </div>
          <p style={{ margin: 0, fontSize: '0.84rem', color: 'var(--text-secondary)' }}>
            {message}
          </p>
          <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
            <Button size="sm" variant="primary" onClick={this.handleReset}>
              <RotateCcw size={13} />
              <span>Reset View</span>
            </Button>
            <Button size="sm" onClick={this.handleReload}>
              <span>Reload Workspace</span>
            </Button>
          </div>
        </Card>
      </div>
    );
  }
}
