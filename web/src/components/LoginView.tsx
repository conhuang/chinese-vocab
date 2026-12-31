import React, { useMemo, useState } from 'react';
import { ApiError, loginWithPassphrase } from '../lib/api';

interface LoginViewProps {
  eink: boolean;
  theme: 'light' | 'dark';
  onToggleEink: () => void;
  onToggleTheme: () => void;
  onAuthenticated: () => void;
}

function computeNextPath(eink: boolean): string {
  if (typeof window === 'undefined') return eink ? '/?eink=1' : '/';
  const pathname = window.location.pathname || '/';
  const params = new URLSearchParams(window.location.search);
  params.delete('auth_error');
  params.delete('error');
  if (eink && !params.has('eink')) {
    params.set('eink', '1');
  }
  const qs = params.toString();
  const raw = qs ? `${pathname}?${qs}` : pathname;
  // Strictly relative path starting with / and not //
  if (!raw.startsWith('/') || raw.startsWith('//')) {
    return eink ? '/?eink=1' : '/';
  }
  return raw;
}

function getInitialQueryError(): string | null {
  if (typeof window === 'undefined') return null;
  const params = new URLSearchParams(window.location.search);
  const err = params.get('auth_error') || params.get('error');
  if (!err) return null;
  if (err === 'locked' || err === 'rate_limited') {
    return 'Too many failed attempts. Please wait 15 minutes before trying again.';
  }
  if (err === 'invalid') {
    return 'Incorrect passphrase. Please try again.';
  }
  return err;
}

export const LoginView: React.FC<LoginViewProps> = ({
  eink,
  theme,
  onToggleEink,
  onToggleTheme,
  onAuthenticated,
}) => {
  const [passphrase, setPassphrase] = useState('');
  const [showPassphrase, setShowPassphrase] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(() => getInitialQueryError());

  const nextPath = useMemo(() => computeNextPath(eink), [eink]);

  const handleSubmit = async (e: React.FormEvent<HTMLFormElement>) => {
    // In Kobo E-Ink mode (?eink=1), allow native HTML form POST -> 303 redirect preserving ?eink=1
    // (SPEC §8.4 / §10: rock-solid cookie auth on older QtWebKit without SPA fetch quirks).
    if (eink) {
      if (!passphrase.trim()) {
        e.preventDefault();
      }
      return;
    }

    e.preventDefault();
    if (!passphrase.trim() || submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      await loginWithPassphrase(passphrase);
      setPassphrase('');
      onAuthenticated();
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 429) {
          setError('Too many failed attempts. Please wait 15 minutes before trying again.');
        } else if (err.status === 401) {
          setError('Incorrect passphrase. Please check and try again.');
        } else {
          setError(err.message || 'Sign-in failed.');
        }
      } else {
        setError('Could not reach MoCi server. Check your connection.');
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="login-shell">
      <div className="card login-card">
        <div className="login-brand">
          <span className="brand-seal" aria-hidden="true">墨</span>
          <div>
            <h1 className="login-title">墨词 MoCi</h1>
            <p className="muted-sm">Personal Chinese Vocabulary Studio</p>
          </div>
        </div>

        <p className="login-intro">
          Enter your MoCi passphrase to access your vocabulary deck and synced SRS progress.
        </p>

        {error && (
          <div className="alert-banner alert-danger" role="alert">
            {error}
          </div>
        )}

        <form
          method="post"
          action="/api/auth/login"
          onSubmit={handleSubmit}
          className="login-form"
        >
          <input type="hidden" name="next" value={nextPath} />

          <label className="form-label" htmlFor="moci-passphrase">
            Passphrase
          </label>
          <input
            id="moci-passphrase"
            name="passphrase"
            type={showPassphrase ? 'text' : 'password'}
            className="text-input"
            value={passphrase}
            onChange={(e) => setPassphrase(e.target.value)}
            autoComplete="current-password"
            autoFocus={!eink}
            required
            placeholder="Enter passphrase"
          />

          <label className="show-passphrase-toggle">
            <input
              type="checkbox"
              checked={showPassphrase}
              onChange={(e) => setShowPassphrase(e.target.checked)}
            />
            <span>Show passphrase</span>
          </label>

          <button
            type="submit"
            className="btn btn-primary btn-lg login-submit"
            disabled={submitting || !passphrase.trim()}
          >
            {submitting ? 'Signing in…' : 'Sign In'}
          </button>
        </form>

        <div className="login-footer">
          <button
            type="button"
            className="theme-btn"
            onClick={onToggleTheme}
            aria-pressed={!eink && theme === 'dark'}
          >
            {!eink && theme === 'dark' ? 'Light Mode' : 'Dark Mode'}
          </button>
          <button
            type="button"
            className={`eink-btn ${eink ? 'active' : ''}`}
            onClick={onToggleEink}
            aria-pressed={eink}
          >
            {eink ? 'E-Ink Mode: ON' : 'Switch to E-Ink Mode'}
          </button>
        </div>
      </div>
    </div>
  );
};
