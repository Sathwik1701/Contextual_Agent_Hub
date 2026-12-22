import React from 'react';

export function Badge({ variant = 'default', className = '', children, ...props }) {
  const classes = ['ui-badge', variant !== 'default' ? variant : '', className]
    .filter(Boolean)
    .join(' ');
  return (
    <span className={classes} {...props}>
      {children}
    </span>
  );
}
