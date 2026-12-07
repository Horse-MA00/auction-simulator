import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import AgentAttempts from './AgentAttempts';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it('refreshes attempts after a failed turn with no new auction event', async () => {
  const data = {
    total: 1,
    provider: 'openrouter',
    model: 'test-model',
    calls_used: 1,
    max_calls: 1,
    calls_remaining: 0,
    attempts: [
      {
        id: 'attempt',
        actor: 'a',
        round: 1,
        status: 'running',
        duration_ms: null as number | null,
        input_tokens: null,
        output_tokens: null,
      },
    ],
  };
  const fetch = vi.fn(async () => new Response(JSON.stringify(data)));
  vi.stubGlobal('fetch', fetch);
  const props = { runId: 'test', eventCount: 2, bidders: [{ id: 'a', name: 'Aster' }] };
  const view = render(<AgentAttempts {...props} busy />);
  expect(await screen.findByText(/Agent activity .*In progress/)).toBeInTheDocument();
  expect(screen.getByText('0 remaining')).toBeInTheDocument();
  expect(screen.getByText(/1 of 1 OpenRouter calls used/)).toBeVisible();
  data.attempts[0].status = 'key_rejected';
  data.attempts[0].duration_ms = 400;
  view.rerender(<AgentAttempts {...props} busy={false} />);
  const disclosure = await screen.findByText(/Agent activity .*API key or permissions rejected/);
  const user = userEvent.setup();
  await user.click(disclosure);
  const list = within(screen.getByRole('list'));
  expect(list.getByText('Aster')).toBeInTheDocument();
  expect(list.getByText(/Round 1 .*API key or permissions rejected .*400 ms/)).toBeInTheDocument();
  expect(fetch).toHaveBeenCalledWith('/api/runs/test/agent-attempts', expect.anything());
});
