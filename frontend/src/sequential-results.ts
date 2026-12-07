export const policyNames = {
  fixed_80: 'Fixed 80%',
  pacing: 'Budget pacing',
  dp: 'Dynamic programming',
  deepseek: 'DeepSeek',
};
export type Policy = keyof typeof policyNames;
export const policies = Object.keys(policyNames) as Policy[];
export const chances = [80, 70, 60, 50, 40] as const;
export type Chance = (typeof chances)[number];
export const defaultChances: Chance[] = [80, 40];

interface Observation {
  round: number;
  valuation: number;
  bid: number | null;
  highest_rival_bid: number;
  won: boolean;
  payment: number;
  utility: number;
  balance_after: number;
  inherited: boolean;
}

export interface Campaign {
  id: string;
  policy: Policy;
  chance: Chance;
  seed: number;
  checkpoint: boolean;
  round: number;
  balance: number;
  total_utility: number;
  history: Observation[];
  model?: string | null;
}

export interface Arm {
  policy: Policy;
  chance: Chance;
  request_id: string;
  id?: string;
}

export interface Plan {
  groupId?: string;
  seed: number;
  checkpoint: boolean;
  chances: Chance[];
  arms: Arm[];
}

export function planComparison(
  seed: number,
  checkpoint: boolean,
  model: boolean,
  selected: Chance[] = defaultChances,
): Plan {
  const arms = policies
    .filter((policy) => model || policy !== 'deepseek')
    .flatMap((policy) =>
      selected.map((chance) => ({ policy, chance, request_id: crypto.randomUUID() })),
    );
  return { seed, checkpoint, chances: selected, arms };
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

function validArm(value: unknown): boolean {
  return (
    record(value) &&
    policies.includes(value.policy as Policy) &&
    chances.includes(value.chance as Chance)
  );
}

function paired(arms: { policy: Policy; chance: Chance }[], selected: unknown): boolean {
  if (
    !Array.isArray(selected) ||
    !selected.length ||
    !selected.every((chance) => chances.includes(chance)) ||
    new Set(selected).size !== selected.length
  )
    return false;
  const model = arms.some((arm) => arm.policy === 'deepseek');
  const expected = policies.filter((policy) => model || policy !== 'deepseek');
  return (
    arms.length === expected.length * selected.length &&
    expected.every((policy) =>
      selected.every((chance) =>
        arms.some((arm) => arm.policy === policy && arm.chance === chance),
      ),
    )
  );
}

export function readPlan(key: string): Plan | null {
  try {
    const value = JSON.parse(sessionStorage.getItem(key) ?? 'null');
    if (
      record(value) &&
      (value.groupId === undefined || typeof value.groupId === 'string') &&
      Number.isSafeInteger(value.seed) &&
      typeof value.checkpoint === 'boolean' &&
      Array.isArray(value.arms) &&
      value.arms.every(
        (arm) =>
          record(arm) &&
          typeof arm.request_id === 'string' &&
          (arm.id === undefined || typeof arm.id === 'string') &&
          validArm(arm),
      ) &&
      paired(value.arms, value.chances === undefined ? defaultChances : value.chances)
    )
      return { ...value, chances: value.chances ?? defaultChances } as unknown as Plan;
  } catch {
    /* The tab can still run comparisons if storage is unavailable. */
  }
  return null;
}

const format = 'auction-lab-sequential-v1';

export function importComparison(json: string): Campaign[] {
  const data = JSON.parse(json);
  const runs = record(data) && data.format === format && Array.isArray(data.runs) ? data.runs : [];
  const valid = (run: unknown): run is Campaign =>
    record(run) &&
    typeof run.id === 'string' &&
    run.id.length > 0 &&
    validArm(run) &&
    typeof run.checkpoint === 'boolean' &&
    Number.isSafeInteger(run.seed) &&
    (run.model == null || typeof run.model === 'string') &&
    run.round === 11 &&
    Number.isFinite(run.balance) &&
    Number.isFinite(run.total_utility) &&
    Array.isArray(run.history) &&
    run.history.length === 10 &&
    run.history.every(
      (row, index) =>
        record(row) &&
        row.round === index + 1 &&
        (row.bid === null || Number.isSafeInteger(row.bid)) &&
        typeof row.inherited === 'boolean' &&
        typeof row.won === 'boolean' &&
        ['payment', 'utility', 'valuation', 'balance_after', 'highest_rival_bid'].every((key) =>
          Number.isSafeInteger(row[key]),
        ),
    );
  if (
    !runs.every(valid) ||
    !paired(runs, data?.chances === undefined ? defaultChances : data.chances) ||
    new Set(runs.map((run) => run.id)).size !== runs.length ||
    !runs.every((run) => run.seed === runs[0].seed && run.checkpoint === runs[0].checkpoint)
  )
    throw new Error('Choose a completed comparison exported by Experiment Lab.');
  return runs;
}

export function downloadComparison(runs: Campaign[]) {
  const selected = chances.filter((chance) => runs.some((run) => run.chance === chance));
  const file = new Blob([JSON.stringify({ format, chances: selected, runs }, null, 2)], {
    type: 'application/json',
  });
  const url = URL.createObjectURL(file);
  const link = document.createElement('a');
  link.href = url;
  link.download =
    'sequential-' + (runs[0].checkpoint ? 'checkpoint' : 'full') + '-' + runs[0].seed + '.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
