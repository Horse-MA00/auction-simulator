import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { ApiError, request } from './api';
import type { LabStrategy } from './api';
import './comparison.css';

const mechanisms = {
  first_price_sealed_bid: 'First-price',
  second_price_sealed_bid: 'Second-price',
  all_pay_sealed_bid: 'All-pay',
};
type Mechanism = keyof typeof mechanisms;
interface Trial {
  seed: number;
  scenario_index: number;
  mechanism: Mechanism;
  agent_id: string | null;
  version: number | null;
  model: string | null;
  run_id: string;
  completed: boolean;
  error: string | null;
  utility: number | null;
  revenue: number | null;
  efficiency: number | null;
  won: boolean | null;
}

async function submitTrial(body: string) {
  // A lost response can arrive after settlement. Reuse one identifier on every retry.
  const deadline = Date.now() + 30_000;
  let networkRetry = true;
  while (true) {
    try {
      return await request<Trial>('/lab/comparison/trials', { method: 'POST', body });
    } catch (error) {
      if (networkRetry && error instanceof TypeError) {
        networkRetry = false;
        continue;
      }
      if (!(
        error instanceof ApiError &&
        error.status === 409 &&
        Date.now() < deadline &&
        ['already acting', 'run changed'].some((part) => error.message.includes(part))
      ))
        throw error;
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
  }
}

function exportTrials(rows: Trial[]) {
  const columns: (keyof Trial)[] = [
    'seed',
    'scenario_index',
    'mechanism',
    'agent_id',
    'version',
    'model',
    'run_id',
    'completed',
    'error',
    'utility',
    'revenue',
    'efficiency',
    'won',
  ];
  const lines = rows.map((row) =>
    columns
      .map((key) => {
        const value = row[key];
        if (typeof value !== 'string') return String(value ?? '');
        const safe = /^[\s]*[=+@-]/.test(value) ? "'" + value : value;
        return '"' + safe.replaceAll('"', '""') + '"';
      })
      .join(','),
  );
  const csv = [columns.join(','), ...lines].join('\r\n') + '\r\n';
  const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = 'paired-auction-trials.csv';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function ResultTable({
  rows,
  arms,
}: {
  rows: Trial[];
  arms: { id: string | null; label: string }[];
}) {
  const completeScenarios = new Set(
    rows.filter((row) => row.completed).map((row) => row.scenario_index),
  );
  for (const index of completeScenarios) {
    if (
      !arms.every((arm) =>
        rows.some(
          (row) => row.scenario_index === index && row.agent_id === arm.id && row.completed,
        ),
      )
    ) {
      completeScenarios.delete(index);
    }
  }
  function mean(group: Trial[], key: 'utility' | 'revenue' | 'efficiency') {
    if (!group.length) return '—';
    const avg = group.reduce((sum, row) => sum + (row[key] ?? 0), 0) / group.length;
    return key === 'efficiency' ? (avg * 100).toFixed(1) + '%' : avg.toFixed(2);
  }
  return (
    <section aria-labelledby="comparison-results">
      <h2 id="comparison-results">Paired results</h2>
      <p>
        Means use {completeScenarios.size} scenarios completed by every strategy. Efficiency is the
        winner’s valuation divided by the highest valuation.
      </p>
      <div
        className="comparison-table"
        tabIndex={0}
        role="region"
        aria-label="Strategy comparison results"
      >
        <table>
          <thead>
            <tr>
              {[
                'Strategy',
                'Mean utility',
                'Mean revenue',
                'Mean efficiency',
                'Failed / attempted',
              ].map((label) => (
                <th key={label} scope="col">
                  {label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {arms.map((arm) => {
              const attempted = rows.filter((row) => row.agent_id === arm.id);
              const paired = attempted.filter((row) => completeScenarios.has(row.scenario_index));
              return (
                <tr key={arm.id ?? 'baseline'}>
                  <th scope="row">{arm.label}</th>
                  <td>{mean(paired, 'utility')}</td>
                  <td>{mean(paired, 'revenue')}</td>
                  <td>{mean(paired, 'efficiency')}</td>
                  <td>
                    {attempted.filter((row) => !row.completed).length} / {attempted.length}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {rows
        .filter((row) => row.error)
        .map((row) => (
          <p key={row.run_id}>
            Scenario {row.scenario_index + 1}, {arms.find((arm) => arm.id === row.agent_id)?.label}{' '}
            · {row.error}{' '}
            <a href={`/?run=${encodeURIComponent(row.run_id)}`} target="_blank" rel="noopener">
              Open run in a new tab
            </a>
          </p>
        ))}
      <button className="button secondary" type="button" onClick={() => exportTrials(rows)}>
        Download trial CSV
      </button>
    </section>
  );
}

export default function Comparison({
  strategies,
  defaultModel,
}: {
  strategies: LabStrategy[];
  defaultModel: string;
}) {
  const [mechanism, setMechanism] = useState<Mechanism>('first_price_sealed_bid');
  const [selected, setSelected] = useState<string[]>([]);
  const [seed, setSeed] = useState('0');
  const [count, setCount] = useState('3');
  const [model, setModel] = useState(defaultModel);
  const [apiKey, setApiKey] = useState('');
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState('');
  const [error, setError] = useState('');
  const [rows, setRows] = useState<Trial[]>([]);
  const [resultArms, setResultArms] = useState<{ id: string | null; label: string }[]>([]);
  const running = useRef(false);
  const stopRequested = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      stopRequested.current = true;
    };
  }, []);
  const chosen = strategies.filter((strategy) => selected.includes(strategy.id));
  const markdownCount = chosen.filter((strategy) => strategy.kind === 'markdown').length;
  async function start(event: FormEvent) {
    event.preventDefault();
    if (running.current) return;
    setError('');
    if (chosen.length === 0) {
      setError('Select an uploaded strategy to compare with Fixed 80%.');
      return;
    }
    const arms = [
      { id: null, label: 'Fixed 80%', markdown: false },
      ...chosen.map((asset) => ({
        id: asset.id,
        label: asset.name + ' v' + asset.version,
        markdown: asset.kind === 'markdown',
      })),
    ];
    setResultArms(arms);
    setRows([]);
    setBusy(true);
    running.current = true;
    stopRequested.current = false;
    const total = Number(count) * arms.length;
    let attempted = 0;
    try {
      for (let index = 0; index < Number(count); index++) {
        for (const arm of arms) {
          if (stopRequested.current) {
            setStatus('Comparison stopped after ' + attempted + ' trials.');
            return;
          }
          setStatus('Running trial ' + (attempted + 1) + ' of ' + total + ' · ' + arm.label);
          const result = await submitTrial(
            JSON.stringify({
              request_id: crypto.randomUUID(),
              mechanism,
              seed: Number(seed),
              scenario_index: index,
              agent_id: arm.id,
              ...(arm.markdown ? { model, api_key: apiKey.trim() } : {}),
            }),
          );
          if (!mounted.current) return;
          attempted++;
          setRows((current) => [...current, result]);
        }
      }
      setStatus('Comparison finished · ' + attempted + ' trials.');
    } catch (cause) {
      if (mounted.current) {
        setError(cause instanceof Error ? cause.message : 'The trial request failed.');
        setStatus('Comparison stopped after ' + attempted + ' recorded trials.');
      }
    } finally {
      running.current = false;
      if (mounted.current) {
        setBusy(false);
        setApiKey('');
      }
    }
  }
  return (
    <section className="panel auction-setup comparison-panel">
      <h2 id="comparison-design">Paired strategy comparison</h2>
      <p>
        Each scenario uses three independent uniform valuations from 1 to 1,500 credits, a zero
        reserve and budgets of 1,500. The two opponents bid 80% of their values. The focal bidder’s
        position rotates across scenarios.
      </p>
      <form aria-labelledby="comparison-design" method="post" onSubmit={start}>
        <fieldset disabled={busy}>
          <legend>Sealed auction</legend>
          <div className="comparison-choices">
            {Object.entries(mechanisms).map(([id, label]) => (
              <label key={id}>
                <input
                  type="radio"
                  name="mechanism"
                  value={id}
                  checked={id === mechanism}
                  onChange={() => setMechanism(id as Mechanism)}
                />
                {label}
              </label>
            ))}
          </div>
        </fieldset>
        <fieldset disabled={busy}>
          <legend>Strategies against the Fixed 80% baseline</legend>
          {strategies.length === 0 ? (
            <p>Upload a Python class or Markdown agent in the strategy library.</p>
          ) : (
            <div className="comparison-choices">
              {strategies.map((asset) => (
                <label key={asset.id}>
                  <input
                    type="checkbox"
                    name="strategies"
                    checked={selected.includes(asset.id)}
                    disabled={selected.length >= 2 && !selected.includes(asset.id)}
                    onChange={(e) => {
                      setSelected(
                        e.target.checked
                          ? [...selected, asset.id]
                          : selected.filter((id) => id !== asset.id),
                      );
                      setError('');
                    }}
                  />
                  {asset.name} v{asset.version} · {asset.kind}
                </label>
              ))}
            </div>
          )}
          {strategies.length > 2 && <small>Select up to two uploaded strategies.</small>}
        </fieldset>
        <div className="auction-setup__fields">
          <label>
            Sampling seed
            <input
              type="number"
              name="seed"
              min={0}
              max={2147483647}
              required
              value={seed}
              disabled={busy}
              onChange={(e) => setSeed(e.target.value)}
            />
          </label>
          <label>
            Scenarios (1–10)
            <input
              type="number"
              name="scenarios"
              min={1}
              max={10}
              required
              value={count}
              disabled={busy}
              onChange={(e) => setCount(e.target.value)}
            />
          </label>
          {markdownCount > 0 && (
            <>
              <label>
                OpenAI model
                <input
                  name="model"
                  value={model}
                  autoCapitalize="none"
                  spellCheck={false}
                  required
                  disabled={busy}
                  onChange={(e) => setModel(e.target.value)}
                />
              </label>
              <label>
                OpenAI API key
                <input
                  type="password"
                  name="openai-key"
                  autoComplete="off"
                  required
                  value={apiKey}
                  disabled={busy}
                  onChange={(e) => setApiKey(e.target.value)}
                />
              </label>
            </>
          )}
        </div>
        {markdownCount > 0 && (
          <p>
            Up to {Math.min(10, Math.max(0, Number(count))) * markdownCount} OpenAI calls using your
            key. Each Markdown trial allows one call.
          </p>
        )}
        {error && (
          <p className="error-banner" role="alert">
            {error}
          </p>
        )}
        <div className="button-group">
          <button type="submit" className="button primary" disabled={busy}>
            Run paired trials
          </button>
          {busy && (
            <button
              type="button"
              className="button secondary"
              onClick={() => {
                stopRequested.current = true;
                setStatus('Stopping after the current trial…');
              }}
            >
              Stop after trial
            </button>
          )}
        </div>
      </form>
      <p role="status">{status}</p>
      {rows.length > 0 && <ResultTable rows={rows} arms={resultArms} />}
    </section>
  );
}
