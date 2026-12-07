import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import { Setup } from './AuctionSetup';
import { StrategyLibrary } from './StrategyLibrary';
import type { AuctionEvent, LabStrategy, Run, Session, StrategyCatalog } from './api';

const catalog: StrategyCatalog = {
  first_price_sealed_bid: ['fixed_80', 'truthful'],
  second_price_sealed_bid: ['fixed_80', 'truthful'],
  japanese_auction: ['value_threshold'],
  xor_combinatorial: ['bundle_80'],
};
const uploaded: LabStrategy = {
  id: 'test-md-version',
  name: 'Frugal bidder',
  version: 2,
  kind: 'markdown',
  sha256: 'test-hash',
  created_at: '2026-11-29',
};
const admin: Session = {
  user: { id: 'admin-1', username: 'researcher', role: 'admin' },
  csrf_token: 'admin-csrf',
};
const created: Run = {
  id: 'run-test',
  item_name: 'GPU time allocation',
  reserve_price: 400,
  mechanism: 'first_price_sealed_bid',
  status: 'created',
  round: 1,
  created_at: '2026-10-28T09:00:00Z',
  updated_at: '2026-10-28T09:00:00Z',
  bidders: [
    { id: 'bidder_1', name: 'Aster', valuation: 1000, budget: 1000 },
    { id: 'bidder_2', name: 'Birch', valuation: 900, budget: 1000 },
    { id: 'bidder_3', name: 'Cedar', valuation: 1200, budget: 1500 },
  ],
  responded: [],
  bids: {},
  results: null,
  event_count: 1,
};
const settled: Run = {
  ...created,
  status: 'settled',
  event_count: 7,
  responded: ['bidder_1', 'bidder_2', 'bidder_3'],
  bids: { bidder_1: 800, bidder_2: 720, bidder_3: 960 },
  results: {
    winner_id: 'bidder_3',
    winning_bid: 960,
    revenue: 960,
    outcomes: [
      { bidder_id: 'bidder_1', valuation: 1000, bid: 800, payment: 0, utility: 0, won: false },
      { bidder_id: 'bidder_2', valuation: 900, bid: 720, payment: 0, utility: 0, won: false },
      { bidder_id: 'bidder_3', valuation: 1200, bid: 960, payment: 960, utility: 240, won: true },
    ],
  },
};
const events: AuctionEvent[] = Array.from({ length: 7 }, (_, i) => ({
  seq: i + 1,
  type: i === 6 ? 'auction_settled' : 'message_received',
  actor: 'auctioneer',
  round: 1,
  visibility: 'public',
  payload: {},
  created_at: created.created_at,
}));
const respond = (data: unknown, status = 200) =>
  Promise.resolve(
    new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } }),
  );

function mockFetch(
  handler: (url: string, options?: RequestInit) => Promise<Response>,
  session: Session | null = admin,
) {
  const mock = vi.fn((url: string, options?: RequestInit) => {
    if (url === '/api/auth/me')
      return session ? respond(session) : respond({ detail: 'Sign in required.' }, 401);
    if (url === '/api/lab/catalog')
      return respond({ mechanisms: catalog, default_model: 'test-model' });
    if (url === '/api/lab/strategies' && options?.method !== 'POST')
      return respond({ strategies: [uploaded] });
    return handler(url, options);
  });
  vi.stubGlobal('fetch', mock);
  return mock;
}
function runRoutes(run: Run) {
  return (url: string) => {
    if (url === '/api/runs') return respond({ runs: [run] });
    if (url.endsWith('/events')) return respond({ events });
    if (url.endsWith('/replay?through=1')) return respond(created);
    if (url === '/api/runs/run-test') return respond(run);
    return respond({ detail: 'Not found' }, 404);
  };
}
class FakeSocket {
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onmessage: ((message: { data: string }) => void) | null = null;
  close() {}
}
beforeEach(() => {
  vi.stubGlobal('WebSocket', FakeSocket);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('administrator workbench', () => {
  it('creates a strategy experiment and includes the session CSRF token', async () => {
    const fetchMock = mockFetch((url, options) => {
      if (url === '/api/runs' && options?.method === 'POST') return respond(created, 201);
      if (url === '/api/runs') return respond({ runs: [] });
      if (url.endsWith('/events')) return respond({ events: [events[0]] });
      if (url === '/api/runs/run-test') return respond(created);
      return respond({}, 404);
    });
    render(<App />);
    await userEvent.click(await screen.findByRole('button', { name: 'New experiment' }));
    expect(screen.getByRole('textbox', { name: 'Item name' })).toHaveValue('item');
    expect(screen.getByRole('spinbutton', { name: 'Reserve price' })).toHaveValue(0);
    await userEvent.click(screen.getByRole('button', { name: 'Create auction →' }));
    await screen.findByText('Ready to open');
    const call = fetchMock.mock.calls.find(
      ([url, options]) => url === '/api/runs' && options?.method === 'POST',
    );
    const payload = JSON.parse(call?.[1]?.body as string);
    expect(payload).toMatchObject({ item_name: 'item', reserve_price: 0 });
    expect(payload.bidders[0]).toMatchObject({ id: 'bidder_1', valuation: 1000 });
    expect(call?.[1]?.headers).toMatchObject({ 'X-CSRF-Token': 'admin-csrf' });
    expect(screen.getAllByText('Waiting')).toHaveLength(3);
    expect(screen.getByRole('button', { name: 'Step once →' })).toBeEnabled();
  });

  it('sends the selected auction format and shows its settlement rule', async () => {
    const fetchMock = mockFetch((url, options) => {
      if (url === '/api/runs' && options?.method === 'POST')
        return respond({ ...created, mechanism: 'second_price_sealed_bid' }, 201);
      if (url === '/api/runs') return respond({ runs: [] });
      if (url.endsWith('/events')) return respond({ events: [events[0]] });
      if (url === '/api/runs/run-test')
        return respond({ ...created, mechanism: 'second_price_sealed_bid' });
      return respond({}, 404);
    });
    render(<App />);
    await userEvent.click(await screen.findByRole('button', { name: 'New experiment' }));
    expect(screen.getByText(/pays its own bid\. Everyone else pays nothing/)).toBeInTheDocument();
    await userEvent.selectOptions(
      screen.getByRole('combobox', { name: 'Auction format' }),
      'second_price_sealed_bid',
    );
    expect(
      screen.getByText(/the higher of the reserve and the next-highest bid/),
    ).toBeInTheDocument();
    await userEvent.selectOptions(
      screen.getByRole('combobox', { name: 'Bidder 1 strategy' }),
      'truthful',
    );
    await userEvent.click(screen.getByRole('button', { name: 'Create auction →' }));
    expect(await screen.findByText('Second-price sealed-bid')).toBeInTheDocument();
    const call = fetchMock.mock.calls.find(
      ([url, options]) => url === '/api/runs' && options?.method === 'POST',
    );
    expect(JSON.parse(call?.[1]?.body as string)).toMatchObject({
      mechanism: 'second_price_sealed_bid',
      bidders: [{ strategy: 'truthful' }, expect.any(Object), expect.any(Object)],
    });
  });

  it.each([
    ['openai', 'OpenAI', 'experiment-model'],
    ['openrouter', 'OpenRouter', 'anthropic/claude-sonnet-4.5:free'],
  ] as const)(
    'pins the %s provider, Markdown version, call cap and model in the run',
    async (provider, name, model) => {
      const create = vi.fn();
      render(<Setup onCreate={create} busy={false} assets={[uploaded]} catalog={catalog} />);
      await userEvent.selectOptions(
        screen.getByRole('combobox', { name: 'Bidder 1 strategy' }),
        uploaded.id,
      );
      const selector = screen.getByLabelText('Model provider');
      expect(selector).toHaveValue('openai');
      await userEvent.selectOptions(selector, provider);
      const input = screen.getByLabelText(`${name} model`);
      if (provider === 'openrouter') {
        expect(input).toHaveValue('openai/gpt-4o-mini');
        await userEvent.clear(input);
        await userEvent.type(input, 'gpt-4o-mini');
        expect(input).toBeInvalid();
      }
      await userEvent.clear(input);
      await userEvent.type(input, model);
      expect(input).toBeValid();
      expect(screen.getByLabelText(`Maximum ${name} calls`)).toHaveValue(25);
      expect(screen.queryByLabelText(/API key/i)).not.toBeInTheDocument();
      await userEvent.click(screen.getByRole('button', { name: 'Create auction →' }));
      const payload = JSON.parse(JSON.stringify(create.mock.calls[0][0]));
      expect(payload).toMatchObject({
        llm_provider: provider,
        llm_model: model,
        max_llm_calls: 25,
      });
      expect(payload).not.toHaveProperty('api_key');
      expect(payload.bidders[0].agent_id).toBe(uploaded.id);
      expect(payload.bidders[0]).not.toHaveProperty('strategy');
    },
  );

  it.each([
    [undefined, 'OpenAI', 'test-model'],
    ['openrouter', 'OpenRouter', 'openai/test-model'],
  ] as const)(
    'uses the pinned %s run provider for step and execute, clearing its key when leaving',
    async (provider, name, model) => {
      const apiKey = provider === 'openrouter' ? 'sk-or-v1-test-only' : 'unit-test-transient';
      let current: Run = {
        ...created,
        llm_provider: provider,
        llm_model: model,
        max_llm_calls: 8,
        next_actor: 'auctioneer',
        bidders: created.bidders.map((bidder, i) =>
          i === 0 ? { ...bidder, agent_id: uploaded.id, agent_kind: 'markdown' } : bidder,
        ),
      };
      const fetchMock = mockFetch((url, options) => {
        if (url.endsWith('/advance') && options?.method === 'POST') {
          current = {
            ...current,
            status: 'collecting',
            next_actor: current.next_actor === 'auctioneer' ? 'bidder_1' : 'bidder_2',
            event_count: current.event_count + 1,
          };
          return respond(current);
        }
        if (url.endsWith('/execute') && options?.method === 'POST') return respond(current);
        return runRoutes(current)(url);
      });
      render(<App />);
      await userEvent.click(await screen.findByRole('button', { name: /GPU time allocation/ }));
      await userEvent.click(await screen.findByRole('button', { name: 'Run to end' }));
      expect(
        await screen.findByText(`Enter your ${name} API key for this bidder’s turn.`),
      ).toBeVisible();
      expect(fetchMock.mock.calls.some(([url]) => url.endsWith('/execute'))).toBe(false);
      await userEvent.type(await screen.findByLabelText(`Your ${name} API key`), apiKey);
      await userEvent.click(screen.getByRole('button', { name: 'Step once →' }));
      await userEvent.click(screen.getByRole('button', { name: 'Step once →' }));
      const advances = fetchMock.mock.calls
        .filter(([url]) => url.endsWith('/advance'))
        .map(([, options]) => JSON.parse(options?.body as string));
      expect(advances).toEqual([
        { expected_event_count: 1 },
        { expected_event_count: 2, api_key: apiKey, model },
      ]);
      await userEvent.click(screen.getByRole('button', { name: 'Run to end' }));
      const execute = fetchMock.mock.calls.find(([url]) => url.endsWith('/execute'));
      expect(JSON.parse(String(execute?.[1]?.body))).toEqual({
        expected_event_count: 3,
        model,
        api_key: apiKey,
      });
      await userEvent.click(screen.getByRole('button', { name: 'Auction runs' }));
      await userEvent.click(await screen.findByRole('button', { name: /GPU time allocation/ }));
      expect(await screen.findByLabelText(`Your ${name} API key`)).toHaveValue('');
    },
  );

  it('uploads the original text and file type to the strategy library', async () => {
    const fetchMock = mockFetch((url, options) => {
      if (url === '/api/lab/strategies' && options?.method === 'POST')
        return respond(uploaded, 201);
      return respond({ runs: [] });
    });
    render(<App />);
    await userEvent.click(await screen.findByRole('button', { name: 'Strategy library' }));
    const source = '# Bidder\n  Sizing rule.\n';
    const file = new File([source], 'frugal.md', { type: 'text/markdown' });
    Object.defineProperty(file, 'arrayBuffer', {
      value: async () => new TextEncoder().encode(source).buffer,
    });
    await userEvent.upload(await screen.findByLabelText('Python class or Agent Markdown'), file);
    expect(screen.getByLabelText('Strategy name')).toHaveValue('frugal');
    expect(screen.getByLabelText('Strategy name')).toBeValid();
    // jsdom's native file validity does not see user-event's FileList.
    fireEvent.submit(screen.getByRole('form', { name: 'Upload a strategy' }));
    expect(await screen.findByRole('status')).toHaveTextContent('is ready');
    const upload = fetchMock.mock.calls.find(
      ([url, options]) => url === '/api/lab/strategies' && options?.method === 'POST',
    );
    expect(JSON.parse(upload?.[1]?.body as string)).toEqual({
      name: 'frugal',
      kind: 'markdown',
      source,
    });
  });

  it('reuses a strategy source request when reopened while loading and after success', async () => {
    const source = '# Frugal bidder\n\nBid below your value.\n';
    let finishRequest!: () => void;
    const pending = new Promise<void>((resolve) => {
      finishRequest = resolve;
    });
    const sourceUrl = '/api/lab/strategies/test-md-version/source';
    const fetchMock = mockFetch((url) => {
      if (url === sourceUrl) return pending.then(() => respond({ ...uploaded, source }));
      return respond({ runs: [] });
    });
    const sourceRequests = () => fetchMock.mock.calls.filter(([url]) => url === sourceUrl);
    render(<App />);
    await userEvent.click(await screen.findByRole('button', { name: 'Strategy library' }));
    const toggle = await screen.findByRole('button', {
      name: 'View source of Frugal bidder Agent Markdown v2',
    });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(sourceRequests()).toHaveLength(0);
    await userEvent.click(toggle);
    expect(screen.getByRole('status')).toHaveTextContent('Loading source');
    await userEvent.click(toggle);
    await userEvent.click(toggle);
    expect(sourceRequests()).toHaveLength(1);
    finishRequest();
    const shown = await screen.findByLabelText('Source of Frugal bidder Agent Markdown v2');
    expect(shown.textContent).toBe(source);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    await userEvent.click(toggle);
    expect(screen.queryByLabelText('Source of Frugal bidder Agent Markdown v2')).toBeNull();
    await userEvent.click(toggle);
    expect(sourceRequests()).toHaveLength(1);
  });

  it('keeps the displayed strategy source when another version fails and retries that version on reopen', async () => {
    const previous = { ...uploaded, id: 'earlier-version', version: 1 };
    let failPrevious!: (reason: Error) => void;
    const previousRequest = new Promise<Response>((_, reject) => {
      failPrevious = reject;
    });
    const loadPrevious = vi
      .fn()
      .mockReturnValueOnce(previousRequest)
      .mockImplementation(() => respond({ ...previous, source: '# Earlier strategy' }));
    mockFetch((url) =>
      url === '/api/lab/strategies/earlier-version/source'
        ? loadPrevious()
        : respond({ ...uploaded, source: '# Current strategy' }),
    );
    render(<StrategyLibrary assets={[previous, uploaded]} onUpload={vi.fn()} />);
    const earlier = screen.getByRole('button', { name: /View source.*v1/ });
    await userEvent.click(earlier);
    await userEvent.click(screen.getByRole('button', { name: /View source.*v2/ }));
    expect(await screen.findByText('# Current strategy')).toBeVisible();
    await act(async () => {
      failPrevious(new Error('Earlier version unavailable'));
    });
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByText('# Current strategy')).toBeVisible();
    await userEvent.click(earlier);
    expect(await screen.findByText('# Earlier strategy')).toBeVisible();
    expect(loadPrevious).toHaveBeenCalledTimes(2);
  });

  it('creates a common-value Japanese run with three private signals and a shared strategy', async () => {
    const create = vi.fn();
    render(<Setup onCreate={create} busy={false} catalog={catalog} />);
    await userEvent.selectOptions(screen.getByLabelText('Auction format'), 'japanese_auction');
    await userEvent.selectOptions(screen.getByLabelText('Value model'), 'common_value_average');
    await userEvent.selectOptions(screen.getByLabelText('Common-value strategy'), 'signal_fixed');
    expect(screen.getByRole('button', { name: /add bidder/i })).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: 'Create auction →' }));
    expect(create).toHaveBeenCalledWith(
      expect.objectContaining({
        mechanism: 'japanese_auction',
        value_model: 'common_value_average',
        reserve_price: 0,
        price_step: 1,
        max_price: 100,
        bidders: [15, 75, 80].map((signal) =>
          expect.objectContaining({ signal, strategy: 'signal_fixed' }),
        ),
      }),
    );
  });

  it('sends distinct XOR item IDs and private package values from the auction form', async () => {
    const create = vi.fn();
    render(<Setup onCreate={create} busy={false} catalog={catalog} />);
    await userEvent.selectOptions(screen.getByLabelText('Auction format'), 'xor_combinatorial');
    await userEvent.click(screen.getByRole('button', { name: 'Create auction →' }));
    expect(create).toHaveBeenCalledWith(
      expect.objectContaining({
        mechanism: 'xor_combinatorial',
        reserve_price: 0,
        items: [
          { id: 'item_1', name: 'Item A' },
          { id: 'item_2', name: 'Item B' },
        ],
        bidders: [
          expect.objectContaining({
            bundle_values: [{ item_ids: ['item_1', 'item_2'], amount: 100 }],
          }),
          expect.objectContaining({ bundle_values: [{ item_ids: ['item_1'], amount: 60 }] }),
          expect.objectContaining({ bundle_values: [{ item_ids: ['item_2'], amount: 60 }] }),
        ],
      }),
    );
  });

  it('shows all-pay losing payments and negative surplus to the administrator', async () => {
    const allPay: Run = {
      ...settled,
      mechanism: 'all_pay_sealed_bid',
      results: {
        winner_id: 'bidder_3',
        winning_bid: 960,
        revenue: 2480,
        outcomes: [
          {
            bidder_id: 'bidder_1',
            valuation: 1000,
            bid: 800,
            payment: 800,
            utility: -800,
            won: false,
          },
          {
            bidder_id: 'bidder_2',
            valuation: 900,
            bid: 720,
            payment: 720,
            utility: -720,
            won: false,
          },
          {
            bidder_id: 'bidder_3',
            valuation: 1200,
            bid: 960,
            payment: 960,
            utility: 240,
            won: true,
          },
        ],
      },
    };
    mockFetch(runRoutes(allPay));
    render(<App />);
    const card = await screen.findByRole('button', { name: /GPU time allocation/ });
    expect(card).toHaveTextContent('All-pay');
    await userEvent.click(card);
    expect(await screen.findByText('All-pay sealed-bid')).toBeInTheDocument();
    expect(screen.getByText('2,480')).toBeInTheDocument();
    const aster = screen.getByRole('row', { name: /Aster/ });
    expect(within(aster).getByText('-800')).toBeInTheDocument();
  });

  it('shows every submitted bid to the administrator before settlement', async () => {
    const collecting: Run = {
      ...created,
      status: 'collecting',
      responded: ['bidder_1', 'bidder_2'],
      bids: { bidder_1: 800, bidder_2: 720 },
      event_count: 4,
    };
    mockFetch(runRoutes(collecting));
    render(<App />);
    await userEvent.click(await screen.findByRole('button', { name: /GPU time allocation/ }));
    expect(await screen.findByText('800')).toBeInTheDocument();
    expect(screen.getByText('720')).toBeInTheDocument();
  });

  it('shows a recorded model explanation alongside its event', async () => {
    const route = runRoutes(settled);
    mockFetch((url) =>
      url.endsWith('/events')
        ? respond({
            events: [
              {
                ...events[2],
                type: 'bid_submitted',
                actor: 'bidder_1',
                payload: { amount: 800 },
                decision_note: { source: 'model', text: 'I chose 800 credits.' },
              },
            ],
          })
        : route(url),
    );
    render(<App />);
    await userEvent.click(await screen.findByRole('button', { name: /GPU time allocation/ }));
    expect(await screen.findByText('Model explanation')).toBeInTheDocument();
    expect(screen.getByText(/I chose 800 credits/)).toBeInTheDocument();
  });

  it('replays historical state without leaking the final allocation', async () => {
    mockFetch(runRoutes(settled));
    render(<App />);
    await userEvent.click(await screen.findByRole('button', { name: /GPU time allocation/ }));
    expect(await screen.findByText('WINNER')).toBeInTheDocument();
    fireEvent.change(screen.getByRole('slider'), { target: { value: '1' } });
    await waitFor(() => expect(screen.queryByText('WINNER')).not.toBeInTheDocument());
    expect(screen.getByText(/REPLAY SNAPSHOT/)).toBeInTheDocument();
    await screen.findAllByText('Waiting');
    await userEvent.click(screen.getByRole('button', { name: 'Return to final result' }));
    expect(await screen.findByText('WINNER')).toBeInTheDocument();
  });

  it('finds a numbered experiment and keeps its original item visible on replay', async () => {
    const numbered = { ...settled, experiment_name: 'experiment 2' };
    const other = { ...created, id: 'another-run', experiment_name: 'experiment 1' };
    mockFetch((url) =>
      url === '/api/runs' ? respond({ runs: [numbered, other] }) : runRoutes(numbered)(url),
    );
    render(<App />);
    const search = await screen.findByRole('searchbox', { name: 'Find an auction' });
    await userEvent.type(search, 'Experiment 2');
    expect(screen.queryByRole('button', { name: /experiment 1/ })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /experiment 2/ }));
    expect(await screen.findByRole('heading', { name: 'experiment 2' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'experiment 1' })).toBeInTheDocument();
    expect(screen.getByText('GPU time allocation')).toBeInTheDocument();
    fireEvent.change(screen.getByRole('slider'), { target: { value: '1' } });
    await screen.findAllByText('Waiting');
    expect(screen.getByRole('heading', { name: 'experiment 2' })).toBeInTheDocument();
  });

  it('shows a validation failure and lets the administrator correct the configuration', async () => {
    mockFetch((url, options) =>
      url === '/api/runs' && options?.method === 'POST'
        ? respond({ detail: 'Bidder names must be unique.' }, 422)
        : respond({ runs: [] }),
    );
    render(<App />);
    await userEvent.click(await screen.findByRole('button', { name: 'New experiment' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Create auction →' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Bidder names must be unique.');
    expect(screen.getByRole('button', { name: 'Create auction →' })).toBeEnabled();
  });

  it('clears a longer event history when switching to a newly created run', async () => {
    const fresh = { ...created, id: 'fresh-run', item_name: 'New experiment item' };
    mockFetch((url) => {
      if (url === '/api/runs') return respond({ runs: [settled, fresh] });
      if (url === '/api/runs/fresh-run/events') return respond({ events: [events[0]] });
      if (url === '/api/runs/fresh-run') return respond(fresh);
      return runRoutes(settled)(url);
    });
    render(<App />);
    await userEvent.click(await screen.findByRole('button', { name: /GPU time allocation/ }));
    await screen.findByText('7 events');
    await userEvent.click(screen.getByRole('button', { name: /New experiment item/ }));
    expect(await screen.findByText('1 event')).toBeInTheDocument();
    expect(screen.queryByText('Auction Settled')).not.toBeInTheDocument();
  });

  it('hides final results while an earlier replay snapshot is loading', async () => {
    let resolveReplay!: (response: Response) => void;
    mockFetch((url) =>
      url.endsWith('/replay?through=1')
        ? new Promise<Response>((resolve) => {
            resolveReplay = resolve;
          })
        : runRoutes(settled)(url),
    );
    render(<App />);
    await userEvent.click(await screen.findByRole('button', { name: /GPU time allocation/ }));
    await screen.findByText('WINNER');
    fireEvent.change(screen.getByRole('slider'), { target: { value: '1' } });
    expect(screen.getByRole('status')).toHaveTextContent('Loading state at event 1');
    expect(screen.queryByText('WINNER')).not.toBeInTheDocument();
    resolveReplay(new Response(JSON.stringify(created), { status: 200 }));
    await waitFor(() => expect(screen.queryByRole('status')).not.toBeInTheDocument());
    expect(screen.getAllByText('Waiting')).toHaveLength(3);
  });
});

describe('account sessions', () => {
  it('opens the Experiment Lab after a successful sign-in', async () => {
    mockFetch((url) => (url === '/api/auth/login' ? respond(admin) : respond({ runs: [] })), null);
    render(<App />);
    await userEvent.type(await screen.findByRole('textbox', { name: 'Username' }), 'researcher');
    await userEvent.type(screen.getByLabelText('Password'), 'administrator-password');
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByRole('button', { name: 'New experiment' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Experiment Lab' })).toBeInTheDocument();
  });

  it('clears cached auction data on logout and sends a CSRF-protected request', async () => {
    const fetchMock = mockFetch((url) =>
      url === '/api/auth/logout' ? respond({ ok: true }) : runRoutes(settled)(url),
    );
    render(<App />);
    await userEvent.click(await screen.findByRole('button', { name: /GPU time allocation/ }));
    await screen.findByText('WINNER');
    await userEvent.click(screen.getByRole('button', { name: 'Sign out' }));
    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.queryByText('GPU time allocation')).not.toBeInTheDocument();
    const call = fetchMock.mock.calls.find(([url]) => url === '/api/auth/logout');
    expect(call?.[1]?.headers).toMatchObject({ 'X-CSRF-Token': 'admin-csrf' });
  });

  it('clears the workspace after an authenticated request returns 401', async () => {
    mockFetch((url) =>
      url === '/api/runs'
        ? respond({ runs: [settled] })
        : respond({ detail: 'Session expired.' }, 401),
    );
    render(<App />);
    await userEvent.click(await screen.findByRole('button', { name: /GPU time allocation/ }));
    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('Your session has expired.');
    expect(screen.queryByText('GPU time allocation')).not.toBeInTheDocument();
  });
});
