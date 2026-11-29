import { useState } from 'react';
import type { FormEvent } from 'react';
import { request } from './api';
import type { Session } from './api';
import Brand from './Brand';
import './auth.css';

export default function AuthScreen({
  onAuthenticated,
  notice,
}: {
  onAuthenticated: (session: Session) => void;
  notice: string;
}) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      const session = await request<Session>('/auth/login', {
        method: 'POST',
        body: JSON.stringify({ username, password }),
      });
      setPassword('');
      onAuthenticated(session);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to continue. Please try again.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="access-page">
      <header className="access-bar">
        <Brand />
        <span className="access-project">HAN2601</span>
      </header>
      <main className="access-stage">
        <section className="access-pass" aria-labelledby="access-title">
          <div className="access-band">
            <div className="access-band-copy">
              <span className="access-product">Auction simulator</span>
              <h1 id="access-title">Experiment Lab</h1>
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
          <form
            action="/api/auth/login"
            method="post"
            className="access-form"
            onSubmit={submit}
            aria-labelledby="access-title"
          >
            {(error || notice) && (
              <div className="error-banner" role="alert">
                {error || notice}
              </div>
            )}
            <div className="access-field">
              <label htmlFor="username">Username</label>
              <input
                id="username"
                name="username"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                autoComplete="username"
                autoCorrect="off"
                autoCapitalize="none"
                enterKeyHint="next"
                spellCheck={false}
                required
                minLength={3}
                maxLength={32}
                pattern={'[A-Za-z0-9_\\-]+'}
                title="3–32 letters, digits, underscores or hyphens"
                disabled={busy}
              />
            </div>
            <div className="access-field">
              <label htmlFor="password">Password</label>
              <input
                id="password"
                name="password"
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete="current-password"
                enterKeyHint="done"
                required
                minLength={1}
                maxLength={128}
                disabled={busy}
              />
            </div>
            <button className="button primary access-submit" type="submit" disabled={busy}>
              {busy ? 'Signing in…' : 'Sign in'}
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
        </section>
      </main>
    </div>
  );
}
