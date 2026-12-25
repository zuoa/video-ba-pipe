import React, { useEffect, useState } from 'react';
import { Outlet, useLocation, useModel } from '@umijs/max';
import Header from '@/components/Header';
import ErrorBoundary from '@/components/common/ErrorBoundary';
import LicenseBanner from '@/components/LicenseBanner';
import {
  ChangePasswordUser,
  ForcePasswordChangeGate,
} from '@/components/ChangePasswordModal';

function readStoredUser(): ChangePasswordUser | null {
  const raw = localStorage.getItem('user');
  if (!raw) return null;
  try {
    return JSON.parse(raw) as ChangePasswordUser;
  } catch {
    return null;
  }
}

export default function Layout() {
  const location = useLocation();
  const { initialState, setInitialState } = useModel('@@initialState');
  const [forcedByResponse, setForcedByResponse] = useState(false);

  useEffect(() => {
    const handlePasswordChangeRequired = () => {
      setForcedByResponse(true);
      const stored = readStoredUser();
      if (stored) {
        const updated = { ...stored, must_change_password: true };
        localStorage.setItem('user', JSON.stringify(updated));
        setInitialState((state) => ({ ...state, currentUser: updated }));
      }
    };

    window.addEventListener('auth:password-change-required', handlePasswordChangeRequired);
    return () => {
      window.removeEventListener('auth:password-change-required', handlePasswordChangeRequired);
    };
  }, [setInitialState]);

  const activeUser = (initialState?.currentUser as ChangePasswordUser | null) ?? readStoredUser();
  const isLoginPage = location.pathname === '/login';
  const token = localStorage.getItem('token');

  if (!isLoginPage && token && activeUser && (activeUser.must_change_password || forcedByResponse)) {
    return (
      <ErrorBoundary>
        <ForcePasswordChangeGate
          user={activeUser}
          onCompleted={() => setForcedByResponse(false)}
        />
      </ErrorBoundary>
    );
  }

  const isStandalonePage =
    isLoginPage || location.pathname === '/alert-wall' || /^\/people-flow\/?$/.test(location.pathname);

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
