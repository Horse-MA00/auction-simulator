import { act, cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';

import Comparison from './Comparison';
import type { LabStrategy } from './api';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const groupId = 'c6cab106-e968-4fe6-a13d-0b902d0a5cf5';
const defaultModels = { openai: 'test-model', openrouter: 'openai/gpt-4o-mini' };
const fakeRouterKey = 'sk-or-v1-test-only';
const agent: LabStrategy = {
  id: 'agent-id',
  name: 'Prompt',
  version: 1,
  kind: 'markdown',
  sha256: 'sha',
  created_at: 'today',
};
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
  const requests: {
    request_id: string;
    agent_id: string | null;
    api_key?: string;
    scenario_index: number;
  }[] = [];
  let retry = false;
  const routerGroup = { ...group, provider: 'openrouter', model: 'openai/gpt-4o-mini' };
  const createIds: string[] = [];
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
    if (url.includes('/lab/comparisons?')) return ok({ groups: [] });
    const body = JSON.parse(String(init.body));
    if (url.endsWith('/lab/comparisons')) {
      expect(body).toMatchObject({
        kind: 'sealed',
        count: 2,
        agent_ids: ['agent-id'],
        provider: 'openrouter',
        model: routerGroup.model,
      });
      expect(body.api_key).toBeUndefined();
      createIds.push(body.id);
      if (createIds.length === 1) throw new TypeError('Lost comparison response');
      return ok(routerGroup);
    }
    requests.push(body);
    expect(body.api_key).toBe(body.agent_id ? fakeRouterKey : undefined);
    expect(body.provider).toBe(body.agent_id ? 'openrouter' : undefined);
    expect(body.model).toBe(body.agent_id ? routerGroup.model : undefined);
    if (body.agent_id && !retry) {
      retry = true;
      throw new TypeError('Lost response');
    }
    const failed = body.agent_id && body.scenario_index === 1;
    return new Response(
      JSON.stringify({
        seed: body.seed,
        scenario_index: body.scenario_index,
        mechanism: body.mechanism,
        agent_id: body.agent_id,
        model: body.model ?? null,
        provider: body.provider ?? null,
        completed: !failed,
        run_id: body.request_id,
        error: failed ? 'OpenRouter declined this decision' : null,
        utility: body.scenario_index === 0 ? 12 : 1000,
        revenue: 50,
        efficiency: 0.5,
        won: true,
      }),
      { status: 200, headers: { 'Content-Type': 'application/json' } },
    );
  });
  const user = userEvent.setup();
  render(<Comparison strategies={[agent]} defaultModels={defaultModels} />);
  await user.click(screen.getByLabelText('Prompt v1 · markdown'));
  await user.clear(screen.getByLabelText('Scenarios (1–10)'));
  await user.type(screen.getByLabelText('Scenarios (1–10)'), '2');
  await user.type(screen.getByLabelText('OpenAI API key'), 'fake-key');
  await user.selectOptions(screen.getByLabelText('Model provider'), 'openrouter');
  expect(screen.getByLabelText('OpenRouter API key')).toHaveValue('');
  expect(screen.getByLabelText('OpenRouter model')).toHaveValue(routerGroup.model);
  expect(screen.getByText(/Up to 2 OpenRouter calls/)).toBeVisible();
  await user.type(screen.getByLabelText('OpenRouter API key'), fakeRouterKey);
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
  expect(screen.queryByLabelText(/API key/)).not.toBeInTheDocument();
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

it.each(['settled', 'lost'])(
  'stops sending trials after unmount with a %s response',
  async (outcome) => {
    const saved = {
      ...history,
      provider: 'openrouter',
      model: 'openai/gpt-4o-mini',
      rows: [history.rows[0]],
    };
    let finish!: () => void;
    const trialResponse = new Promise<Response>((resolve, reject) => {
      finish = () =>
        outcome === 'lost'
          ? reject(new TypeError('Connection lost'))
          : resolve(ok(history.rows[1]));
    });
    const trial = vi.fn(() => trialResponse);
    vi.stubGlobal('fetch', async (url: string) => {
      if (url.includes('/lab/comparisons?kind=sealed')) return ok({ groups: [saved] });
      if (url.endsWith('/lab/comparisons/' + groupId)) return ok(saved);
      expect(url).toBe('/api/lab/comparison/trials');
      return trial();
    });
    const user = userEvent.setup();
    const view = render(<Comparison strategies={[]} defaultModels={defaultModels} />);
    await user.click(await screen.findByRole('button', { name: 'Open comparison' }));
    await user.type(await screen.findByLabelText('OpenRouter API key'), fakeRouterKey);
    await user.click(screen.getByRole('button', { name: 'Resume remaining trials' }));
    expect(trial).toHaveBeenCalledTimes(1);
    view.unmount();
    await act(async () => finish());
    expect(trial).toHaveBeenCalledTimes(1);
  },
);

it('opens a saved comparison in a fresh session using only read requests', async () => {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    expect(init?.method ?? 'GET').toBe('GET');
    if (url.includes('/lab/comparisons?kind=sealed')) return ok({ groups: [group] });
    if (url.endsWith('/lab/comparisons/' + groupId)) return ok(history);
    throw Error('Unexpected request ' + url);
  });
  vi.stubGlobal('fetch', fetchMock);
  const user = userEvent.setup();
  render(<Comparison strategies={[]} defaultModels={defaultModels} />);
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
  ['one legacy Markdown call', 3, undefined, 'OpenAI', 'test-model'],
  ['one OpenRouter call', 3, 'openrouter', 'OpenRouter', 'anthropic/test-model'],
  ['only a programmed trial remaining', 2, 'openrouter', 'OpenRouter', 'anthropic/test-model'],
] as const)('resumes a saved comparison with %s', async (_, missing, provider, name, model) => {
  const saved = {
    ...history,
    provider,
    model,
    rows: history.rows
      .filter((_, index) => index !== missing)
      .map((row, index) =>
        index === 1 ? { ...row, completed: false, error: 'Previously recorded failure' } : row,
      ),
  };
  const expected = history.slots[missing];
  const apiKey = provider === 'openrouter' ? fakeRouterKey : 'test-only';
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
  render(<Comparison strategies={[agent]} defaultModels={defaultModels} />);
  await user.click(screen.getByLabelText('Prompt v1 · markdown'));
  await user.type(screen.getByLabelText('OpenAI API key'), 'unused-draft-key');
  await user.click(await screen.findByRole('button', { name: 'Open comparison' }));
  const resume = await screen.findByRole('button', { name: 'Resume remaining trials' });
  expect(submitted).toEqual([]);
  expect(
    screen.getByText(
      (_, el) => el?.tagName === 'P' && !!el.textContent?.includes(`${name} · ${model}`),
    ),
  ).toBeVisible();
  expect(screen.queryByLabelText('Model provider')).not.toBeInTheDocument();
  if (expected.agent_id) {
    expect(screen.getByLabelText(`${name} API key`)).toHaveValue('');
    await user.click(resume);
    expect(submitted).toEqual([]);
    expect(screen.getByText(new RegExp(`Up to 1 ${name} call using`))).toBeVisible();
    await user.type(screen.getByLabelText(`${name} API key`), apiKey);
  } else {
    expect(screen.queryByLabelText(/API key/)).not.toBeInTheDocument();
  }
  await user.click(resume);
  expect(await screen.findByText('Comparison finished · 4 trials.')).toBeVisible();
  expect(submitted).toEqual([
    {
      ...expected,
      seed: saved.seed,
      mechanism: saved.mechanism,
      ...(expected.agent_id
        ? { provider: provider ?? 'openai', model: saved.model, api_key: apiKey }
        : {}),
    },
  ]);
  expect(screen.queryByRole('button', { name: 'Resume remaining trials' })).not.toBeInTheDocument();
  expect(screen.queryByLabelText(/API key/)).not.toBeInTheDocument();
});
