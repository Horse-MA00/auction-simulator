import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { ApiError, request } from './api';
import type { LabStrategy } from './api';
import AccountComparisonHistory from './AccountComparisonHistory';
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

interface SealedGroup {
  id: string;
  seed: number;
  mechanism: Mechanism;
  count: number;
  total: number;
  model: string | null;
  arms: { id: string | null; label: string; markdown: boolean }[];
  slots: { scenario_index: number; agent_id: string | null; request_id: string }[];
  rows: Trial[];
}

function pendingSlots(group: SealedGroup) {
  return group.slots.filter(
    (slot) =>
      !group.rows.some(
        (row) => row.scenario_index === slot.scenario_index && row.agent_id === slot.agent_id,
      ),
  );
}

async function postPlanned<T>(path: string, body: string) {
  // A lost response can arrive after settlement. Reuse one identifier on every retry.
  const deadline = Date.now() + 30_000;
  let networkRetry = true;
  while (true) {
    try {
      return await request<T>(path, { method: 'POST', body });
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
      <details>
        <summary>Individual trial results ({rows.length})</summary>
        <div
          className="comparison-table"
          role="region"
          aria-label="Individual trial results"
          tabIndex={0}
        >
          <table>
            <thead>
              <tr>
                {['Scenario', 'Strategy', 'Utility', 'Revenue', 'Efficiency', 'Result'].map(
                  (label) => (
                    <th key={label} scope="col">
                      {label}
                    </th>
                  ),
                )}
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.run_id}>
                  <td>{row.scenario_index + 1}</td>
                  <td>{arms.find((arm) => arm.id === row.agent_id)?.label}</td>
                  <td>{row.utility ?? '—'}</td>
                  <td>{row.revenue ?? '—'}</td>
                  <td>{row.efficiency === null ? '—' : (row.efficiency * 100).toFixed(1) + '%'}</td>
                  <td>
                    <a
                      href={'/?run=' + encodeURIComponent(row.run_id)}
                      target="_blank"
                      rel="noopener"
                    >
                      {row.completed ? 'Open settled run' : 'Inspect unfinished run'}
                    </a>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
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
  const [saved, setSaved] = useState<SealedGroup | null>(null);
  const pendingCreation = useRef<{ design: string; id: string } | null>(null);
  const [historyVersion, setHistoryVersion] = useState(0);
  const [opening, setOpening] = useState(false);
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

  const pending = saved ? pendingSlots(saved) : [];
  const modelCalls = saved
    ? pending.filter((slot) => saved.arms.some((arm) => arm.id === slot.agent_id && arm.markdown))
        .length
    : Math.min(10, Math.max(0, Number(count))) * markdownCount;
  const showKey = saved ? modelCalls > 0 : markdownCount > 0;

  async function openSaved(id: string) {
    if (running.current) return;
    setOpening(true);
    try {
      const group = await request<SealedGroup>('/lab/comparisons/' + encodeURIComponent(id));
      if (!mounted.current) return;
      setSaved(group);
      pendingCreation.current = null;
      setMechanism(group.mechanism);
      setSeed(String(group.seed));
      setCount(String(group.count));
      setSelected(group.arms.flatMap((arm) => (arm.id ? [arm.id] : [])));
      setModel(group.model || defaultModel);
      setApiKey('');
      setError('');
      setStatus(
        `Opened saved comparison · ${group.rows.length} of ${group.total} trials recorded.`,
      );
    } finally {
      if (mounted.current) setOpening(false);
    }
  }

  async function start(event: FormEvent) {
    event.preventDefault();
    if (running.current || opening) return;
    setError('');
    if (!saved && chosen.length === 0) {
      setError('Select an uploaded strategy to compare with Fixed 80%.');
      return;
    }
    if (saved && pending.length === 0) return;
    setBusy(true);
    setStatus(saved ? 'Checking recorded trials…' : 'Saving comparison…');
    running.current = true;
    stopRequested.current = false;
    let attempted = saved?.rows.length ?? 0;
    try {
      let group: SealedGroup;
      if (saved) {
        group = await request<SealedGroup>('/lab/comparisons/' + encodeURIComponent(saved.id));
      } else {
        const design = {
          kind: 'sealed',
          seed: Number(seed),
          mechanism,
          count: Number(count),
          agent_ids: chosen.map((asset) => asset.id),
          ...(markdownCount ? { model } : {}),
        };
        const serialized = JSON.stringify(design);
        if (pendingCreation.current?.design !== serialized)
          pendingCreation.current = { design: serialized, id: crypto.randomUUID() };
        group = await postPlanned<SealedGroup>(
          '/lab/comparisons',
          JSON.stringify({ ...design, id: pendingCreation.current.id }),
        );
        pendingCreation.current = null;
        if (mounted.current) setHistoryVersion((version) => version + 1);
      }
      if (!mounted.current) return;
      setSaved(group);
      attempted = group.rows.length;
      for (const slot of pendingSlots(group)) {
        const arm = group.arms.find((candidate) => candidate.id === slot.agent_id)!;
        if (stopRequested.current) {
          setStatus('Comparison stopped after ' + attempted + ' trials.');
          return;
        }
        setStatus('Running trial ' + (attempted + 1) + ' of ' + group.total + ' · ' + arm.label);
        if (arm.markdown && !apiKey.trim())
          throw new Error('Enter an OpenAI API key to continue the remaining Markdown trials.');
        const result = await postPlanned<Trial>(
          '/lab/comparison/trials',
          JSON.stringify({
            ...slot,
            mechanism: group.mechanism,
            seed: group.seed,
            ...(arm.markdown ? { model: group.model, api_key: apiKey.trim() } : {}),
          }),
        );
        if (!mounted.current) return;
        attempted++;
        group = { ...group, rows: [...group.rows, result] };
        setSaved(group);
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
      <AccountComparisonHistory
        kind="sealed"
        refreshToken={historyVersion}
        disabled={busy || opening}
        onOpen={openSaved}
      />
      <form aria-labelledby="comparison-design" method="post" onSubmit={start}>
        {saved ? (
          <p>
            {mechanisms[saved.mechanism]} · Seed {saved.seed} · {saved.count} scenarios ·{' '}
            {saved.arms.map((arm) => arm.label).join(', ')}
            {saved.model && ' · ' + saved.model}
          </p>
        ) : (
          <>
            <fieldset disabled={busy || opening}>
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
            <fieldset disabled={busy || opening}>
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
              )}
            </div>
          </>
        )}
        {showKey && (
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
        )}
        {showKey && (
          <p>
            Up to {modelCalls} OpenAI calls using your key. Each Markdown trial allows one call.
          </p>
        )}
        {error && (
          <p className="error-banner" role="alert">
            {error}
          </p>
        )}
        <div className="button-group">
          {(!saved || pending.length > 0) && (
            <button type="submit" className="button primary" disabled={busy || opening}>
              {saved ? 'Resume remaining trials' : 'Run paired trials'}
            </button>
          )}
          {saved && !busy && (
            <button
              className="button secondary"
              type="button"
              disabled={opening}
              onClick={() => {
                setSaved(null);
                setApiKey('');
                setError('');
                setStatus('');
              }}
            >
              Set up a new comparison
            </button>
          )}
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
      {saved && saved.rows.length > 0 && <ResultTable rows={saved.rows} arms={saved.arms} />}
    </section>
  );
}
