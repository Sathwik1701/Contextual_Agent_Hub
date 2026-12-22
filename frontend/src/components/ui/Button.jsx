import React from 'react';

export function Button({
  variant = 'default',
  size = 'md',
  iconOnly = false,
  className = '',
  children,
  ...props
}) {
  const classes = [
    'ui-btn',
    variant !== 'default' ? variant : '',
    size === 'sm' ? 'sm' : '',
    iconOnly ? 'icon-only' : '',
    className,
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <button className={classes} {...props}>
      {children}
    </button>
  );
}
