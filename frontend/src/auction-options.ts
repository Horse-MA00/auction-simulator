import type { BidderStrategy, MechanismName } from './api';

interface MechanismInfo {
  label: string;
  short: string;
  heading: [string, string];
  kind: 'sealed' | 'english' | 'dutch' | 'japanese' | 'xor';
  settlement: string;
  strategies: BidderStrategy[];
}

export const strategyInfo: Record<BidderStrategy, { label: string; description: string }> = {
  fixed_80: {
    label: 'Fixed 80%',
    description: 'Bid 80% of the private valuation, rounded down. Abstain if unaffordable.',
  },
  truthful: {
    label: 'Bid valuation',
    description: 'Bid the lower of the private valuation and budget.',
  },
  equilibrium: {
    label: 'Equilibrium benchmark',
    description: 'Use the uniform private-value benchmark. Whole-credit bids are rounded.',
  },
  robust: {
    label: 'Robust best response',
    description: 'Choose a bid that limits utility loss across the configured opponent models.',
  },
  value_threshold: {
    label: 'Value threshold',
    description: 'Participate up to the lower of the private valuation and budget.',
  },
  bundle_80: {
    label: 'Fixed 80% per package',
    description: 'Bid 80% of each package value, rounded down, when its price is affordable.',
  },
  bundle_truthful: {
    label: 'Bid package values',
    description: 'Use the private package values as target bids, subject to budget.',
  },
  signal_update: {
    label: 'Update from public exits',
    description:
      'Use the private signal and adjust the exit threshold after the first public exit.',
  },
  signal_fixed: {
    label: 'Fixed signal threshold',
    description: 'Set the exit threshold from the private signal at the start of the run.',
  },
};

export const mechanismInfo: Record<MechanismName, MechanismInfo> = {
  first_price_sealed_bid: {
    label: 'First-price sealed-bid',
    short: 'First-price',
    heading: ['First-price', 'sealed-bid'],
    kind: 'sealed',
    settlement:
      'The highest bid at or above the reserve wins and pays its own bid. Everyone else pays nothing. Ties follow the bidder order.',
    strategies: ['fixed_80', 'truthful', 'equilibrium', 'robust'],
  },
  second_price_sealed_bid: {
    label: 'Second-price sealed-bid',
    short: 'Second-price',
    heading: ['Second-price', 'sealed-bid'],
    kind: 'sealed',
    settlement:
      'The highest bid at or above the reserve wins and pays the higher of the reserve and the next-highest bid. Everyone else pays nothing. Ties follow the bidder order.',
    strategies: ['fixed_80', 'truthful', 'equilibrium'],
  },
  all_pay_sealed_bid: {
    label: 'All-pay sealed-bid',
    short: 'All-pay',
    heading: ['All-pay', 'sealed-bid'],
    kind: 'sealed',
    settlement:
      'The highest bid at or above the reserve wins. Every bidder pays its own bid, including losing bids and bids when there is no sale. Abstaining bidders pay nothing. Ties follow the bidder order.',
    strategies: ['fixed_80', 'equilibrium', 'truthful'],
  },
  english_auction: {
    label: 'English auction',
    short: 'English',
    heading: ['English', 'open outcry'],
    kind: 'english',
    settlement:
      'Bidders raise the price publicly. If all challengers pass, the current leader wins and pays its last bid. The auction ends without a sale if nobody bids.',
    strategies: ['value_threshold'],
  },
  dutch_auction: {
    label: 'Dutch auction',
    short: 'Dutch',
    heading: ['Dutch', 'descending clock'],
    kind: 'dutch',
    settlement:
      'The clock drops until someone accepts. Bidders act at the same price before the result is decided. Simultaneous acceptances follow bidder order. If nobody accepts at the reserve, there is no sale.',
    strategies: ['value_threshold', 'equilibrium'],
  },
  japanese_auction: {
    label: 'Japanese auction',
    short: 'Japanese',
    heading: ['Japanese', 'ascending clock'],
    kind: 'japanese',
    settlement:
      'The clock rises while bidders remain. An exit is final. The last active bidder wins. If everyone exits on the same step, the previous price and bidder order resolve the tie. An all-exit opening step has no sale.',
    strategies: ['value_threshold'],
  },
  xor_combinatorial: {
    label: 'XOR combinatorial auction',
    short: 'XOR packages',
    heading: ['XOR', 'combinatorial'],
    kind: 'xor',
    settlement:
      'The engine chooses the combination of disjoint packages with the greatest total bid. Each bidder can win at most one package and pays their bid on that package.',
    strategies: ['bundle_80', 'bundle_truthful'],
  },
};

export function isOpenAuction(mechanism: MechanismName) {
  const { kind } = mechanismInfo[mechanism];
  return kind !== 'sealed' && kind !== 'xor';
}
