export interface Bidder {
  id: string;
  name: string;
  valuation: number;
  budget: number;
  strategy?: BidderStrategy;
  agent_id?: string;
  bundle_values?: BundleValue[];
  signal?: number;
}
export interface Item {
  id: string;
  name: string;
}
export interface BundleValue {
  item_ids: string[];
  amount: number;
}
export type BidderStrategy =
  | 'fixed_80'
  | 'truthful'
  | 'equilibrium'
  | 'robust'
  | 'value_threshold'
  | 'bundle_80'
  | 'bundle_truthful'
  | 'signal_update'
  | 'signal_fixed';
export interface LabStrategy {
  id: string;
  name: string;
  kind: 'python' | 'markdown';
  version: number;
  sha256: string;
  created_at: string;
}
export interface LabStrategySource extends LabStrategy {
  source: string;
}
export type StrategyCatalog = Partial<Record<MechanismName, BidderStrategy[]>>;
export type LlmProvider = 'openai' | 'openrouter';
export type DefaultModels = Record<LlmProvider, string>;
export const providerNames: Record<LlmProvider, string> = {
  openai: 'OpenAI',
  openrouter: 'OpenRouter',
};
export const fallbackModels: DefaultModels = { openai: '', openrouter: 'openai/gpt-4o-mini' };
export interface User {
  id: string;
  username: string;
  role: 'admin';
}
export interface Session {
  user: User;
  csrf_token: string;
}
export type BidderView = Omit<
  Bidder,
  'valuation' | 'budget' | 'strategy' | 'bundle_values' | 'signal'
> & {
  agent_kind?: LabStrategy['kind'] | null;
  agent_name?: string | null;
  agent_version?: number | null;
  valuation: number | null;
  budget: number | null;
  strategy?: BidderStrategy | null;
  bundle_values?: BundleValue[] | null;
  signal?: number | null;
};
export type MechanismName =
  | 'first_price_sealed_bid'
  | 'second_price_sealed_bid'
  | 'all_pay_sealed_bid'
  | 'english_auction'
  | 'dutch_auction'
  | 'japanese_auction'
  | 'xor_combinatorial';
export interface RunConfig {
  item_name: string;
  reserve_price: number;
  mechanism: MechanismName;
  bidders: Bidder[];
  value_max?: number | null;
  start_price?: number | null;
  price_step?: number | null;
  max_price?: number | null;
  items?: Item[] | null;
  value_model?: 'private' | 'common_value_average';
  llm_provider?: LlmProvider | null;
  llm_model?: string | null;
  max_llm_calls?: number | null;
}
export type RunStatus = 'created' | 'collecting' | 'closed' | 'settled';
export interface Outcome {
  bidder_id: string;
  valuation: number;
  bid: number | null;
  payment: number;
  utility: number;
  won: boolean;
  allocated_items?: string[] | null;
}
export interface Allocation {
  bidder_id: string;
  item_ids: string[];
}
export interface Run extends Omit<RunConfig, 'bidders'> {
  bidders: BidderView[];
  id: string;
  experiment_name?: string;
  status: RunStatus;
  round: number;
  next_actor?: string | null;
  created_at: string;
  updated_at: string;
  responded: string[];
  bids: Record<string, number> | null;
  package_bids?: Record<string, BundleValue[]> | null;
  current_price?: number | null;
  active_bidders?: string[] | null;
  leader_id?: string | null;
  results: null | {
    winner_id: string | null;
    winning_bid: number | null;
    revenue: number | null;
    outcomes: Outcome[];
    allocations?: Allocation[] | null;
  };
  event_count: number;
}

export type RunSummary = Pick<
  Run,
  'id' | 'experiment_name' | 'item_name' | 'mechanism' | 'status' | 'created_at'
>;

export function runName(run: Pick<Run, 'experiment_name' | 'item_name'>) {
  return run.experiment_name ?? run.item_name;
}
export interface AuctionEvent {
  decision_note?: { source: 'model' | 'python' | 'rule'; text: string } | null;
  seq: number;
  type: string;
  actor: string;
  round: number;
  visibility: 'public' | 'private';
  payload: Record<string, unknown>;
  created_at: string;
}

let csrfToken = '';
export const setCsrfToken = (token: string) => {
  csrfToken = token;
};
export const SESSION_EXPIRED = 'auction:session-expired';
export class ApiError extends Error {
  constructor(
    message: string,
    public readonly status: number,
  ) {
    super(message);
  }
}

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const method = options?.method?.toUpperCase() ?? 'GET';
  const response = await fetch(`/api${path}`, {
    credentials: 'same-origin',
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...(!['GET', 'HEAD', 'OPTIONS'].includes(method) && csrfToken
        ? { 'X-CSRF-Token': csrfToken }
        : {}),
      ...options?.headers,
    },
  });
  if (!response.ok) {
    if (response.status === 401 && !path.startsWith('/auth/'))
      window.dispatchEvent(new Event(SESSION_EXPIRED));
    const body = await response.json().catch(() => null);
    const detail = body?.detail;
    const message =
      typeof detail === 'string'
        ? detail
        : Array.isArray(detail)
          ? detail.map((x: { msg: string }) => x.msg).join('; ')
          : `Request failed (${response.status}).`;
    throw new ApiError(message, response.status);
  }
  return response.json() as Promise<T>;
}

export const credits = (value: number | null) =>
  value === null ? '—' : new Intl.NumberFormat('en-US').format(value);
export const humanize = (value: string) =>
  value.replaceAll('_', ' ').replace(/\b\w/g, (c) => c.toUpperCase());
