import { useState } from 'react';
import type { RunStatus, RunSummary } from './api';
import { mechanismInfo } from './auction-options';

const day = new Intl.DateTimeFormat('en', { day: '2-digit', month: 'short', year: 'numeric' });

interface DirectoryProps {
  history: RunSummary[];
  loaded: boolean;
  isAdmin: boolean;
  isHost?: boolean;
  busy: boolean;
  onSelect: (id: string) => void;
  labels: Record<RunStatus, string>;
}

export default function RunDirectory({
  history,
  loaded,
  isAdmin,
  isHost = false,
  busy,
  onSelect,
  labels,
}: DirectoryProps) {
  const [query, setQuery] = useState('');
  const [status, setStatus] = useState<RunStatus | ''>('');
  const term = query.trim().toLowerCase();
  const records = history.filter(
    (run) =>
      (!status || run.status === status) &&
      (run.item_name.toLowerCase().includes(term) || run.id.toLowerCase().includes(term)),
  );
  const settled = history.filter((run) => run.status === 'settled').length;
  return (
    <section aria-label="Auction directory">
      <div className="directory-summary">
        <div className="lead-stat">
          <span>Unsettled runs</span>
          <strong>{loaded ? history.length - settled : '—'}</strong>
          <i aria-hidden="true" />
        </div>
        <div className="count-stat">
          <span>Settled</span>
          <strong>{loaded ? settled : '—'}</strong>
        </div>
        <div className="count-stat">
          <span>{isHost ? 'Hosted auctions' : isAdmin ? 'Listed runs' : 'Assigned runs'}</span>
          <strong>{loaded ? history.length : '—'}</strong>
        </div>
      </div>
      <section className="directory-list" aria-labelledby="directory-title">
        <div className="directory-heading">
          <h2 id="directory-title">{isAdmin ? 'Saved auctions' : 'Your auctions'}</h2>
        </div>
        {history.length > 0 && (
          <div className="directory-filters">
            <label>
              Find an auction
              <input
                type="search"
                value={query}
                placeholder="Item name or run ID"
                onChange={(e) => setQuery(e.target.value)}
              />
            </label>
            <label>
              Status
              <select value={status} onChange={(e) => setStatus(e.target.value as RunStatus | '')}>
                <option value="">All statuses</option>
                {(Object.entries(labels) as [RunStatus, string][]).map(([id, name]) => (
                  <option key={id} value={id}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
          </div>
        )}
        {!loaded ? (
          <p className="directory-empty" role="status">
            Loading auctions…
          </p>
        ) : history.length === 0 ? (
          <div className="directory-empty">
            <h3>{isAdmin || isHost ? 'No auctions yet' : 'No assigned auctions yet'}</h3>
            <p>
              {isHost
                ? 'Host an auction and assign its seats to registered bidders.'
                : isAdmin
                  ? 'Create an auction to configure your item and bidders.'
                  : 'An auctioneer can assign a seat to your account.'}
            </p>
          </div>
        ) : records.length === 0 ? (
          <div className="directory-empty">
            <h3>No matching auctions</h3>
            <button
              className="text-button"
              onClick={() => {
                setStatus('');
                setQuery('');
              }}
            >
              Clear filters
            </button>
          </div>
        ) : (
          <ul className="ticket-list">
            {records.map((item) => (
              <li key={item.id}>
                <button className="run-ticket" disabled={busy} onClick={() => onSelect(item.id)}>
                  <span className="ticket-id">
                    <span>Run ID</span>
                    <b>{item.id.slice(0, 8)}</b>
                  </span>
                  <span className="ticket-info">
                    <strong>{item.item_name}</strong>
                    <span className="ticket-meta">
                      {!isAdmin &&
                        !isHost &&
                        (item.kind === 'hosted' ? 'Manual · ' : 'Experiment · ')}
                      {mechanismInfo[item.mechanism]?.short ?? 'Sealed-bid'} ·{' '}
                      <time dateTime={item.created_at}>
                        {day.format(new Date(item.created_at))}
                      </time>
                    </span>
                  </span>
                  <span className={`state-badge ${item.status}`}>{labels[item.status]}</span>
                  <span className="ticket-action">
                    Open <span className="chevron" aria-hidden="true" />
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>
    </section>
  );
}
