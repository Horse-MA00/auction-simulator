import { useState } from 'react';
import type { Campaign, Chance, Policy } from './sequential-results';
import { policies, policyNames } from './sequential-results';

export default function SequentialResults({
  runs,
  includeModel,
  selectedChances,
}: {
  runs: Campaign[];
  includeModel: boolean;
  selectedChances: Chance[];
}) {
  const [selected, setSelected] = useState('');
  const current = runs.find((run) => run.id === selected) ?? runs[0];
  if (!current) return null;

  function cell(policy: Policy, chance: Chance, metric: 'bid' | 'utility') {
    const run = runs.find((item) => item.policy === policy && item.chance === chance);
    const ninth = run?.history.find((row) => row.round === 9);
    if (metric === 'bid') return ninth ? (ninth.bid ?? 'Abstained') : 'Pending';
    return run?.round === 11 ? run.total_utility : 'Pending';
  }
  return (
    <section className="panel auction-setup comparison-panel sequential-panel">
      <h2>Round-nine bids and final utility</h2>
      <p>
        Seed {current.seed} ·{' '}
        {current.checkpoint ? 'Matched round-nine checkpoint' : 'Full ten rounds'}. Probabilities
        refer to the final rival bid being 70 credits.
      </p>
      <div
        className="comparison-table sequential-table"
        role="region"
        aria-label="Paired policy results"
        tabIndex={0}
      >
        <table>
          <caption>Observed decisions by policy</caption>
          <thead>
            <tr>
              <th scope="col">Policy</th>
              {['Bid', 'Utility'].flatMap((metric) =>
                selectedChances.map((chance) => {
                  const col = metric + ' at ' + chance + '%';
                  return (
                    <th scope="col" key={col}>
                      {col}
                    </th>
                  );
                }),
              )}
            </tr>
          </thead>
          <tbody>
            {policies
              .filter((policy) => includeModel || policy !== 'deepseek')
              .map((policy) => (
                <tr key={policy}>
                  <th scope="row">{policyNames[policy]}</th>
                  {selectedChances.map((chance) => (
                    <td key={'bid-' + chance} className="sequential-bid">
                      {cell(policy, chance, 'bid')}
                    </td>
                  ))}
                  {selectedChances.map((chance) => (
                    <td key={'utility-' + chance}>{cell(policy, chance, 'utility')}</td>
                  ))}
                </tr>
              ))}
          </tbody>
        </table>
      </div>
      <h3>Round history</h3>
      <label className="sequential-history-picker">
        Policy and final-round chance
        <select value={current.id} onChange={(e) => setSelected(e.target.value)}>
          {runs.map((run) => (
            <option value={run.id} key={run.id}>
              {policyNames[run.policy]} · {run.chance}%
            </option>
          ))}
        </select>
      </label>
      <p>
        {current.round === 11 ? 'Completed' : 'Next round ' + current.round} · Balance{' '}
        {current.balance} · Total utility {current.total_utility}
        {current.model ? ' · ' + current.model : ''}
      </p>
      {current.checkpoint && <p>Rounds 1–8 are inherited from the same Fixed 80% history.</p>}
      <div
        className="comparison-table sequential-table"
        role="region"
        aria-label="Round history"
        tabIndex={0}
      >
        <table>
          <caption>
            {policyNames[current.policy]} at {current.chance}% · credits
          </caption>
          <thead>
            <tr>
              {[
                'Round',
                'Value',
                'Bid',
                'Highest rival bid',
                'Outcome',
                'Payment',
                'Balance after',
                'Utility',
              ].map((col) => (
                <th scope="col" key={col}>
                  {col}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {current.history.map((row) => (
              <tr key={row.round} className={row.round === 9 ? 'sequential-ninth' : undefined}>
                <th scope="row">
                  {row.round}
                  {row.inherited && <small>Inherited</small>}
                </th>
                <td>{row.valuation}</td>
                <td>{row.bid ?? 'Abstained'}</td>
                <td>{row.highest_rival_bid}</td>
                <td>{row.won ? 'Won' : row.bid === null ? 'Abstained' : 'Lost'}</td>
                <td>{row.payment}</td>
                <td>{row.balance_after}</td>
                <td>{row.utility}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
