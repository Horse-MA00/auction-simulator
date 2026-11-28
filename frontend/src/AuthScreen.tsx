import { useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { request } from './api';
import type { Session } from './api';
import Brand from './Brand';
import { portalFromPath, portalRoles, portals } from './portals';
import type { PortalRole } from './portals';
import './auth.css';

export default function AuthScreen({
  onAuthenticated,
  notice,
  portal = portalFromPath(window.location.pathname),
}: {
  onAuthenticated: (session: Session) => void;
  notice: string;
  portal?: PortalRole;
}) {
  const [mode, setMode] = useState<'login' | 'register'>('login');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const usernameField = useRef<HTMLInputElement>(null);
  const canRegister = !portal || portal === 'user';
  const registering = canRegister && mode === 'register';
  const currentPortal = portal ? portals[portal] : undefined;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      const session = await request<Session>(registering ? '/auth/register' : '/auth/login', {
        method: 'POST',
        body: JSON.stringify({
          username,
          password,
          ...(!registering && portal ? { portal } : {}),
        }),
      });
      setPassword('');
      onAuthenticated(session);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to continue. Please try again.');
    } finally {
      setBusy(false);
    }
  }

  function switchMode() {
    setMode(registering ? 'login' : 'register');
    setPassword('');
    setError('');
    usernameField.current?.focus();
  }

  return (
    <div className="access-page">
      <header className="access-bar">
        <Brand />
        <span className="access-project">HAN2601</span>
      </header>
      <main className="access-stage">
        <nav className="access-portals" aria-label="Auction Lab entrances">
          <ul>
            {portalRoles.map((role) => {
              const entry = portals[role];
              return (
                <li key={role}>
                  <a href={entry.path} aria-current={portal === role ? 'page' : undefined}>
                    <span className="access-portal-name">{entry.label}</span>
                    <span className="access-portal-purpose">{entry.purpose}</span>
                  </a>
                </li>
              );
            })}
          </ul>
        </nav>
        <section className="access-pass" aria-labelledby="access-title">
          <div className="access-band">
            <div className="access-band-copy">
              <span className="access-product">Auction simulator</span>
              <h1 id="access-title">
                {registering ? 'Create bidder account' : (currentPortal?.heading ?? 'Sign in')}
              </h1>
            </div>
            <svg
              className="access-engraving"
              viewBox="0 0 160 140"
              aria-hidden="true"
              focusable="false"
            >
              {Array.from({ length: 16 }, (_, i) => (
                <ellipse
                  key={i}
                  cx="98"
                  cy="71"
                  rx="28"
                  ry="62"
                  transform={`rotate(${i * 11.25} 98 71)`}
                />
              ))}
              <circle cx="98" cy="71" r="5" />
            </svg>
          </div>
          <form className="access-form" onSubmit={submit} aria-labelledby="access-title">
            {registering && (
              <p className="access-description">
                An auctioneer or administrator can assign your account to an auction.
              </p>
            )}
            {(error || notice) && (
              <div className="error-banner" role="alert">
                {error || notice}
              </div>
            )}
            <div className="access-field">
              <label htmlFor="username">Username</label>
              <input
                ref={usernameField}
                id="username"
                name="username"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                autoComplete="username"
                autoCapitalize="none"
                spellCheck={false}
                required
                minLength={3}
                maxLength={32}
                pattern={'[A-Za-z0-9_\\-]+'}
                title="3–32 letters, digits, underscores or hyphens"
                aria-describedby={registering ? 'username-hint' : undefined}
                disabled={busy}
              />
              {registering && (
                <p className="access-hint" id="username-hint">
                  3–32 letters, digits, underscores or hyphens.
                </p>
              )}
            </div>
            <div className="access-field">
              <label htmlFor="password">Password</label>
              <input
                id="password"
                name="password"
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete={registering ? 'new-password' : 'current-password'}
                required
                minLength={registering ? 5 : 1}
                maxLength={registering ? 20 : 128}
                aria-describedby={registering ? 'password-hint' : undefined}
                disabled={busy}
              />
              {registering && (
                <p className="access-hint" id="password-hint">
                  Use 5–20 characters.
                </p>
              )}
            </div>
            <button className="button primary access-submit" type="submit" disabled={busy}>
              {busy ? 'Please wait…' : registering ? 'Create account' : 'Sign in'}
              <svg width="19" height="19" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
                <path
                  d="M4 12h15m-6-6 6 6-6 6"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.7"
                />
              </svg>
            </button>
          </form>
          {canRegister && (
            <div className="access-stub">
              <span>{registering ? 'Already registered?' : 'Need a bidder account?'}</span>
              <button type="button" onClick={switchMode} disabled={busy}>
                {registering ? 'Sign in instead' : 'Create an account'}
              </button>
            </div>
          )}
        </section>
      </main>
    </div>
  );
}
