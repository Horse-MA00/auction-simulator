import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';

import Comparison from './Comparison';
import type { LabStrategy } from './api';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const groupId = 'c6cab106-e968-4fe6-a13d-0b902d0a5cf5';
const group = {
  id: groupId,
  kind: 'sealed',
  created_at: '2026-12-07T11:00:00Z',
  seed: 0,
  mechanism: 'first_price_sealed_bid',
  count: 2,
  total: 4,
  model: 'test-model',
  arms: [
    { id: null, label: 'Fixed 80%', markdown: false },
    { id: 'agent-id', label: 'Prompt v1', markdown: true },
  ],
  slots: [0, 1].flatMap((scenario_index) =>
    [null, 'agent-id'].map((agent_id) => ({
      scenario_index,
      agent_id,
      request_id: crypto.randomUUID(),
    })),
  ),
  rows: [],
};

const ok = (value: unknown) => new Response(JSON.stringify(value), { status: 200 });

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
  const createIds: string[] = [];
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
    if (url.includes('/lab/comparisons?')) return ok({ groups: [] });
    const body = JSON.parse(String(init.body));
    if (url.endsWith('/lab/comparisons')) {
      expect(body).toMatchObject({ kind: 'sealed', count: 2, agent_ids: ['agent-id'] });
      expect(body.api_key).toBeUndefined();
      createIds.push(body.id);
      if (createIds.length === 1) throw new TypeError('Lost comparison response');
      return ok(group);
    }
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
  expect(createIds).toHaveLength(2);
  expect(createIds[1]).toBe(createIds[0]);
  const uploaded = requests.filter((trial) => trial.agent_id);
  expect(uploaded[0].request_id).toBe(uploaded[1].request_id);
  expect(uploaded[0].request_id).toBe(group.slots[1].request_id);
  expect(uploaded[0].request_id).not.toBe(uploaded[2].request_id);
  expect(
    within(screen.getByRole('row', { name: /^Fixed 80%/ })).getByText('12.00'),
  ).toBeInTheDocument();
  expect(
    within(screen.getByRole('row', { name: /^Prompt v1/ })).getByText('1 / 2'),
  ).toBeInTheDocument();
  expect(screen.queryByLabelText('OpenAI API key')).not.toBeInTheDocument();
  const failedRun = screen.getByRole('link', { name: 'Open run in a new tab' });
  expect(failedRun).toHaveAttribute('href', `/?run=${uploaded[2].request_id}`);
  expect(failedRun).toHaveAttribute('target', '_blank');
});

const history = {
  ...group,
  rows: group.slots.map((slot) => ({
    ...slot,
    run_id: slot.request_id,
    seed: group.seed,
    mechanism: group.mechanism,
    model: null,
    version: null,
    completed: true,
    error: null,
    won: true,
    utility: slot.agent_id ? 24 : 12,
    revenue: 8,
    efficiency: 1,
  })),
};
it('opens a saved comparison in a fresh session using only read requests', async () => {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    expect(init?.method ?? 'GET').toBe('GET');
    if (url.includes('/lab/comparisons?kind=sealed')) return ok({ groups: [group] });
    if (url.endsWith('/lab/comparisons/' + groupId)) return ok(history);
    throw Error('Unexpected request ' + url);
  });
  vi.stubGlobal('fetch', fetchMock);
  const user = userEvent.setup();
  render(<Comparison strategies={[]} defaultModel="test-model" />);
  await user.click(await screen.findByRole('button', { name: 'Open comparison' }));
  expect(
    await screen.findByText('Opened saved comparison · 4 of 4 trials recorded.'),
  ).toBeVisible();
  expect(within(screen.getByRole('row', { name: /^Prompt v1/ })).getByText('24.00')).toBeVisible();
  await user.click(screen.getByText('Individual trial results (4)'));
  const trialLinks = screen.getAllByRole('link', { name: 'Open settled run' });
  expect(trialLinks.map((link) => link.getAttribute('href'))).toEqual(
    group.slots.map((slot) => '/?run=' + slot.request_id),
  );
  expect(screen.getByRole('button', { name: 'Download trial CSV' })).toBeVisible();
});

it.each([
  ['one remaining Markdown call', 3],
  ['only a programmed trial remaining', 2],
] as const)('resumes a saved comparison with %s', async (_, missing) => {
  const saved = {
    ...history,
    rows: history.rows
      .filter((_, index) => index !== missing)
      .map((row, index) =>
        index === 1 ? { ...row, completed: false, error: 'Previously recorded failure' } : row,
      ),
  };
  const expected = history.slots[missing];
  const submitted: unknown[] = [];
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
    if (url.includes('/lab/comparisons?kind=sealed')) return ok({ groups: [saved] });
    if (url.endsWith('/lab/comparisons/' + groupId)) return ok(saved);
    expect(url).toBe('/api/lab/comparison/trials');
    const body = JSON.parse(String(init.body));
    submitted.push(body);
    return ok(history.rows[missing]);
  });
  const user = userEvent.setup();
  render(<Comparison strategies={[]} defaultModel="different-default" />);
  await user.click(await screen.findByRole('button', { name: 'Open comparison' }));
  const resume = await screen.findByRole('button', { name: 'Resume remaining trials' });
  expect(submitted).toEqual([]);
  if (expected.agent_id) {
    await user.click(resume);
    expect(submitted).toEqual([]);
    await user.type(screen.getByLabelText('OpenAI API key'), 'test-only');
  } else {
    expect(screen.queryByLabelText('OpenAI API key')).not.toBeInTheDocument();
  }
  await user.click(resume);
  expect(await screen.findByText('Comparison finished · 4 trials.')).toBeVisible();
  expect(submitted).toEqual([
    {
      ...expected,
      seed: saved.seed,
      mechanism: saved.mechanism,
      ...(expected.agent_id ? { model: saved.model, api_key: 'test-only' } : {}),
    },
  ]);
  expect(screen.queryByRole('button', { name: 'Resume remaining trials' })).not.toBeInTheDocument();
  expect(screen.queryByLabelText('OpenAI API key')).not.toBeInTheDocument();
});
