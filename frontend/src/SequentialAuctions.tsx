import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { ApiError, request } from './api';
import AccountComparisonHistory from './AccountComparisonHistory';
import {
  chances,
  defaultChances,
  downloadComparison,
  importComparison,
  planComparison,
  policyNames,
  readPlan,
} from './sequential-results';
import type { Arm, Campaign, Chance, Plan } from './sequential-results';
import SequentialResults from './SequentialResults';
import './comparison.css';
import './sequential.css';

const base = '/lab/sequential/runs';
const runPath = (id: string) => base + '/' + encodeURIComponent(id);
const errorText = (cause: unknown) =>
  cause instanceof Error ? cause.message : 'The request failed.';
const post = (data: object) => ({ method: 'POST', body: JSON.stringify(data) });
const groups = '/lab/comparisons';

interface SavedGroup {
  id: string;
  kind: 'sequential';
  seed: number;
  checkpoint: boolean;
  arms: Arm[];
  runs: Campaign[];
}

function loadPlan(plan: Plan) {
  if (plan.groupId) return request<SavedGroup>(groups + '/' + encodeURIComponent(plan.groupId));
  // The first arm already has a stable UUID in older tab-only plans. Reuse it so
  // that retries and duplicate tabs can adopt the same group without rerunning it.
  return request<SavedGroup>(
    groups,
    post({
      id: plan.arms[0].request_id,
      kind: 'sequential',
      seed: plan.seed,
      checkpoint: plan.checkpoint,
      arms: plan.arms.map(({ policy, chance, request_id }) => ({ policy, chance, request_id })),
    }),
  );
}

export default function SequentialAuctions({ userId }: { userId: string }) {
  const storageKey = 'sequential-v1:' + userId;
  const [saved] = useState(() => readPlan(storageKey));
  const [plan, setPlan] = useState<Plan | null>(saved);
  const [seed, setSeed] = useState(String(saved?.seed ?? 0));
  const [checkpoint, setCheckpoint] = useState(saved?.checkpoint ?? true);
  const [selectedChances, setSelectedChances] = useState<Chance[]>(
    saved?.chances ?? defaultChances,
  );
  const [includeModel, setIncludeModel] = useState(
    saved?.arms.some((arm) => arm.policy === 'deepseek') ?? false,
  );
  const [runs, setRuns] = useState<Campaign[]>([]);
  const [imported, setImported] = useState<Campaign[]>([]);
  const [error, setError] = useState('');
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(Boolean(saved));
  const [stopping, setStopping] = useState(false);
  const [historyVersion, setHistoryVersion] = useState(0);
  const running = useRef(false);
  const stop = useRef(false);
  const mounted = useRef(true);
  const keyInput = useRef<HTMLInputElement>(null);

  const remember = useCallback(
    (next: Plan | null) => {
      setPlan(next);
      try {
        if (next) sessionStorage.setItem(storageKey, JSON.stringify(next));
        else sessionStorage.removeItem(storageKey);
      } catch {
        /* The account history is available even when tab storage is disabled. */
      }
    },
    [storageKey],
  );

  const displayGroup = useCallback(
    (group: SavedGroup) => {
      const selected = chances.filter((chance) => group.arms.some((arm) => arm.chance === chance));
      const next: Plan = {
        groupId: group.id,
        checkpoint: group.checkpoint,
        seed: group.seed,
        chances: selected,
        arms: group.arms,
      };
      remember(next);
      setSeed(String(group.seed));
      setCheckpoint(group.checkpoint);
      setIncludeModel(group.arms.some((arm) => arm.policy === 'deepseek'));
      setSelectedChances(selected);
      setRuns(group.runs);
      setImported([]);
      return next;
    },
    [remember],
  );

  useEffect(() => {
    let active = true;
    mounted.current = true;
    if (saved) {
      loadPlan(saved)
        .then((group) => {
          if (!active) return;
          displayGroup(group);
          setStatus('Opened comparison from your account.');
          if (!saved.groupId) setHistoryVersion((version) => version + 1);
        })
        .catch((cause) => {
          if (active) setError('Could not restore saved runs. ' + errorText(cause));
        })
        .finally(() => {
          if (active) setBusy(false);
        });
    }
    return () => {
      active = false;
      mounted.current = false;
      stop.current = true;
    };
  }, [saved, displayGroup]);

  async function openGroup(id: string) {
    setBusy(true);
    try {
      const group = await request<SavedGroup>(groups + '/' + encodeURIComponent(id));
      if (!mounted.current) return;
      if (keyInput.current) keyInput.current.value = '';
      displayGroup(group);
      setError('');
      setStatus('Opened comparison from your account.');
    } finally {
      if (mounted.current) setBusy(false);
    }
  }

  function show(run: Campaign) {
    setRuns((current) => [...current.filter((previous) => previous.id !== run.id), run]);
  }

  const complete =
    plan !== null && runs.length === plan.arms.length && runs.every((run) => run.round === 11);
  const remainingCalls = includeModel
    ? selectedChances.reduce<number>((sum, chance) => {
        const stage = runs.find((run) => run.policy === 'deepseek' && run.chance === chance)?.round;
        return sum + 11 - (stage ?? (checkpoint ? 9 : 1));
      }, 0)
    : 0;

  async function execute(event: FormEvent) {
    event.preventDefault();
    if (running.current || busy || complete || !selectedChances.length) return;
    const key = keyInput.current?.value.trim() ?? '';
    if (remainingCalls > 0 && !key) {
      setError('Enter a DeepSeek API key to include the model.');
      return;
    }
    if (keyInput.current) keyInput.current.value = '';
    let work = plan ?? planComparison(Number(seed), checkpoint, includeModel, selectedChances);
    remember(work);
    running.current = true;
    stop.current = false;
    setStopping(false);
    setBusy(true);
    setError('');
    try {
      const group = await loadPlan(work);
      if (!mounted.current) return;
      work = displayGroup(group);
      for (const arm of work.arms) {
        if (stop.current) break;
        const cached = group.runs.find((run) => run.id === arm.id);
        if (cached?.round === 11) continue;
        const label = policyNames[arm.policy] + ' · ' + arm.chance + '%';
        setStatus('Opening ' + label + '…');
        let run =
          cached ??
          (await request<Campaign>(
            base,
            post({
              request_id: arm.request_id,
              policy: arm.policy,
              chance: arm.chance,
              seed: work.seed,
              checkpoint: work.checkpoint,
            }),
          ));
        if (!mounted.current) return;
        if (!arm.id) {
          work = {
            ...work,
            arms: work.arms.map((item) =>
              item.request_id === arm.request_id ? { ...item, id: run.id } : item,
            ),
          };
          remember(work);
        }
        show(run);
        while (!stop.current && run.round <= 10) {
          const expected = run.round;
          setStatus(label + ' · Round ' + expected + ' of 10');
          try {
            run = await request<Campaign>(
              runPath(run.id) + '/advance',
              post({
                expected_round: expected,
                ...(arm.policy === 'deepseek' ? { api_key: key } : {}),
              }),
            );
          } catch (cause) {
            // A lost response can follow a committed decision. Only read the server's ledger.
            if (
              !mounted.current ||
              !(cause instanceof TypeError || (cause instanceof ApiError && cause.status === 409))
            )
              throw cause;
            const latest = await request<Campaign>(runPath(run.id));
            if (latest.round <= expected) throw cause;
            run = latest;
          }
          if (!mounted.current) return;
          show(run);
        }
      }
      if (mounted.current)
        setStatus(
          stop.current ? 'Comparison paused. Completed rounds are saved.' : 'Comparison complete.',
        );
    } catch (cause) {
      if (mounted.current) {
        setStatus('Comparison paused. Resume to continue from the saved round.');
        setError(errorText(cause));
      }
    } finally {
      running.current = false;
      if (mounted.current) {
        setBusy(false);
        setStopping(false);
        setHistoryVersion((version) => version + 1);
      }
    }
  }

  async function openFile(file?: File) {
    if (!file) return;
    setError('');
    try {
      if (file.size > 2_000_000)
        throw new Error('Choose a comparison JSON file smaller than 2 MB.');
      const result = importComparison(await file.text());
      if (mounted.current) {
        setImported(result);
        setStatus('Opened saved comparison in read-only mode.');
      }
    } catch (cause) {
      if (mounted.current)
        setError(
          cause instanceof SyntaxError
            ? 'This file does not contain valid JSON.'
            : errorText(cause),
        );
    }
  }

  const display = imported.length ? imported : runs;
  return (
    <div className="run-layout">
      <section className="panel auction-setup comparison-panel sequential-panel">
        <h2>Ten-round second-price auction</h2>
        <p>
          One bidder has 500 credits for ten items. Winning costs the highest rival bid. Ties go to
          the rival. Each win adds the item’s value minus its price to total utility.
        </p>
        <p>
          Round nine offers a value of 80 against a rival bid of 50. In round ten the item is worth
          120. The rival bids 70 with the selected probability and 110 otherwise. All runs in a
          comparison share the same draw seed.
        </p>
        <AccountComparisonHistory
          kind="sequential"
          refreshToken={historyVersion}
          disabled={busy}
          onOpen={openGroup}
        />
        {!imported.length && (
          <form aria-label="Sequential comparison" method="post" onSubmit={execute}>
            <fieldset disabled={busy || Boolean(plan)}>
              <legend>Starting point</legend>
              <div className="comparison-choices">
                <label>
                  <input
                    type="radio"
                    name="starting-point"
                    checked={checkpoint}
                    onChange={() => setCheckpoint(true)}
                  />
                  Matched round-nine checkpoint
                </label>
                <label>
                  <input
                    type="radio"
                    name="starting-point"
                    checked={!checkpoint}
                    onChange={() => setCheckpoint(false)}
                  />
                  Full ten rounds
                </label>
              </div>
              <p>
                {checkpoint
                  ? 'All policies inherit eight Fixed 80% decisions, 400 credits spent and 100 left. Each makes its own bids in rounds 9 and 10.'
                  : 'Each policy makes all ten decisions from the same starting budget. Earlier spending can change its balance entering round nine.'}
              </p>
            </fieldset>
            <fieldset disabled={busy || Boolean(plan)}>
              <legend>Round-ten chance of a 70-credit rival bid</legend>
              <div className="comparison-choices">
                {chances.map((chance) => (
                  <label key={chance}>
                    <input
                      type="checkbox"
                      name="chance"
                      value={chance}
                      checked={selectedChances.includes(chance)}
                      ref={
                        chance === chances[0]
                          ? (input) => {
                              input?.setCustomValidity(
                                selectedChances.length ? '' : 'Select at least one probability.',
                              );
                            }
                          : undefined
                      }
                      onChange={(event) => {
                        const checked = event.target.checked;
                        setSelectedChances((previous) =>
                          chances.filter((p) => (p === chance ? checked : previous.includes(p))),
                        );
                      }}
                    />
                    {chance}%
                  </label>
                ))}
              </div>
            </fieldset>
            <fieldset disabled={busy || Boolean(plan)}>
              <legend>Policies</legend>
              <p>
                Fixed 80%, budget pacing and dynamic programming run at each selected probability.
              </p>
              <div className="comparison-choices">
                <label>
                  <input
                    type="checkbox"
                    checked={includeModel}
                    onChange={(event) => setIncludeModel(event.target.checked)}
                  />
                  Include DeepSeek
                </label>
              </div>
            </fieldset>
            <div className="auction-setup__fields">
              <label>
                Draw seed
                <input
                  type="number"
                  min={0}
                  max={2147483647}
                  step={1}
                  required
                  value={seed}
                  disabled={busy || Boolean(plan)}
                  onChange={(event) => setSeed(event.target.value)}
                />
              </label>
              {remainingCalls > 0 && (
                <label>
                  DeepSeek API key
                  <input
                    type="password"
                    autoComplete="off"
                    required
                    ref={keyInput}
                    disabled={busy}
                    aria-describedby="sequential-calls"
                  />
                  <small id="sequential-calls">
                    Up to {remainingCalls} model calls for the remaining rounds.
                  </small>
                </label>
              )}
            </div>
            <div className="button-group">
              {!complete && (
                <button className="button primary" type="submit" disabled={busy}>
                  {plan ? 'Resume comparison' : 'Run comparison'}
                </button>
              )}
              {busy && running.current && (
                <button
                  className="button secondary"
                  type="button"
                  disabled={stopping}
                  onClick={() => {
                    stop.current = true;
                    setStopping(true);
                  }}
                >
                  {stopping ? 'Pausing…' : 'Pause after request'}
                </button>
              )}
              {complete && (
                <button
                  className="button primary"
                  type="button"
                  onClick={() => downloadComparison(runs)}
                >
                  Download comparison JSON
                </button>
              )}
              {plan && !busy && (
                <button
                  className="button secondary"
                  type="button"
                  onClick={() => {
                    remember(null);
                    setRuns([]);
                    setStatus('');
                    setError('');
                  }}
                >
                  New comparison
                </button>
              )}
            </div>
          </form>
        )}
        {imported.length > 0 ? (
          <button
            className="button secondary"
            type="button"
            onClick={() => {
              setImported([]);
              setStatus('');
              setError('');
            }}
          >
            Close saved comparison
          </button>
        ) : (
          <details className="sequential-open">
            <summary>Open saved comparison</summary>
            <label>
              Comparison JSON
              <input
                disabled={busy}
                type="file"
                accept=".json,application/json"
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  event.target.value = '';
                  void openFile(file);
                }}
              />
            </label>
          </details>
        )}
        <p role="status">{status}</p>
        {error && (
          <p role="alert" className="error-banner">
            {error}
          </p>
        )}
      </section>
      {display.length > 0 && (
        <SequentialResults
          runs={display}
          selectedChances={
            imported.length
              ? chances.filter((chance) => imported.some((run) => run.chance === chance))
              : selectedChances
          }
          includeModel={
            imported.length ? imported.some((run) => run.policy === 'deepseek') : includeModel
          }
        />
      )}
    </div>
  );
}
