import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { credits } from './api';
import type { BidderAction, BidderView, Run, User } from './api';
import { mechanismInfo } from './auction-options';
import './manual-action.css';

interface Props {
  run: Run;
  user: User;
  busy: boolean;
  onSubmit: (action: BidderAction) => void;
}

export function ManualAction({ run, user, busy, onSubmit }: Props) {
  if (user.role !== 'user' || run.kind !== 'hosted') return null;
  const bidder = run.bidders.find(({ owner_user_id }) => owner_user_id === user.id);
  if (!bidder || run.status === 'settled' || run.status === 'closed') return null;

  if (run.status === 'created' || run.next_actor !== bidder.id) {
    const clock = mechanismInfo[run.mechanism].kind;
    const exited =
      clock === 'japanese' && run.active_bidders && !run.active_bidders.includes(bidder.id);
    const waiting =
      run.status === 'created'
        ? 'Waiting for the auctioneer to open bidding.'
        : exited
          ? 'You have exited this auction.'
          : run.leader_id === bidder.id
            ? 'Your bid is currently leading.'
            : run.responded.includes(bidder.id)
              ? 'Your action has been recorded. Waiting for the next step.'
              : 'Waiting for your turn.';
    return (
      <section className="panel manual-action" aria-label="Your bidding turn">
        <h2>Your bidding turn</h2>
        <p role="status">{waiting}</p>
      </section>
    );
  }

  return (
    <TurnActions
      key={`${run.id}:${run.round}:${bidder.id}`}
      run={run}
      bidder={bidder}
      busy={busy}
      onSubmit={onSubmit}
    />
  );
}

type ActionType = BidderAction['type'];

function TurnActions({
  run,
  bidder,
  busy,
  onSubmit,
}: Omit<Props, 'user'> & { bidder: BidderView }) {
  const { kind } = mechanismInfo[run.mechanism];
  const price = run.current_price ?? run.reserve_price;
  const minimum = kind === 'english' ? price + (run.leader_id ? (run.price_step ?? 1) : 0) : 0;
  const budget = bidder.budget ?? 0;
  const ceiling = kind === 'english' ? Math.min(budget, run.max_price ?? budget) : budget;
  const [amount, setAmount] = useState(kind === 'english' ? String(minimum) : '');
  const [packageAmounts, setPackageAmounts] = useState<Record<number, string>>({});
  const [error, setError] = useState('');
  const errorRef = useRef<HTMLParagraphElement>(null);
  const lastAction = useRef<{ key: string; actionId: string } | null>(null);

  useEffect(() => {
    if (error) errorRef.current?.focus();
  }, [error]);

  function send(type: ActionType, payload: BidderAction['payload'] = {}) {
    if (busy) return;
    const key = JSON.stringify([type, payload]);
    if (lastAction.current?.key !== key) {
      lastAction.current = { key, actionId: crypto.randomUUID() };
    }
    onSubmit({
      bidder_id: bidder.id,
      round: run.round,
      action_id: lastAction.current.actionId,
      type,
      payload,
    });
  }

  const packages = bidder.bundle_values ?? [];
  const inPriceClock = kind === 'dutch' || kind === 'japanese';

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (kind === 'xor') {
      const bids = packages.flatMap(({ item_ids }, index) =>
        index in packageAmounts ? [{ item_ids, amount: Number(packageAmounts[index]) }] : [],
      );
      if (bids.length === 0) {
        if (error) errorRef.current?.focus();
        setError('Select at least one package, or abstain.');
        return;
      }
      send('package_bids', { bids });
    } else {
      send('bid', { amount: Number(amount) });
    }
  }

  return (
    <section className="panel manual-action" aria-labelledby="manual-action-title">
      <div className="panel-heading">
        <h2 id="manual-action-title">Your turn to bid</h2>
        <span className="state-badge">Round {run.round}</span>
      </div>
      {inPriceClock ? (
        <>
          <p>
            Current price {credits(price)} credits. Your budget is {credits(budget)}.
          </p>
          {kind === 'japanese' && <p>Leaving the auction is permanent.</p>}
          <div className="button-group manual-action__buttons">
            <button
              type="button"
              className="button primary"
              disabled={busy || price > budget || run.current_price == null}
              onClick={() => send(kind === 'dutch' ? 'accept' : 'stay')}
            >
              {kind === 'dutch' ? 'Accept price' : 'Stay in'}
            </button>
            <button
              type="button"
              className="button secondary"
              disabled={busy}
              onClick={() => send(kind === 'dutch' ? 'wait' : 'drop_out')}
            >
              {kind === 'dutch' ? 'Wait' : 'Drop out'}
            </button>
          </div>
        </>
      ) : (
        <form onSubmit={submit}>
          <p>Your budget is {credits(budget)} credits.</p>
          {kind === 'english' && minimum <= ceiling && (
            <p id="manual-raise-range">
              Enter a bid from {credits(minimum)} to {credits(ceiling)} credits.
            </p>
          )}
          {run.mechanism === 'all_pay_sealed_bid' && (
            <p>All submitted bids are paid, including losing bids.</p>
          )}
          {kind === 'xor' ? (
            <fieldset className="manual-action__packages" disabled={busy}>
              <legend>Package bids</legend>
              {packages.length === 0 && <p>No packages are configured for your bidder.</p>}
              {packages.map(({ item_ids, amount: value }, index) => {
                const name = item_ids
                  .map((id) => run.items?.find((item) => item.id === id)?.name ?? id)
                  .join(' + ');
                return (
                  <div className="manual-action__package" key={item_ids.join(',')}>
                    <label htmlFor={`manual-package-choice-${index}`}>
                      <input
                        id={`manual-package-choice-${index}`}
                        type="checkbox"
                        checked={index in packageAmounts}
                        onChange={({ target }) => {
                          const { checked } = target;
                          setError('');
                          setPackageAmounts((previous) => {
                            const next = { ...previous };
                            if (checked) next[index] = '';
                            else delete next[index];
                            return next;
                          });
                        }}
                      />
                      {name} (value {credits(value)})
                    </label>
                    {index in packageAmounts && (
                      <label
                        className="manual-action__amount"
                        htmlFor={`manual-package-bid-${index}`}
                      >
                        Bid for {name}
                        <input
                          id={`manual-package-bid-${index}`}
                          type="number"
                          inputMode="numeric"
                          required
                          min={0}
                          max={budget}
                          step={1}
                          value={packageAmounts[index]}
                          onChange={({ target }) =>
                            setPackageAmounts({ ...packageAmounts, [index]: target.value })
                          }
                        />
                      </label>
                    )}
                  </div>
                );
              })}
            </fieldset>
          ) : minimum <= ceiling ? (
            <label className="manual-action__amount" htmlFor="manual-bid-amount">
              {kind === 'english' ? 'Raise to' : 'Bid amount'}
              <input
                id="manual-bid-amount"
                type="number"
                inputMode="numeric"
                required
                min={minimum}
                max={ceiling}
                step={1}
                value={amount}
                aria-describedby={kind === 'english' ? 'manual-raise-range' : undefined}
                disabled={busy}
                onChange={({ target }) => setAmount(target.value)}
              />
            </label>
          ) : (
            <p>The minimum raise exceeds your budget or the auction price limit.</p>
          )}
          {error && (
            <p className="error-banner" ref={errorRef} role="alert" tabIndex={-1}>
              {error}
            </p>
          )}
          <div className="button-group manual-action__buttons">
            {(kind === 'xor' ? packages.length > 0 : minimum <= ceiling) && (
              <button className="button primary" type="submit" disabled={busy}>
                {kind === 'xor'
                  ? 'Submit package bids'
                  : kind === 'english'
                    ? 'Submit raise'
                    : 'Place bid'}
              </button>
            )}
            <button
              className="button secondary"
              type="button"
              disabled={busy}
              onClick={() =>
                kind === 'english'
                  ? send('pass')
                  : send('abstain', { reason: 'Bidder chose to abstain' })
              }
            >
              {kind === 'english' ? 'Pass' : 'Abstain'}
            </button>
          </div>
        </form>
      )}
    </section>
  );
}
