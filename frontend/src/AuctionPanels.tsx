import { useState } from 'react';
import type { FormEvent } from 'react';
import { credits } from './api';
import type { Bidder, MechanismName, Run, RunConfig, User } from './api';
import './auction-panels.css';

export const mechanismInfo: Record<
  MechanismName,
  { label: string; short: string; heading: [string, string]; settlement: string }
> = {
  first_price_sealed_bid: {
    label: 'First-price sealed-bid',
    short: 'First-price',
    heading: ['First-price', 'sealed-bid'],
    settlement:
      'The highest bid at or above the reserve wins and pays its own bid. Everyone else pays nothing. Ties follow the bidder order.',
  },
  second_price_sealed_bid: {
    label: 'Second-price sealed-bid',
    short: 'Second-price',
    heading: ['Second-price', 'sealed-bid'],
    settlement:
      'The highest bid at or above the reserve wins and pays the higher of the reserve and the next-highest bid. Everyone else pays nothing. Ties follow the bidder order.',
  },
  all_pay_sealed_bid: {
    label: 'All-pay sealed-bid',
    short: 'All-pay',
    heading: ['All-pay', 'sealed-bid'],
    settlement:
      'The highest bid at or above the reserve wins. Every bidder pays its own bid, including losing bids and bids when there is no sale. Abstaining bidders pay nothing. Ties follow the bidder order.',
  },
};

export function RulesTicket({ mechanism }: { mechanism: MechanismName }) {
  const info = mechanismInfo[mechanism];
  return (
    <aside className="rules-ticket" aria-live="polite">
      <div className="rules-head">
        <span className="section-label">Auction rules</span>
        <h2>
          {info.heading[0]}
          <br />
          {info.heading[1]}
        </h2>
      </div>
      <dl className="rule-facts">
        <div>
          <dt>Format</dt>
          <dd>Single item</dd>
        </div>
        <div>
          <dt>Bidding rounds</dt>
          <dd>1</dd>
        </div>
        <div>
          <dt>Strategy</dt>
          <dd>80% of valuation</dd>
        </div>
      </dl>
      <div className="rules-stub">
        <strong>Settlement</strong>
        <p>{info.settlement}</p>
      </div>
    </aside>
  );
}

const defaults: RunConfig = {
  item_name: 'GPU time allocation',
  reserve_price: 400,
  mechanism: 'first_price_sealed_bid',
  bidders: [
    { id: 'bidder_1', name: 'Aster', valuation: 1000, budget: 1000 },
    { id: 'bidder_2', name: 'Birch', valuation: 900, budget: 1000 },
    { id: 'bidder_3', name: 'Cedar', valuation: 1200, budget: 1500 },
  ],
};

export function Setup({
  onCreate,
  busy,
  users,
}: {
  onCreate: (config: RunConfig) => void;
  busy: boolean;
  users: User[];
}) {
  const [config, setConfig] = useState<RunConfig>(defaults);

  function updateBidder(index: number, change: Partial<Bidder>) {
    setConfig((previous) => ({
      ...previous,
      bidders: previous.bidders.map((bidder, i) =>
        i === index ? { ...bidder, ...change } : bidder,
      ),
    }));
  }

  function addBidder() {
    setConfig((previous) => {
      const next =
        Math.max(...previous.bidders.map((bidder) => Number(bidder.id.split('_')[1]))) + 1;
      return {
        ...previous,
        bidders: [
          ...previous.bidders,
          { id: `bidder_${next}`, name: `Bidder ${next}`, valuation: 1000, budget: 1000 },
        ],
      };
    });
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    onCreate(config);
  }

  return (
    <>
      <form className="panel auction-setup" onSubmit={submit}>
        <h2>Set up an auction</h2>
        <div className="auction-setup__fields">
          <label>
            Item name
            <input
              required
              maxLength={120}
              value={config.item_name}
              disabled={busy}
              onChange={(e) => setConfig({ ...config, item_name: e.target.value })}
            />
          </label>
          <label>
            Reserve price <small>credits</small>
            <input
              type="number"
              min="0"
              max="1000000000"
              step="1"
              required
              value={config.reserve_price}
              disabled={busy}
              onChange={(e) => setConfig({ ...config, reserve_price: Number(e.target.value) })}
            />
          </label>
          <label className="auction-setup__format">
            Auction format
            <select
              value={config.mechanism}
              disabled={busy}
              onChange={(e) => setConfig({ ...config, mechanism: e.target.value as MechanismName })}
            >
              {(Object.keys(mechanismInfo) as MechanismName[]).map((name) => (
                <option key={name} value={name}>
                  {mechanismInfo[name].label}
                </option>
              ))}
            </select>
          </label>
        </div>

        <div className="roster-heading">
          <h3>Scripted bidders</h3>
          <button
            type="button"
            className="button secondary"
            onClick={addBidder}
            disabled={config.bidders.length >= 8 || busy}
          >
            + Add bidder
          </button>
        </div>
        <p className="roster-rule">
          Each bidder offers 80% of its valuation in whole credits and abstains if its budget is too
          low.
        </p>
        <div className="roster-list">
          {config.bidders.map((bidder, index) => (
            <fieldset className="roster-ticket" key={bidder.id} disabled={busy}>
              <legend className="auction-visually-hidden">Bidder {index + 1}</legend>
              <div className="roster-ticket__stub" aria-hidden="true">
                <span>Bidder</span>
                <b>{String(index + 1).padStart(2, '0')}</b>
              </div>
              <div className="roster-ticket__fields">
                <label className="roster-name">
                  Name
                  <input
                    aria-label={`Bidder ${index + 1} name`}
                    required
                    maxLength={60}
                    value={bidder.name}
                    onChange={(e) => updateBidder(index, { name: e.target.value })}
                  />
                </label>
                <label>
                  Valuation
                  <input
                    aria-label={`Bidder ${index + 1} valuation`}
                    type="number"
                    min="1"
                    max="1000000000"
                    step="1"
                    required
                    value={bidder.valuation}
                    onChange={(e) => updateBidder(index, { valuation: Number(e.target.value) })}
                  />
                </label>
                <label>
                  Budget
                  <input
                    aria-label={`Bidder ${index + 1} budget`}
                    type="number"
                    min="0"
                    max="1000000000"
                    step="1"
                    required
                    value={bidder.budget}
                    onChange={(e) => updateBidder(index, { budget: Number(e.target.value) })}
                  />
                </label>
                <label className="roster-owner">
                  Assigned account
                  <select
                    aria-label={`Bidder ${index + 1} account`}
                    value={bidder.owner_user_id ?? ''}
                    onChange={(e) => updateBidder(index, { owner_user_id: e.target.value || null })}
                  >
                    <option value="">Unassigned · administrator only</option>
                    {users.map((user) => (
                      <option key={user.id} value={user.id}>
                        {user.username}
                        {user.role === 'admin' ? ' (admin)' : ''}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <button
                className="roster-remove"
                type="button"
                aria-label={`Remove bidder ${index + 1}`}
                title={`Remove bidder ${index + 1}`}
                disabled={config.bidders.length <= 2 || busy}
                onClick={() =>
                  setConfig({ ...config, bidders: config.bidders.filter((_, i) => i !== index) })
                }
              >
                <svg
                  aria-hidden="true"
                  width="18"
                  height="18"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.7"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  <path d="M4 7h16M9 7V4h6v3M6.5 7l1 13h9l1-13M10 10.5v6M14 10.5v6" />
                </svg>
              </button>
            </fieldset>
          ))}
        </div>
        <div className="auction-setup__submit">
          <span>{config.bidders.length} bidders</span>
          <button className="button primary" type="submit" disabled={busy}>
            {busy ? 'Creating…' : 'Create auction →'}
          </button>
        </div>
      </form>
      <RulesTicket mechanism={config.mechanism} />
    </>
  );
}

export function Metrics({ run, isAdmin }: { run: Run; isAdmin: boolean }) {
  const { results } = run;
  const winner = run.bidders.find((bidder) => bidder.id === results?.winner_id);
  const surplus =
    results &&
    (isAdmin
      ? (results.outcomes.find((outcome) => outcome.won)?.utility ?? 0)
      : results.outcomes.reduce((sum, outcome) => sum + outcome.utility, 0));

  return (
    <dl className="auction-metrics" aria-label="Auction results">
      <div className="auction-metric auction-metric--primary">
        <dt>{results ? 'Winner' : 'Responses collected'}</dt>
        <dd className={results ? 'auction-metric__winner' : 'auction-metric__count'}>
          {results ? (
            (winner?.name ?? 'No sale')
          ) : (
            <>
              {run.responded.length}
              <span> / {run.bidders.length}</span>
            </>
          )}
        </dd>
      </div>
      <div className="auction-metric">
        <dt>Seller revenue</dt>
        <dd>{results ? credits(results.revenue) : '—'}</dd>
        {results?.revenue != null && <small>credits</small>}
      </div>
      <div className="auction-metric">
        <dt>{isAdmin ? 'Winner surplus' : 'Your surplus'}</dt>
        <dd>{surplus === null ? '—' : credits(surplus)}</dd>
        {surplus !== null && <small>credits</small>}
      </div>
    </dl>
  );
}

export function BidderResults({ run, user }: { run: Run; user: User }) {
  return (
    <div
      className="auction-table-scroll"
      role="region"
      aria-label="Bidder results in credits"
      tabIndex={0}
    >
      <table className="auction-table">
        <caption className="auction-visually-hidden">Bidder results, in credits</caption>
        <thead>
          <tr>
            {['Bidder', 'Valuation', 'Budget', 'Bid', 'Payment', 'Surplus'].map((heading) => (
              <th scope="col" key={heading}>
                {heading}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {run.bidders.map((bidder) => {
            const result = run.results?.outcomes.find((outcome) => outcome.bidder_id === bidder.id);
            const owned = bidder.owner_user_id === user.id;
            const canRead = user.role === 'admin' || owned;
            const amount = run.bids?.[bidder.id];
            let bid = 'Private';
            if (canRead) {
              if (result) bid = result.bid === null ? 'Abstained' : credits(result.bid);
              else if (amount !== undefined) bid = credits(amount);
              else bid = run.responded.includes(bidder.id) ? 'Abstained' : 'Waiting';
            }
            return (
              <tr key={bidder.id} className={result?.won ? 'auction-table__winner' : undefined}>
                <th scope="row">
                  <span className="auction-table__name">{bidder.name}</span>
                  {owned && <small className="auction-bidder-badge">YOURS</small>}
                  {result?.won && <small className="auction-bidder-badge won">WINNER</small>}
                </th>
                <td>{canRead ? credits(bidder.valuation) : 'Private'}</td>
                <td>{canRead ? credits(bidder.budget) : 'Private'}</td>
                <td className="auction-table__bid">{bid}</td>
                <td>{canRead ? (result ? credits(result.payment) : '—') : 'Private'}</td>
                <td>{canRead ? (result ? credits(result.utility) : '—') : 'Private'}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
