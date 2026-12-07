import { useEffect, useState } from 'react';
import { providerNames, request, type Bidder, type LlmProvider } from './api';

const outcomes: Record<string, string> = {
  running: 'In progress',
  accepted: 'Accepted',
  invalid: 'Invalid action',
  failed: 'Execution failed',
  key_rejected: 'API key or permissions rejected',
  payment_required: 'Insufficient provider credit',
  request_rejected: 'Provider rejected the request',
  rate_limited: 'Rate limit or quota reached',
  timeout: 'Request timed out',
  incomplete: 'Incomplete model response',
  refused: 'Model declined the decision',
  superseded: 'Turn changed',
  expired: 'Execution claim expired',
};

interface Attempt {
  id: string;
  actor: string;
  round: number;
  status: string;
  duration_ms: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
}

interface Summary {
  total: number;
  provider?: LlmProvider | null;
  model: string | null;
  calls_used: number;
  max_calls: number | null;
  calls_remaining: number | null;
  attempts: Attempt[];
}

export default function AgentAttempts({
  runId,
  eventCount,
  busy,
  bidders,
}: {
  runId: string;
  eventCount: number;
  busy: boolean;
  bidders: Pick<Bidder, 'id' | 'name'>[];
}) {
  const [summary, setSummary] = useState<Summary | null>(null);
  const [error, setError] = useState(false);
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function load() {
      try {
        const next = await request<Summary>(`/runs/${runId}/agent-attempts`, {
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        setSummary(next);
        setError(false);
        // External calls run outside the auction transaction and emit no event until accepted.
        if (busy || next.attempts.some((attempt) => attempt.status === 'running')) {
          timer = setTimeout(() => void load(), 2000);
        }
      } catch {
        if (!controller.signal.aborted) setError(true);
      }
    }
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [runId, eventCount, busy, refresh]);

  const latest = summary?.attempts[0];
  return (
    <div className="agent-attempts">
      {summary?.model && (
        <p>
          {summary.model} · {summary.calls_used} of {summary.max_calls}{' '}
          {providerNames[summary.provider ?? 'openai']} calls used ·{' '}
          <strong>{summary.calls_remaining} remaining</strong>
        </p>
      )}
      <details>
        <summary>
          Agent activity{summary && ` (${summary.total})`}
          {latest && ` · ${outcomes[latest.status] || latest.status}`}
        </summary>
        {error ? (
          <p role="alert">Could not refresh agent activity.</p>
        ) : !summary ? (
          <p>Loading attempts…</p>
        ) : summary.total === 0 ? (
          <p>No agent has acted yet.</p>
        ) : (
          <>
            {summary.total > summary.attempts.length && (
              <p>Showing the latest {summary.attempts.length} attempts.</p>
            )}
            <ol>
              {summary.attempts.map((attempt) => (
                <li key={attempt.id}>
                  <strong>
                    {bidders.find((seat) => seat.id === attempt.actor)?.name ?? attempt.actor}
                  </strong>
                  {' · '}Round {attempt.round} · {outcomes[attempt.status] || attempt.status}
                  {attempt.duration_ms !== null && ` · ${attempt.duration_ms} ms`}
                  {attempt.input_tokens !== null && ` · ${attempt.input_tokens} input tokens`}
                  {attempt.output_tokens !== null && ` · ${attempt.output_tokens} output tokens`}
                </li>
              ))}
            </ol>
          </>
        )}
        <button type="button" className="button secondary" onClick={() => setRefresh((n) => n + 1)}>
          Refresh activity
        </button>
      </details>
    </div>
  );
}
