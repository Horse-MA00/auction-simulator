import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import App from './App';
import SequentialAuctions from './SequentialAuctions';
import {
  chances,
  importComparison,
  planComparison,
  readPlan,
  type Campaign,
  type Chance,
  type Policy,
} from './sequential-results';

afterEach(() => {
  cleanup();
  sessionStorage.clear();
  vi.unstubAllGlobals();
});

function snapshot(policy: Policy, chance: Chance, checkpoint: boolean, round: number): Campaign {
  let balance = 500;
  const history = Array.from({ length: round - 1 }, (_, i) => {
    const bid = i === 8 && chance === 80 ? null : Math.min(64, balance);
    const price = i === 9 ? 70 : 50;
    const value = i === 9 ? 120 : 80;
    const won = bid !== null && bid > price;
    const payment = won ? price : 0;
    balance -= payment;
    return {
      round: i + 1,
      bid,
      highest_rival_bid: price,
      payment,
      utility: won ? value - payment : 0,
      valuation: value,
      balance_after: balance,
      won,
      inherited: checkpoint && i < 8,
    };
  });
  return {
    id: policy + '-' + chance,
    policy,
    chance,
    seed: 2,
    checkpoint,
    round,
    balance: history.at(-1)?.balance_after ?? 500,
    total_utility: history.reduce((sum, row) => sum + row.utility, 0),
    history,
  };
}
const json = (value: unknown) =>
  new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } });

it('opens sequential auctions directly from the Experiment Lab without starting any runs', async () => {
  const fetchMock = vi.fn(async (url: string) => {
    if (url === '/api/auth/me')
      return json({
        user: { id: 'admin', username: 'researcher', role: 'admin' },
        csrf_token: 'test-token',
      });
    if (url === '/api/runs') return json({ runs: [] });
    throw new Error('Unexpected request ' + url);
  });
  vi.stubGlobal('fetch', fetchMock);
  const user = userEvent.setup();
  render(<App />);
  await user.click(await screen.findByRole('button', { name: 'Sequential auctions' }));
  expect(
    screen.getByRole('heading', { name: 'Ten-round second-price auction' }),
  ).toBeInTheDocument();
  expect(screen.getByRole('radio', { name: 'Matched round-nine checkpoint' })).toBeChecked();
  expect(screen.getByRole('checkbox', { name: 'Include DeepSeek' })).not.toBeChecked();
  expect(fetchMock.mock.calls.every(([url]) => !url.startsWith('/api/lab/'))).toBe(true);
});

it('pairs both conditions, reconciles a lost model response and reopens without rerunning a decision', async () => {
  const states = new Map<string, Campaign>();
  let lost = false;
  const fetchMock = vi.fn(async (url: string, init: RequestInit) => {
    const body = init.body ? JSON.parse(String(init.body)) : null;
    if (url === '/api/lab/sequential/runs') {
      expect(body).toEqual({
        request_id: expect.any(String),
        policy: expect.any(String),
        chance: expect.any(Number),
        seed: 2,
        checkpoint: true,
      });
      const state = snapshot(body.policy, body.chance, body.checkpoint, 9);
      states.set(state.id, state);
      return json(state);
    }
    const [, id, action] = url.match(/^\/api\/lab\/sequential\/runs\/([\w-]+)(\/advance)?$/)!;
    const previous = states.get(id)!;
    if (!action) {
      expect(body).toBeNull();
      return json(previous);
    }
    expect(body).toEqual({
      expected_round: previous.round,
      ...(previous.policy === 'deepseek' ? { api_key: 'test-key' } : {}),
    });
    const next = snapshot(previous.policy, previous.chance, true, previous.round + 1);
    states.set(id, next);
    if (next.policy === 'deepseek' && !lost) {
      lost = true;
      throw new TypeError('Lost response');
    }
    return json(next);
  });
  vi.stubGlobal('fetch', fetchMock);
  const user = userEvent.setup();
  const view = render(<SequentialAuctions userId="admin" />);
  await user.clear(screen.getByLabelText('Draw seed'));
  await user.type(screen.getByLabelText('Draw seed'), '2');
  await user.click(screen.getByRole('checkbox', { name: 'Include DeepSeek' }));
  await user.type(screen.getByLabelText('DeepSeek API key', { exact: false }), 'test-key');
  expect(screen.getByText('Up to 4 model calls for the remaining rounds.')).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Run comparison' }));
  expect(await screen.findByText('Comparison complete.')).toBeInTheDocument();
  const deepseek = within(screen.getByRole('region', { name: 'Paired policy results' })).getByRole(
    'row',
    { name: /DeepSeek/ },
  );
  expect(within(deepseek).getByText('Abstained')).toBeInTheDocument();
  expect(within(deepseek).getByText('64')).toBeInTheDocument();
  expect(states.size).toBe(8);
  expect(fetchMock.mock.calls.filter(([path]) => path.endsWith('/advance'))).toHaveLength(16);
  expect(
    fetchMock.mock.calls.filter(
      ([path, init]) => path.includes('/deepseek') && init.method === 'POST',
    ),
  ).toHaveLength(4);
  expect(sessionStorage.getItem('sequential-v1:admin')).not.toContain('test-key');
  view.unmount();
  fetchMock.mockClear();
  render(<SequentialAuctions userId="admin" />);
  expect(await screen.findByRole('button', { name: 'Download comparison JSON' })).toBeEnabled();
  expect(fetchMock).toHaveBeenCalledTimes(8);
  expect(fetchMock.mock.calls.every(([, init]) => init.method === undefined)).toBe(true);
});

it('shows a complete read-only JSON comparison with no backend requests', async () => {
  const runs = planComparison(2, false, true).arms.map((arm) =>
    snapshot(arm.policy, arm.chance, false, 11),
  );
  const payload = JSON.stringify({ format: 'auction-lab-sequential-v1', runs });
  expect(() =>
    importComparison(JSON.stringify({ format: 'auction-lab-sequential-v1', runs: runs.slice(1) })),
  ).toThrow();
  const fetchMock = vi.fn();
  vi.stubGlobal('fetch', fetchMock);
  const user = userEvent.setup();
  render(<SequentialAuctions userId="admin" />);
  await user.click(screen.getByText('Open saved comparison'));
  const file = new File([payload], 'full.json', { type: 'application/json' });
  Object.defineProperty(file, 'text', { value: async () => payload });
  await user.upload(screen.getByLabelText('Comparison JSON'), file);
  expect(await screen.findByText('Opened saved comparison in read-only mode.')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Run comparison' })).not.toBeInTheDocument();
  await user.selectOptions(screen.getByLabelText('Policy and final-round chance'), 'deepseek-80');
  const ledger = within(screen.getByRole('table', { name: 'DeepSeek at 80% · credits' }));
  expect(ledger.getAllByRole('row')).toHaveLength(11);
  expect(ledger.getByRole('rowheader', { name: '9' })).toBeInTheDocument();
  expect(fetchMock).not.toHaveBeenCalled();
  await user.click(screen.getByRole('button', { name: 'Close saved comparison' }));
  expect(screen.getByRole('button', { name: 'Run comparison' })).toBeEnabled();
});

it('resumes a five-probability, ten-round comparison after creation loses its response', async () => {
  let fail = true;
  const states = new Map<string, Campaign>();
  const creates: string[] = [];
  const fetchMock = vi.fn(async (url: string, init: RequestInit) => {
    const body = JSON.parse(String(init.body));
    if (url === '/api/lab/sequential/runs') {
      expect(body.checkpoint).toBe(false);
      creates.push(body.request_id);
      const state = snapshot(body.policy, body.chance, false, 1);
      states.set(state.id, state);
      if (fail) {
        fail = false;
        throw new TypeError('Disconnected');
      }
      return json(state);
    }
    const id = url.split('/').at(-2)!;
    const state = states.get(id)!;
    expect(body).toEqual({ expected_round: state.round });
    const next = snapshot(state.policy, state.chance, false, state.round + 1);
    states.set(id, next);
    return json(next);
  });
  vi.stubGlobal('fetch', fetchMock);
  const user = userEvent.setup();
  render(<SequentialAuctions userId="admin" />);
  await user.click(screen.getByRole('radio', { name: 'Full ten rounds' }));
  for (const chance of [50, 60, 70]) {
    await user.click(screen.getByRole('checkbox', { name: chance + '%' }));
  }
  const model = screen.getByRole('checkbox', { name: 'Include DeepSeek' });
  await user.click(model);
  expect(screen.getByText('Up to 50 model calls for the remaining rounds.')).toBeInTheDocument();
  await user.click(model);
  await user.click(screen.getByRole('button', { name: 'Run comparison' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Disconnected');
  await user.click(screen.getByRole('button', { name: 'Resume comparison' }));
  expect(await screen.findByText('Comparison complete.')).toBeInTheDocument();
  expect(creates[0]).toBe(creates[1]);
  expect(new Set(creates).size).toBe(15);
  expect(fetchMock.mock.calls.filter(([url]) => url.endsWith('/advance'))).toHaveLength(150);
  for (const chance of chances) {
    expect(
      screen.getByRole('columnheader', { name: 'Bid at ' + chance + '%' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('columnheader', { name: 'Utility at ' + chance + '%' }),
    ).toBeInTheDocument();
  }
});

it('keeps legacy plans and validates every selected probability on import', () => {
  const legacy = planComparison(2, true, false);
  sessionStorage.setItem('old', JSON.stringify({ checkpoint: true, seed: 2, arms: legacy.arms }));
  expect(readPlan('old')).toEqual(legacy);
  for (const selected of [[60], [50, 60, 70], [...chances]] as Chance[][]) {
    const plan = planComparison(2, true, false, selected);
    sessionStorage.setItem('new', JSON.stringify(plan));
    expect(readPlan('new')).toEqual(plan);
    const runs = plan.arms.map((arm) => snapshot(arm.policy, arm.chance, true, 11));
    const file = { format: 'auction-lab-sequential-v1', chances: selected, runs };
    expect(importComparison(JSON.stringify(file))).toEqual(runs);
    expect(() =>
      importComparison(
        JSON.stringify({ ...file, runs: runs.filter((r) => r.chance !== selected[0]) }),
      ),
    ).toThrow();
    expect(() =>
      importComparison(JSON.stringify({ ...file, chances: [...selected, 45] })),
    ).toThrow();
    expect(() =>
      importComparison(JSON.stringify({ ...file, chances: [...selected, selected[0]] })),
    ).toThrow();
  }
});

it('requires at least one probability and accepts a single intermediate probability', async () => {
  const fetchMock = vi.fn();
  vi.stubGlobal('fetch', fetchMock);
  const user = userEvent.setup();
  render(<SequentialAuctions userId="admin" />);
  const first = screen.getByRole('checkbox', { name: '80%' });
  await user.click(first);
  await user.click(screen.getByRole('checkbox', { name: '40%' }));
  await user.click(screen.getByRole('button', { name: 'Run comparison' }));
  expect(first).toBeInvalid();
  expect(fetchMock).not.toHaveBeenCalled();
  await user.click(screen.getByRole('checkbox', { name: '60%' }));
  expect(first).toBeValid();
  await user.click(screen.getByRole('checkbox', { name: 'Include DeepSeek' }));
  expect(screen.getByText('Up to 2 model calls for the remaining rounds.')).toBeInTheDocument();
});
