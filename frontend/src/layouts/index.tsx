import React from 'react';
import { Outlet, useLocation } from '@umijs/max';
import Header from '@/components/Header';
import ErrorBoundary from '@/components/common/ErrorBoundary';
import LicenseBanner from '@/components/LicenseBanner';

export default function Layout() {
  const location = useLocation();
  const isStandalonePage =
    location.pathname === '/login' || location.pathname === '/alert-wall' || /^\/people-flow\/?$/.test(location.pathname);

  if (isStandalonePage) {
    return (
      <ErrorBoundary>
        <Outlet />
      </ErrorBoundary>
    );
  }

  return (
    <ErrorBoundary>
      <div className="app-shell">
        <Header />
        <main className="app-shell__main">
          <LicenseBanner />
          <div className="app-shell__content">
            <ErrorBoundary>
              <Outlet />
            </ErrorBoundary>
          </div>
        </main>
      </div>
    </ErrorBoundary>
  );
}
