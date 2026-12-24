import React from 'react';
import { RightOutlined } from '@ant-design/icons';
import './StatCard.css';

export interface StatCardProps {
  icon: React.ReactNode;
  title: string;
  value: number | string;
  subtitle?: string;
  badge?: React.ReactNode;
  footer?: React.ReactNode;
  iconBgColor?: string;
  onClick?: () => void;
  ariaLabel?: string;
}

const StatCard: React.FC<StatCardProps> = ({
  icon,
  title,
  value,
  subtitle,
  badge,
  footer,
  iconBgColor = 'var(--app-night)',
  onClick,
  ariaLabel,
}) => {
  const handleKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (!onClick || event.target !== event.currentTarget) return;
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      onClick();
    }
  };

  return (
    <div
      className={`dashboard-stat-card${onClick ? ' is-interactive' : ''}`}
      onClick={onClick}
      onKeyDown={handleKeyDown}
      role={onClick ? 'button' : undefined}
      tabIndex={onClick ? 0 : undefined}
      aria-label={ariaLabel || (onClick ? `${title} ${value}` : undefined)}
    >
      <div className="stat-card-header">
        <div
          className="stat-card-icon"
          style={{ background: iconBgColor }}
          aria-hidden="true"
        >
          {icon}
        </div>
        <div className="stat-card-header-right">
          <span className="stat-card-label">{title}</span>
          {onClick ? <RightOutlined className="stat-card-chevron" aria-hidden="true" /> : null}
        </div>
      </div>
      <div className="stat-card-body">
        <div className="stat-card-info">
          <div className="stat-card-value-row">
            <p className="stat-card-value">{value}</p>
            {badge ? <div className="stat-card-badge">{badge}</div> : null}
          </div>
          {subtitle ? <p className="stat-card-subtitle">{subtitle}</p> : null}
        </div>
      </div>
      {footer ? <div className="stat-card-footer">{footer}</div> : null}
    </div>
  );
};

export default StatCard;
