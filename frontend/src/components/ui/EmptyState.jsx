import React from 'react';

export function EmptyState({ icon: Icon, title, description, action = null }) {
  return (
    <div
      style={{
        border: '1px dashed var(--border-subtle)',
        borderRadius: 'var(--radius-lg)',
        padding: '28px 20px',
        textAlign: 'center',
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        gap: '10px',
        background: 'var(--bg-secondary)',
      }}
    >
      {Icon && (
        <div
          style={{
            width: '36px',
            height: '36px',
            borderRadius: 'var(--radius-md)',
            background: 'var(--bg-elevated)',
            border: '1px solid var(--border-subtle)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            color: 'var(--text-secondary)',
          }}
        >
          <Icon size={17} />
        </div>
      )}
      <div style={{ fontSize: '0.92rem', fontWeight: 500, color: 'var(--text-primary)' }}>{title}</div>
      {description && (
        <div style={{ fontSize: '0.82rem', color: 'var(--text-secondary)', maxWidth: '460px' }}>
          {description}
        </div>
      )}
      {action && <div style={{ marginTop: '4px' }}>{action}</div>}
    </div>
  );
}
