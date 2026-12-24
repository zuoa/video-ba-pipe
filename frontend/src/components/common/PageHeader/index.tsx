import { tr } from '@/i18n/tr';
import React from 'react';
import { Space } from 'antd';
import './index.css';

export interface PageHeaderProps {
  icon: React.ReactNode;
  title: string;
  eyebrow?: string;
  subtitle?: string;
  extra?: React.ReactNode;
  count?: number;
  countLabel?: string;
}

const PageHeader: React.FC<PageHeaderProps> = ({
  icon,
  title,
  eyebrow = 'VIDEO OPERATIONS',
  subtitle,
  extra,
  count,
  countLabel = tr("总数"),
}) => {
  return (
    <header className="page-header">
      <div className="page-header__left">
        <div className="page-header__icon" aria-hidden="true">{icon}</div>
        <div className="page-header__content">
          <span className="page-header__eyebrow">{eyebrow}</span>
          <h1 className="page-header__title">{title}</h1>
          {subtitle ? <p className="page-header__subtitle">{subtitle}</p> : null}
        </div>
      </div>
      <div className="page-header__right">
        <Space size={12} wrap>
          {count !== undefined ? (
            <div className="page-header__count">
              <span className="page-header__count-number">{count}</span>
              <span className="page-header__count-label">{countLabel}</span>
            </div>
          ) : null}
          {extra}
        </Space>
      </div>
    </header>
  );
};

export default PageHeader;
