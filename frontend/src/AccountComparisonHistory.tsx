import { useEffect, useId, useState } from 'react';
import type { FormEvent } from 'react';
import { providerNames, request, type LlmProvider } from './api';
import './comparison.css';

type Kind = 'sealed' | 'sequential';

interface GroupSummary {
  id: string;
  seed: number;
  created_at: string;
  total: number;
  mechanism?: string;
  checkpoint?: boolean;
  provider?: LlmProvider | null;
  model?: string | null;
}

function groupLabel(group: GroupSummary, kind: Kind) {
  const format =
    kind === 'sequential'
      ? group.checkpoint
        ? 'Round-nine checkpoint'
        : 'Full ten rounds'
      : {
          first_price_sealed_bid: 'First-price',
          second_price_sealed_bid: 'Second-price',
          all_pay_sealed_bid: 'All-pay',
        }[group.mechanism ?? ''];
  return [
    new Date(group.created_at).toLocaleString(),
    format,
    kind === 'sealed' &&
      group.model &&
      `${providerNames[group.provider ?? 'openai']} · ${group.model}`,
    'seed ' + group.seed,
    group.total + (kind === 'sealed' ? ' planned trials' : ' planned campaigns'),
    group.id.slice(0, 8),
  ]
    .filter(Boolean)
    .join(' · ');
}

export default function AccountComparisonHistory({
  kind,
  refreshToken,
  disabled,
  onOpen,
}: {
  kind: Kind;
  refreshToken: number;
  disabled: boolean;
  onOpen: (id: string) => Promise<void>;
}) {
  const [groups, setGroups] = useState<GroupSummary[]>([]);
  const [choice, setChoice] = useState('');
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [retry, setRetry] = useState(0);
  const [openError, setOpenError] = useState('');
  const [opening, setOpening] = useState(false);
  const id = useId();
  const selected = groups.some((group) => group.id === choice) ? choice : (groups[0]?.id ?? '');

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setLoadError('');
    request<{ groups: GroupSummary[] }>('/lab/comparisons?kind=' + kind, {
      signal: controller.signal,
    })
      .then((data) => {
        if (!controller.signal.aborted) setGroups(data.groups);
      })
      .catch((cause) => {
        if (!controller.signal.aborted)
          setLoadError(
            cause instanceof Error ? cause.message : 'Could not load comparison history.',
          );
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [kind, refreshToken, retry]);

  async function open(event: FormEvent) {
    event.preventDefault();
    if (!selected || disabled || opening) return;
    setOpening(true);
    setOpenError('');
    try {
      await onOpen(selected);
    } catch (cause) {
      setOpenError(cause instanceof Error ? cause.message : 'Could not open comparison.');
    } finally {
      setOpening(false);
    }
  }

  return (
    <section className="comparison-history" aria-labelledby={id + '-title'}>
      <h3 id={id + '-title'}>Account comparison history</h3>
      {loadError ? (
        <div>
          <p role="alert">{loadError}</p>
          <button type="button" className="button secondary" onClick={() => setRetry((n) => n + 1)}>
            Retry history
          </button>
        </div>
      ) : groups.length ? (
        <form aria-labelledby={id + '-title'} onSubmit={open}>
          <label htmlFor={id}>Saved comparison</label>
          <div className="comparison-history-controls">
            <select
              id={id}
              name="comparison"
              value={selected}
              disabled={disabled || opening}
              onChange={(event) => {
                setChoice(event.target.value);
                setOpenError('');
              }}
            >
              {groups.map((group) => (
                <option key={group.id} value={group.id}>
                  {groupLabel(group, kind)}
                </option>
              ))}
            </select>
            <button className="button secondary" type="submit" disabled={disabled || opening}>
              {opening ? 'Opening…' : 'Open comparison'}
            </button>
          </div>
          {openError && <p role="alert">{openError}</p>}
        </form>
      ) : (
        <p>{loading ? 'Loading history…' : 'No saved comparisons yet.'}</p>
      )}
    </section>
  );
}
