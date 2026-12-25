import React from 'react';
import { Drawer } from 'antd';
import type { DrawerProps } from 'antd';
import './index.css';

export type AppDrawerKind = 'form' | 'detail' | 'inspect';
export type AppDrawerSize = 'sm' | 'md' | 'lg' | 'xl';

export interface AppDrawerProps extends Omit<DrawerProps, 'size' | 'width'> {
  kind?: AppDrawerKind;
  size?: AppDrawerSize;
  width?: DrawerProps['width'];
  description?: React.ReactNode;
  bodyMode?: 'scroll' | 'muted' | 'compact';
}

const SIZE_WIDTHS: Record<AppDrawerSize, DrawerProps['width']> = {
  sm: 440,
  md: 560,
  lg: 720,
  xl: 920,
};

const AppDrawer: React.FC<AppDrawerProps> = ({
  kind = 'detail',
  size = 'lg',
  width,
  title,
  description,
  bodyMode = 'scroll',
  className,
  rootClassName,
  maskClosable,
  keyboard = true,
  placement = 'right',
  ...props
}) => {
  const resolvedTitle = title ? (
    <div className="app-drawer__heading">
      <span className="app-drawer__signal" aria-hidden="true" />
      <div className="app-drawer__heading-copy">
        <div className="app-drawer__title">{title}</div>
        {description ? <div className="app-drawer__description">{description}</div> : null}
      </div>
    </div>
  ) : undefined;

  return (
    <Drawer
      {...props}
      placement={placement}
      title={resolvedTitle}
      width={width ?? SIZE_WIDTHS[size]}
      maskClosable={maskClosable ?? kind !== 'form'}
      keyboard={keyboard}
      rootClassName={[
        'app-drawer-root',
        `app-drawer-root--${placement}`,
        rootClassName,
      ].filter(Boolean).join(' ')}
      className={[
        'app-drawer',
        `app-drawer--${kind}`,
        `app-drawer--body-${bodyMode}`,
        className,
      ].filter(Boolean).join(' ')}
    />
  );
};

export default AppDrawer;
