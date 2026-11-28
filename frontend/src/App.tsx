import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, credits, humanize, request, SESSION_EXPIRED, setCsrfToken } from './api';
import type { AuctionEvent, BidderAction, Run, RunConfig, RunSummary, Session, User } from './api';
import AuthScreen from './AuthScreen';
import Brand from './Brand';
import { Metrics, BidderResults } from './AuctionPanels';
import { Setup } from './AuctionSetup';
import { ManualAction } from './ManualAction';
import { isOpenAuction, mechanismInfo } from './auction-options';
import { portalForRole, portalFromPath, portals } from './portals';
import RunDirectory from './RunDirectory';

const statusLabel: Record<Run['status'], string> = {
  created: 'Ready to open',
  collecting: 'Collecting bids',
  closed: 'Ready to settle',
  settled: 'Settled',
};
const errorText = (error: unknown) =>
  error instanceof Error ? error.message : 'Something went wrong. Please try again.';

function describeEvent(event: AuctionEvent): string {
  const payload = event.payload;
  if (typeof payload.reason === 'string') return payload.reason;
  if (typeof payload.message === 'string') return payload.message;
  if (event.payload.redacted === true)
    return 'Private bidder message recorded. Details are not visible to this account.';
  const fields = Object.entries(payload)
    .filter(([key]) => !['bidders', 'results', 'outcomes', 'config'].includes(key))
    .slice(0, 3);
  return (
    fields
      .map(
        ([key, value]) =>
          `${humanize(key)}: ${typeof value === 'object' ? JSON.stringify(value) : String(value)}`,
      )
      .join(' · ') || 'State transition recorded by the receiver.'
  );
}

export default function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState('');
  const [logoutBusy, setLogoutBusy] = useState(false);
  const authenticate = useCallback((next: Session) => {
    setCsrfToken(next.csrf_token);
    setSession(next);
    setNotice('');
  }, []);

  useEffect(() => {
    let active = true;
    request<Session>('/auth/me')
      .then((next) => {
        if (active) authenticate(next);
      })
      .catch((cause) => {
        if (active && !(cause instanceof ApiError && cause.status === 401))
          setNotice(`Cannot reach the backend. ${errorText(cause)}`);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    const expired = () => {
      setCsrfToken('');
      setSession(null);
      setNotice('Your session has expired. Please sign in again.');
    };
    window.addEventListener(SESSION_EXPIRED, expired);
    return () => {
      active = false;
      window.removeEventListener(SESSION_EXPIRED, expired);
      setCsrfToken('');
    };
  }, [authenticate]);

  async function logout() {
    setLogoutBusy(true);
    try {
      await request<{ ok: boolean }>('/auth/logout', { method: 'POST' });
      setCsrfToken('');
      setSession(null);
      setNotice('');
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 401) {
        setCsrfToken('');
        setSession(null);
        setNotice('');
      } else setNotice(`Sign-out failed. ${errorText(cause)}`);
    } finally {
      setLogoutBusy(false);
    }
  }

  if (loading)
    return (
      <div className="session-loading" role="status">
        Loading your workspace…
      </div>
    );
  if (!session) return <AuthScreen onAuthenticated={authenticate} notice={notice} />;
  const requestedPortal = portalFromPath(window.location.pathname);
  if (requestedPortal && requestedPortal !== session.user.role) {
    const entry = portals[session.user.role];
    return (
      <div className="access-page">
        <header className="access-bar">
          <Brand />
        </header>
        <main className="access-stage">
          <section className="access-pass" aria-labelledby="portal-mismatch">
            <div className="access-band">
              <h1 id="portal-mismatch">Choose your entrance</h1>
            </div>
            <div className="access-form">
              <p>
                {session.user.username} has access to {entry.label}.
              </p>
              {notice && <p role="alert">{notice}</p>}
              <a className="button primary" href={portalForRole(session.user.role)}>
                Open {entry.label}
              </a>
              <button className="button quiet" disabled={logoutBusy} onClick={() => void logout()}>
                Sign out
              </button>
            </div>
          </section>
        </main>
      </div>
    );
  }
  return (
    <Workbench
      key={session.user.id}
      session={session}
      onLogout={() => void logout()}
      logoutBusy={logoutBusy}
      sessionNotice={notice}
    />
  );
}

function Workbench({
  session,
  onLogout,
  logoutBusy,
  sessionNotice,
}: {
  session: Session;
  onLogout: () => void;
  logoutBusy: boolean;
  sessionNotice: string;
}) {
  const isAdmin = session.user.role === 'admin';
  const isHost = session.user.role === 'auctioneer';
  const isOperator = isAdmin || isHost;
  const [page, setPage] = useState<'directory' | 'setup' | 'run'>('directory');
  const [historyLoaded, setHistoryLoaded] = useState(false);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const [users, setUsers] = useState<User[]>([]);
  const [run, setRun] = useState<Run | null>(null);
  const [history, setHistory] = useState<RunSummary[]>([]);
  const [events, setEvents] = useState<AuctionEvent[]>([]);
  const [busy, setBusy] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [error, setError] = useState('');
  const [connection, setConnection] = useState<'connecting' | 'live' | 'polling'>('connecting');
  const [replay, setReplay] = useState<Run | null>(null);
  const [replayThrough, setReplayThrough] = useState<number | null>(null);
  const [replayLoading, setReplayLoading] = useState(false);
  const activeId = useRef<string | null>(null);
  const replayRequest = useRef(0);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      activeId.current = null;
      ++replayRequest.current;
    };
  }, []);

  const refreshHistory = useCallback(async () => {
    const response = await request<{ runs: RunSummary[] }>('/runs');
    if (mounted.current) {
      setHistory(response.runs);
      setHistoryLoaded(true);
    }
  }, []);
  useEffect(() => {
    refreshHistory().catch((e) => setError(`Cannot reach the backend. ${errorText(e)}`));
    if (isAdmin)
      request<{ users: User[] }>('/admin/users')
        .then((response) => {
          if (mounted.current) setUsers(response.users);
        })
        .catch((cause) => setError(errorText(cause)));
  }, [refreshHistory, isAdmin]);
  useEffect(() => {
    const timer = setInterval(() => {
      void refreshHistory().catch(() => {});
      if (isAdmin)
        void request<{ users: User[] }>('/admin/users')
          .then((response) => {
            if (mounted.current) setUsers(response.users);
          })
          .catch(() => {});
    }, 5000);
    return () => clearInterval(timer);
  }, [refreshHistory, isAdmin]);

  const refresh = useCallback(async (id: string) => {
    const [next, log] = await Promise.all([
      request<Run>(`/runs/${id}`),
      request<{ events: AuctionEvent[] }>(`/runs/${id}/events`),
    ]);
    if (activeId.current !== id) return;
    setRun((old) => (old?.id === id && old.event_count > next.event_count ? old : next));
    setEvents((old) => ((old.at(-1)?.seq ?? 0) > (log.events.at(-1)?.seq ?? 0) ? old : log.events));
    setHistory((old) =>
      old.map((item) => (item.id === id ? { ...item, status: next.status } : item)),
    );
  }, []);

  const runId = run?.id;
  useEffect(() => {
    if (!runId) return;
    let stopped = false;
    let socket: WebSocket | null = null;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let delay = 1000;
    let after = 0;
    function connect() {
      if (stopped) return;
      setConnection('connecting');
      const protocol = window.location.protocol === 'https:' ? 'wss' : 'ws';
      socket = new WebSocket(
        `${protocol}://${window.location.host}/api/runs/${runId}/ws?after=${after}`,
      );
      socket.onopen = () => {
        if (!stopped) {
          setConnection('live');
          delay = 1000;
        }
      };
      socket.onmessage = (event) => {
        if (stopped) return;
        try {
          const message = JSON.parse(event.data) as { type: string; events?: AuctionEvent[] };
          if (message.type === 'events' && message.events?.length) {
            after = Math.max(after, ...message.events.map((item) => item.seq));
            void refresh(runId!).catch(() => {});
          }
        } catch {
          /* REST refresh remains available if a stream packet is malformed. */
        }
      };
      socket.onclose = () => {
        if (!stopped) {
          setConnection('polling');
          retry = setTimeout(connect, delay);
          delay = Math.min(delay * 2, 10000);
        }
      };
      socket.onerror = () => socket?.close();
    }
    connect();
    const poll = setInterval(() => void refresh(runId).catch(() => {}), 3000);
    return () => {
      stopped = true;
      clearTimeout(retry);
      clearInterval(poll);
      socket?.close();
    };
  }, [runId, refresh]);

  function leaveRun(destination: 'directory' | 'setup') {
    setPlaying(false);
    setRun(null);
    setReplay(null);
    setReplayThrough(null);
    setReplayLoading(false);
    setEvents([]);
    setError('');
    activeId.current = null;
    ++replayRequest.current;
    setPage(destination);
    headingRef.current?.focus();
  }

  async function create(config: RunConfig, bidderUsernames?: Record<string, string>) {
    if (!isOperator) return;
    setBusy(true);
    setError('');
    setPlaying(false);
    try {
      const next = await request<Run>(isHost ? '/host/runs' : '/runs', {
        method: 'POST',
        body: JSON.stringify(isHost ? { config, bidder_usernames: bidderUsernames } : config),
      });
      if (!mounted.current) return;
      activeId.current = next.id;
      setRun(next);
      setPage('run');
      headingRef.current?.focus();
      setEvents([]);
      setReplay(null);
      setReplayThrough(null);
      setReplayLoading(false);
      ++replayRequest.current;
      await Promise.all([refresh(next.id), refreshHistory()]);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  async function select(id: string) {
    setBusy(true);
    setError('');
    setPlaying(false);
    setRun(null);
    setEvents([]);
    setReplay(null);
    setReplayThrough(null);
    setReplayLoading(false);
    ++replayRequest.current;
    activeId.current = id;
    setPage('run');
    headingRef.current?.focus();
    try {
      await refresh(id);
    } catch (e) {
      setPage('directory');
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  const progressRun = useCallback(
    async (action: 'advance' | 'execute') => {
      const id = activeId.current;
      if (!id || !isOperator || (action === 'execute' && !isAdmin)) return;
      setBusy(true);
      setError('');
      try {
        const next = await request<Run>(`/runs/${id}/${action}`, { method: 'POST' });
        if (activeId.current !== id) return;
        setRun(next);
        if (next.status === 'settled') setPlaying(false);
        await refresh(id);
      } catch (e) {
        setError(errorText(e));
        setPlaying(false);
      } finally {
        setBusy(false);
      }
    },
    [refresh, isAdmin, isOperator],
  );

  async function submitAction(action: BidderAction) {
    const id = activeId.current;
    if (!id || isOperator || busy) return;
    setBusy(true);
    setError('');
    try {
      const next = await request<Run>(`/runs/${id}/actions`, {
        method: 'POST',
        body: JSON.stringify(action),
      });
      if (activeId.current !== id) return;
      setRun(next);
      await refresh(id);
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (!playing || busy || !run || run.status === 'settled' || replayThrough !== null) return;
    const timer = setTimeout(() => void progressRun('advance'), 600);
    return () => clearTimeout(timer);
  }, [playing, busy, run, replayThrough, progressRun]);

  async function seek(through: number) {
    if (!run) return;
    setPlaying(false);
    setReplayThrough(through);
    setReplay(null);
    setReplayLoading(true);
    const revision = ++replayRequest.current;
    const id = run.id;
    try {
      const result = await request<Run>(`/runs/${id}/replay?through=${through}`);
      if (revision === replayRequest.current && activeId.current === id) {
        setReplay(result);
        setError('');
      }
    } catch (e) {
      if (revision === replayRequest.current) {
        setError(errorText(e));
        setReplayThrough(null);
        setReplay(null);
      }
    } finally {
      if (revision === replayRequest.current) setReplayLoading(false);
    }
  }

  const shown = replayThrough !== null ? replay : run;
  const visibleEvents = events.filter(
    (event) => replayThrough === null || event.seq <= replayThrough,
  );
  const replayMax = events.at(-1)?.seq ?? run?.event_count ?? 0;
  const phases: Run['status'][] = ['created', 'collecting', 'closed', 'settled'];
  const heading =
    page === 'directory'
      ? isAdmin
        ? 'Auction experiments'
        : isHost
          ? 'Hosted auctions'
          : 'Assigned auctions'
      : page === 'setup'
        ? isHost
          ? 'Host a new auction'
          : 'New experiment'
        : (run?.item_name ?? 'Opening auction…');
  return (
    <div className="workspace">
      <a href="#workspace-heading" className="skip-link">
        Skip to workspace
      </a>
      <header className="masthead">
        <Brand />
        <div className="account-menu">
          <span className="account-name">
            {session.user.username}
            <small>{isAdmin ? 'Administrator' : isHost ? 'Auctioneer' : 'Participant'}</small>
          </span>
          <button className="button quiet" disabled={logoutBusy || busy} onClick={onLogout}>
            {logoutBusy ? 'Signing out…' : 'Sign out'}
          </button>
        </div>
      </header>
      <div className="app-shell">
        <aside className="sidebar">
          <div className="sidebar-caption">Workspace</div>
          <nav aria-label="Workspace" className="work-nav">
            <button
              aria-current={page === 'directory' ? 'page' : undefined}
              disabled={busy}
              onClick={() => leaveRun('directory')}
            >
              <span aria-hidden="true" className="nav-icon list-icon" />
              Auction runs
            </button>
            {isOperator && (
              <button
                aria-current={page === 'setup' ? 'page' : undefined}
                disabled={busy}
                onClick={() => leaveRun('setup')}
              >
                <span aria-hidden="true" className="nav-icon plus-icon" />
                {isHost ? 'New hosted auction' : 'New experiment'}
              </button>
            )}
          </nav>
          {page === 'run' && run && (
            <div className="rail-scope">
              <span className="sidebar-caption">Selected auction</span>
              <strong>{run.item_name}</strong>
              <span className="mono">#{run.id.slice(0, 8)}</span>
            </div>
          )}
          {page === 'run' && history.length > 1 && (
            <nav className="rail-recent" aria-label="Other recent auctions">
              <span className="sidebar-caption">Other recent auctions</span>
              {history
                .filter((item) => item.id !== activeId.current)
                .slice(0, 4)
                .map((item) => (
                  <button key={item.id} disabled={busy} onClick={() => void select(item.id)}>
                    {item.item_name}
                  </button>
                ))}
            </nav>
          )}
          <div className="rail-footer">
            HAN2601<span>Generic Auction Simulator</span>
          </div>
        </aside>
        <main className="work-main">
          <div className="workspace-content">
            <header className="page-header">
              <div>
                {page === 'run' && run && (
                  <div className="section-label">
                    {replayThrough !== null ? 'REPLAY SNAPSHOT' : 'Auction run'} · #
                    {run.id.slice(0, 8)}
                  </div>
                )}
                <h1 id="workspace-heading" ref={headingRef} tabIndex={-1}>
                  {heading}
                </h1>
              </div>
              {page === 'directory' && isOperator && (
                <button
                  className="button primary"
                  disabled={busy}
                  onClick={() => leaveRun('setup')}
                >
                  {isHost ? 'Host an auction' : 'Create an auction'}
                </button>
              )}
            </header>
            {(error || sessionNotice) && (
              <div className="error-banner" role="alert">
                {error || sessionNotice}
              </div>
            )}
            {page === 'directory' ? (
              <RunDirectory
                history={history}
                loaded={historyLoaded}
                isAdmin={isAdmin}
                isHost={isHost}
                busy={busy}
                onSelect={select}
                labels={statusLabel}
              />
            ) : page === 'setup' && isOperator ? (
              <div className="setup-layout">
                <Setup
                  onCreate={(config, bidderUsernames) => void create(config, bidderUsernames)}
                  hosted={isHost}
                  busy={busy}
                  users={users}
                />
              </div>
            ) : !run ? (
              <p className="notice" role="status">
                Loading auction…
              </p>
            ) : (
              <div className="run-layout">
                <section className="panel auction-panel" aria-label="Auction controls and results">
                  <div className="run-ticket-head">
                    <div>
                      <span className="section-label">Mechanism</span>
                      <strong>{mechanismInfo[run.mechanism].label}</strong>
                    </div>
                    {run.mechanism === 'xor_combinatorial' ? (
                      <div>
                        <span className="section-label">Items on offer</span>
                        <strong>{(run.items ?? []).map(({ name }) => name).join(', ')}</strong>
                        {run.reserve_price > 0 && (
                          <small>Package reserve {credits(run.reserve_price)} credits</small>
                        )}
                      </div>
                    ) : (
                      <div>
                        <span className="section-label">Reserve price</span>
                        <strong>{credits(run.reserve_price)} credits</strong>
                      </div>
                    )}
                    <span className={`state-badge ${shown?.status ?? ''}`}>
                      {shown
                        ? isOpenAuction(shown.mechanism) && shown.status === 'collecting'
                          ? `Bidding · round ${shown.round}`
                          : statusLabel[shown.status]
                        : 'Loading snapshot…'}
                    </span>
                  </div>
                  <div className="phase-track" aria-label="Auction progress">
                    {phases.map((phase, index) => (
                      <div
                        className={shown && phases.indexOf(shown.status) >= index ? 'reached' : ''}
                        aria-current={shown?.status === phase ? 'step' : undefined}
                        key={phase}
                      >
                        <span>{index + 1}</span>
                        {['Ready', 'Bidding', 'Closed', 'Settled'][index]}
                      </div>
                    ))}
                  </div>
                  <div className="run-actions">
                    <div className="stream-label">
                      <span className={connection === 'live' ? 'live-dot' : 'waiting-dot'} />
                      {connection === 'live'
                        ? 'Event stream connected'
                        : connection === 'polling'
                          ? 'Refreshing via REST · reconnecting'
                          : 'Connecting event stream…'}
                    </div>
                    {isAdmin && (
                      <div className="button-group">
                        <button
                          className="button secondary"
                          disabled={
                            busy || playing || run.status === 'settled' || replayThrough !== null
                          }
                          onClick={() => void progressRun('advance')}
                        >
                          Step once →
                        </button>
                        <button
                          className="button primary"
                          disabled={
                            run.status === 'settled' || replayThrough !== null || (busy && !playing)
                          }
                          onClick={() => setPlaying((value) => !value)}
                        >
                          {playing ? 'Pause' : 'Auto-play'}
                        </button>
                        {isOpenAuction(run.mechanism) && (
                          <button
                            className="button secondary"
                            disabled={
                              busy || playing || run.status === 'settled' || replayThrough !== null
                            }
                            onClick={() => void progressRun('execute')}
                          >
                            Run to end
                          </button>
                        )}
                      </div>
                    )}
                    {isHost &&
                      run.status !== 'settled' &&
                      (run.next_actor === 'auctioneer' ? (
                        <button
                          className="button primary"
                          disabled={busy || replayThrough !== null}
                          onClick={() => void progressRun('advance')}
                        >
                          {run.status === 'created'
                            ? 'Open bidding'
                            : run.status === 'closed'
                              ? 'Settle auction'
                              : 'Advance auction'}
                        </button>
                      ) : (
                        <p aria-live="polite">Waiting for the next bidder</p>
                      ))}
                  </div>
                  {!isOperator && replayThrough === null && run.kind === 'hosted' && (
                    <ManualAction
                      run={run}
                      user={session.user}
                      busy={busy}
                      onSubmit={submitAction}
                    />
                  )}
                  {shown && (
                    <>
                      <Metrics run={shown} role={session.user.role} />
                      <BidderResults run={shown} user={session.user} />
                    </>
                  )}
                  {replayLoading && (
                    <p className="empty-events" role="status">
                      Loading state at event {replayThrough}…
                    </p>
                  )}
                  <p className="observer-note">
                    {isAdmin
                      ? 'Administrator view: all submitted actions, private bidder values and results are visible.'
                      : isHost
                        ? 'Auctioneer view: follow public actions and the outcome. Sealed bids and private payments are hidden.'
                        : isOpenAuction(run.mechanism)
                          ? 'Participant view: this auction’s public actions are visible. Private values and budgets are limited to your assigned bidders.'
                          : 'Participant view: your assigned bidders’ private values, bids and payments are visible.'}
                  </p>
                </section>

                {run.status === 'settled' && (
                  <section className="panel replay-panel">
                    <div>
                      <h3>Replay this auction</h3>
                      <p>Inspect the state after each recorded event.</p>
                    </div>
                    <div className="replay-control">
                      <label htmlFor="replay">
                        Event <strong>{replayThrough ?? replayMax}</strong> / {replayMax}
                      </label>
                      <input
                        id="replay"
                        type="range"
                        min={events[0]?.seq ?? 1}
                        max={replayMax}
                        value={replayThrough ?? replayMax}
                        onChange={(e) => void seek(Number(e.target.value))}
                      />
                      <button
                        className="text-button"
                        onClick={() => {
                          ++replayRequest.current;
                          setReplay(null);
                          setReplayThrough(null);
                          setReplayLoading(false);
                        }}
                      >
                        Return to final result
                      </button>
                    </div>
                    <a
                      className="button secondary"
                      href={`/api/runs/${run.id}/export`}
                      download={`auction-${run.id}.json`}
                    >
                      Export JSON
                    </a>
                  </section>
                )}

                <section className="panel event-panel">
                  <div className="panel-heading">
                    <div>
                      <h2>Event history</h2>
                    </div>
                    <span className="event-total">
                      {visibleEvents.length} {visibleEvents.length === 1 ? 'event' : 'events'}
                    </span>
                  </div>
                  <ol className="event-log">
                    {visibleEvents.map((event) => (
                      <li key={event.seq}>
                        <span className="event-number">{String(event.seq).padStart(2, '0')}</span>
                        <div className="event-content">
                          <div>
                            <strong>{humanize(event.type)}</strong>
                            <span className="event-actor">{event.actor}</span>
                            {isOpenAuction(run.mechanism) && (
                              <span className="event-actor">Round {event.round}</span>
                            )}
                          </div>
                          <p>{describeEvent(event)}</p>
                        </div>
                        <time dateTime={event.created_at}>
                          {new Date(event.created_at).toLocaleTimeString(undefined, {
                            hour: '2-digit',
                            minute: '2-digit',
                            second: '2-digit',
                          })}
                        </time>
                      </li>
                    ))}
                  </ol>
                  {visibleEvents.length === 0 && (
                    <p className="empty-events">No messages recorded at this point.</p>
                  )}
                </section>
              </div>
            )}
          </div>
        </main>
      </div>
    </div>
  );
}
