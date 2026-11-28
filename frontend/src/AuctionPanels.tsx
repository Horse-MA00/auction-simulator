import { credits } from './api';
import type { BundleValue, Item, Run, User } from './api';
import { isOpenAuction, mechanismInfo, strategyInfo } from './auction-options';
import './auction-panels.css';

export function Metrics({ run, role }: { run: Run; role: User['role'] }) {
  const isAdmin = role === 'admin';
  const isHost = role === 'auctioneer';
  const showRevenue = !isHost || isOpenAuction(run.mechanism);
  const { results } = run;
  const kind = mechanismInfo[run.mechanism].kind;
  const isXor = kind === 'xor';
  const winner = run.bidders.find((bidder) => bidder.id === results?.winner_id);
  const winners = (results?.allocations ?? []).map(
    ({ bidder_id }) => run.bidders.find(({ id }) => id === bidder_id)?.name ?? bidder_id,
  );
  const surplus =
    results &&
    (isAdmin
      ? results.outcomes.filter(({ won }) => won).reduce((sum, outcome) => sum + outcome.utility, 0)
      : results.outcomes.reduce((sum, outcome) => sum + outcome.utility, 0));
  const hasPrice = !results && isOpenAuction(run.mechanism) && run.current_price != null;
  const primaryLabel = results
    ? isXor
      ? 'Winning bidders'
      : 'Winner'
    : hasPrice
      ? kind === 'english'
        ? 'Current price'
        : 'Clock price'
      : 'Responses collected';

  return (
    <dl
      className={`auction-metrics${isHost ? ' auction-metrics--host' : ''}`}
      aria-label="Auction results"
    >
      <div className="auction-metric auction-metric--primary">
        <dt>{primaryLabel}</dt>
        <dd className={results ? 'auction-metric__winner' : 'auction-metric__count'}>
          {results ? (
            (isXor ? winners.join(', ') : winner?.name) || 'No sale'
          ) : hasPrice ? (
            <>
              {credits(run.current_price ?? null)}
              <span> credits</span>
            </>
          ) : (
            <>
              {run.responded.length}
              <span> / {run.bidders.length}</span>
            </>
          )}
        </dd>
      </div>
      {showRevenue && (
        <div className="auction-metric">
          <dt>Seller revenue</dt>
          <dd>{results ? credits(results.revenue) : '—'}</dd>
          {results?.revenue != null && <small>credits</small>}
        </div>
      )}
      {!isHost && (
        <div className="auction-metric">
          <dt>{isAdmin ? (isXor ? 'Winners’ surplus' : 'Winner surplus') : 'Your surplus'}</dt>
          <dd>{surplus === null ? '—' : credits(surplus)}</dd>
          {surplus !== null && <small>credits</small>}
        </div>
      )}
    </dl>
  );
}

function bundleName(ids: string[], items: Item[]) {
  return ids.map((id) => items.find((item) => item.id === id)?.name ?? id).join(' + ');
}

function PackageBids({ bids, items }: { bids: BundleValue[]; items: Item[] }) {
  return (
    <ul className="auction-package-bids">
      {bids.map(({ item_ids, amount }) => (
        <li key={item_ids.join(',')}>
          <span>{bundleName(item_ids, items)}</span>
          {' · '}
          <strong>{credits(amount)}</strong>
        </li>
      ))}
    </ul>
  );
}

export function BidderResults({ run, user }: { run: Run; user: User }) {
  const isXor = run.mechanism === 'xor_combinatorial';
  const isCommon = run.value_model === 'common_value_average';
  const isEnglish = run.mechanism === 'english_auction';
  const isClock = run.mechanism === 'japanese_auction' || run.mechanism === 'dutch_auction';
  const items = run.items ?? [];
  const headings = [
    'Bidder',
    ...(isXor ? [] : [isCommon ? 'Private signal' : 'Valuation']),
    'Budget',
    isXor ? 'Package bids' : isClock ? 'Status' : isEnglish ? 'Latest bid' : 'Bid',
    ...(isXor ? ['Allocation'] : []),
    ...(isCommon && run.results ? ['Realized value'] : []),
    'Payment',
    'Surplus',
  ];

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
            {headings.map((heading) => (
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
            const allocation = run.results?.allocations?.find(
              ({ bidder_id }) => bidder_id === bidder.id,
            );
            const packages = canRead ? run.package_bids?.[bidder.id] : undefined;
            let bid = 'Private';
            if (isClock) {
              bid = run.results
                ? run.results.winner_id === bidder.id
                  ? 'Won'
                  : '—'
                : run.active_bidders
                  ? run.active_bidders.includes(bidder.id)
                    ? 'Active'
                    : 'Exited'
                  : 'Waiting';
            } else if (isEnglish) {
              bid = amount == null ? '—' : credits(amount);
            } else if (canRead) {
              if (result) bid = result.bid === null ? 'Abstained' : credits(result.bid);
              else if (amount !== undefined) bid = credits(amount);
              else bid = run.responded.includes(bidder.id) ? 'Abstained' : 'Waiting';
            }
            const won = result?.won || allocation != null;
            return (
              <tr key={bidder.id} className={won ? 'auction-table__winner' : undefined}>
                <th scope="row">
                  <span className="auction-table__name">{bidder.name}</span>
                  {owned && <small className="auction-bidder-badge">YOURS</small>}
                  {won && <small className="auction-bidder-badge won">WINNER</small>}
                  {isEnglish && run.leader_id === bidder.id && !run.results && (
                    <small className="auction-bidder-badge">LEADING</small>
                  )}
                  {canRead && run.kind !== 'hosted' && bidder.strategy && (
                    <small className="auction-table__strategy">
                      {strategyInfo[bidder.strategy]?.label}
                    </small>
                  )}
                </th>
                {!isXor && (
                  <td>
                    {canRead
                      ? credits(isCommon ? (bidder.signal ?? null) : bidder.valuation)
                      : 'Private'}
                  </td>
                )}
                <td>{canRead ? credits(bidder.budget) : 'Private'}</td>
                <td className="auction-table__bid">
                  {packages?.length ? <PackageBids bids={packages} items={items} /> : bid}
                </td>
                {isXor && <td>{allocation ? bundleName(allocation.item_ids, items) : '—'}</td>}
                {isCommon && run.results && (
                  <td>{result ? credits(result.valuation) : 'Private'}</td>
                )}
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
