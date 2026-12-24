import { tr } from '@/i18n/tr';
import React from 'react';
import { LoadingOutlined } from '@ant-design/icons';
import './index.css';

export interface SwitchBadgeProps {
  checked: boolean;
  onChange?: (checked: boolean) => void;
  disabled?: boolean;
  loading?: boolean;
  checkedText?: string;
  uncheckedText?: string;
  size?: 'small' | 'default' | 'large';
  ariaLabel?: string;
}

const SwitchBadge: React.FC<SwitchBadgeProps> = ({
  checked,
  onChange,
  disabled = false,
  loading = false,
  checkedText,
  uncheckedText,
  size = 'default',
  ariaLabel,
}) => {
  const resolvedCheckedText = checkedText ?? tr("启用");
  const resolvedUncheckedText = uncheckedText ?? tr("禁用");
  const isInteractive = Boolean(onChange);
  const isDisabled = disabled || loading;

  const handleClick = () => {
    if (!isDisabled && onChange) {
      onChange(!checked);
    }
  };

  const trackAndText = (
    <>
      <span className={`switch-track ${checked ? 'switch-checked' : ''}`} aria-hidden="true">
        <span className={`switch-thumb ${checked ? 'thumb-checked' : ''}`}>
          {loading ? <LoadingOutlined className="switch-thumb-spinner" /> : null}
        </span>
      </span>
      <span
        className={`switch-text ${checked ? 'text-checked' : 'text-unchecked'}`}
      >
        {checked ? resolvedCheckedText : resolvedUncheckedText}
      </span>
    </>
  );

  // Read-only state must never masquerade as an interactive switch button.
  if (!isInteractive) {
    return (
      <span
        className={`switch-badge switch-badge-${size} switch-readonly ${checked ? 'switch-checked' : ''}`}
        aria-label={ariaLabel}
      >
        {trackAndText}
      </span>
    );
  }

  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-busy={loading || undefined}
      aria-label={ariaLabel}
      disabled={isDisabled}
      className={`switch-badge switch-badge-${size} ${checked ? 'switch-checked' : ''} ${isDisabled ? 'switch-disabled' : ''} ${loading ? 'switch-loading' : ''}`}
      onClick={handleClick}
    >
      {trackAndText}
    </button>
  );
};

export default SwitchBadge;
