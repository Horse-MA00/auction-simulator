import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';

import Comparison from './Comparison';
import type { LabStrategy } from './api';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it('retries one lost response using its original ID and aggregates matching completed trials', async () => {
  const agent: LabStrategy = {
    id: 'agent-id',
    name: 'Prompt',
    version: 1,
    kind: 'markdown',
    sha256: 'sha',
    created_at: 'today',
  };
  const requests: {
    request_id: string;
    agent_id: string | null;
    api_key?: string;
    scenario_index: number;
  }[] = [];
  let retry = false;
  vi.stubGlobal('fetch', async (_url: string, init: RequestInit) => {
    const body = JSON.parse(String(init.body));
    requests.push(body);
    if (body.agent_id && !retry) {
      retry = true;
      throw new TypeError('Lost response');
    }
    const failed = body.agent_id && body.scenario_index === 1;
    return new Response(
      JSON.stringify({
        ...body,
        completed: !failed,
        run_id: body.request_id,
        error: failed ? 'OpenAI declined this decision' : null,
        utility: body.scenario_index === 0 ? 12 : 1000,
        revenue: 50,
        efficiency: 0.5,
        won: true,
      }),
      { status: 200, headers: { 'Content-Type': 'application/json' } },
    );
  });
  const user = userEvent.setup();
  render(<Comparison strategies={[agent]} defaultModel="test-model" />);
  await user.click(screen.getByLabelText('Prompt v1 · markdown'));
  await user.clear(screen.getByLabelText('Scenarios (1–10)'));
  await user.type(screen.getByLabelText('Scenarios (1–10)'), '2');
  await user.type(screen.getByLabelText('OpenAI API key'), 'fake-key');
  await user.click(screen.getByRole('button', { name: 'Run paired trials' }));
  expect(await screen.findByText('Comparison finished · 4 trials.')).toBeInTheDocument();
  expect(
    requests.filter((trial) => !trial.agent_id).every((trial) => trial.api_key === undefined),
  ).toBe(true);
  const uploaded = requests.filter((trial) => trial.agent_id);
  expect(uploaded[0].request_id).toBe(uploaded[1].request_id);
  expect(uploaded[0].request_id).not.toBe(uploaded[2].request_id);
  expect(
    within(screen.getByRole('row', { name: /^Fixed 80%/ })).getByText('12.00'),
  ).toBeInTheDocument();
  expect(
    within(screen.getByRole('row', { name: /^Prompt v1/ })).getByText('1 / 2'),
  ).toBeInTheDocument();
  expect(screen.getByLabelText('OpenAI API key')).toHaveValue('');
  const failedRun = screen.getByRole('link', { name: 'Open run in a new tab' });
  expect(failedRun).toHaveAttribute('href', `/?run=${uploaded[2].request_id}`);
  expect(failedRun).toHaveAttribute('target', '_blank');
});
