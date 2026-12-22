import React from 'react';

export function Card({ elevated = false, className = '', children, ...props }) {
  const classes = ['ui-card', elevated ? 'elevated' : '', className].filter(Boolean).join(' ');
  return (
    <div className={classes} {...props}>
      {children}
    </div>
  );
}
