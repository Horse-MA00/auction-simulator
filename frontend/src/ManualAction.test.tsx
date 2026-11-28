import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Setup } from './AuctionSetup';
import { ManualAction } from './ManualAction';
import type { Run, User } from './api';

const bidderUser: User = { id: 'alice-id', username: 'alice', role: 'user' };
const collecting: Run = {
  id: 'hosted-run',
  kind: 'hosted',
  item_name: 'GPU time allocation',
  reserve_price: 40,
  mechanism: 'first_price_sealed_bid',
  status: 'collecting',
  round: 1,
  next_actor: 'alice-slot',
  created_at: '2026-11-29T09:00:00Z',
  updated_at: '2026-11-29T09:00:00Z',
  bidders: [
    { id: 'alice-slot', name: 'Alice', valuation: 80, budget: 100, owner_user_id: bidderUser.id },
    { id: 'bravo-slot', name: 'Bravo', valuation: null, budget: null },
  ],
  responded: [],
  bids: {},
  results: null,
  event_count: 2,
};

afterEach(cleanup);

describe('hosted auction form', () => {
  it('resolves one distinct username per bidder slot and submits only manual configuration', async () => {
    const create = vi.fn();
    const user = userEvent.setup();
    render(<Setup onCreate={create} busy={false} users={[]} hosted />);
    await user.selectOptions(
      screen.getByRole('combobox', { name: 'Auction format' }),
      'japanese_auction',
    );
    expect(screen.queryByLabelText('Value model')).not.toBeInTheDocument();
    expect(screen.queryByRole('combobox', { name: 'Bidder 1 strategy' })).not.toBeInTheDocument();
    await user.type(screen.getByRole('textbox', { name: 'Bidder 1 username' }), 'Alice');
    const second = screen.getByRole('textbox', { name: 'Bidder 2 username' });
    await user.type(second, 'alice');
    const submit = screen.getByRole('button', { name: 'Create auction →' });
    await user.click(submit);
    expect(screen.getByRole('alert')).toHaveFocus();
    expect(create).not.toHaveBeenCalled();

    await user.clear(second);
    await user.type(second, 'bravo-user');
    await user.click(submit);
    expect(create).toHaveBeenCalledOnce();
    const [config, usernames] = create.mock.calls[0];
    expect(config.mechanism).toBe('japanese_auction');
    expect(config.bidders).toHaveLength(2);
    expect(config.bidders[0]).not.toHaveProperty('strategy');
    expect(config.bidders[0]).not.toHaveProperty('owner_user_id');
    expect(usernames).toEqual({ bidder_1: 'alice', bidder_2: 'bravo-user' });
  });
});

describe('manual bidder controls', () => {
  it('shows actions only for the assigned bidder on the current hosted turn', () => {
    const onSubmit = vi.fn();
    const { rerender } = render(
      <ManualAction
        run={{ ...collecting, kind: 'experiment' }}
        user={bidderUser}
        busy={false}
        onSubmit={onSubmit}
      />,
    );
    expect(screen.queryByRole('button', { name: 'Place bid' })).not.toBeInTheDocument();
    rerender(
      <ManualAction
        run={{ ...collecting, next_actor: 'bravo-slot' }}
        user={bidderUser}
        busy={false}
        onSubmit={onSubmit}
      />,
    );
    expect(screen.getByRole('status')).toHaveTextContent('Waiting for your turn.');
    expect(screen.queryByRole('button', { name: 'Place bid' })).not.toBeInTheDocument();
  });

  it('reuses the message ID when retrying the same bid and uses a new ID when the bid changes', async () => {
    const onSubmit = vi.fn();
    const user = userEvent.setup();
    render(<ManualAction run={collecting} user={bidderUser} busy={false} onSubmit={onSubmit} />);
    const amount = screen.getByRole('spinbutton', { name: 'Bid amount' });
    const bid = screen.getByRole('button', { name: 'Place bid' });
    await user.click(bid);
    expect(onSubmit).not.toHaveBeenCalled();
    await user.type(amount, '65');
    await user.click(bid);
    await user.click(bid);
    expect(onSubmit).toHaveBeenNthCalledWith(1, {
      bidder_id: 'alice-slot',
      round: 1,
      action_id: expect.any(String),
      type: 'bid',
      payload: { amount: 65 },
    });
    expect(onSubmit.mock.calls[1][0]).toEqual(onSubmit.mock.calls[0][0]);
    await user.clear(amount);
    await user.type(amount, '66');
    await user.click(bid);
    expect(onSubmit.mock.calls[2][0].action_id).not.toBe(onSubmit.mock.calls[0][0].action_id);
  });

  it('uses the next legal English price and can pass when no raise fits the budget', async () => {
    const english: Run = {
      ...collecting,
      mechanism: 'english_auction',
      round: 2,
      current_price: 95,
      price_step: 5,
      leader_id: 'bravo-slot',
      max_price: 200,
    };
    const onSubmit = vi.fn();
    const user = userEvent.setup();
    const { rerender } = render(
      <ManualAction run={english} user={bidderUser} busy={false} onSubmit={onSubmit} />,
    );
    expect(screen.getByRole('spinbutton', { name: 'Raise to' })).toHaveValue(100);
    await user.click(screen.getByRole('button', { name: 'Submit raise' }));
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({ round: 2, payload: { amount: 100 } }),
    );
    rerender(
      <ManualAction
        run={{ ...english, current_price: 100 }}
        user={bidderUser}
        busy={false}
        onSubmit={onSubmit}
      />,
    );
    expect(screen.queryByRole('button', { name: 'Submit raise' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Pass' }));
    expect(onSubmit).toHaveBeenLastCalledWith(
      expect.objectContaining({ type: 'pass', payload: {} }),
    );
  });

  it.each([
    ['dutch_auction', 'Accept price', 'accept', 'Wait', 'wait'],
    ['japanese_auction', 'Stay in', 'stay', 'Drop out', 'drop_out'],
  ] as const)(
    'sends the decision available at each %s clock tick',
    async (mechanism, positive, positiveType, negative, negativeType) => {
      const onSubmit = vi.fn();
      const user = userEvent.setup();
      const run: Run = { ...collecting, mechanism, current_price: 90, round: 2 };
      const { rerender } = render(
        <ManualAction run={run} user={bidderUser} busy={false} onSubmit={onSubmit} />,
      );
      await user.click(screen.getByRole('button', { name: positive }));
      expect(onSubmit).toHaveBeenLastCalledWith(
        expect.objectContaining({ type: positiveType, round: 2, payload: {} }),
      );

      rerender(
        <ManualAction
          run={{ ...run, current_price: 110, round: 3 }}
          user={bidderUser}
          busy={false}
          onSubmit={onSubmit}
        />,
      );
      expect(screen.getByRole('button', { name: positive })).toBeDisabled();
      await user.click(screen.getByRole('button', { name: negative }));
      expect(onSubmit).toHaveBeenLastCalledWith(
        expect.objectContaining({ type: negativeType, round: 3, payload: {} }),
      );
    },
  );

  it('submits only selected own XOR bundles and requires one selection or an abstention', async () => {
    const xor: Run = {
      ...collecting,
      mechanism: 'xor_combinatorial',
      items: [
        { id: 'a', name: 'Alpha' },
        { id: 'b', name: 'Beta' },
      ],
      bidders: [
        { ...collecting.bidders[0], bundle_values: [{ item_ids: ['a'], amount: 75 }] },
        { ...collecting.bidders[1], bundle_values: [{ item_ids: ['b'], amount: 60 }] },
      ],
    };
    const onSubmit = vi.fn();
    const user = userEvent.setup();
    render(<ManualAction run={xor} user={bidderUser} busy={false} onSubmit={onSubmit} />);
    const submit = screen.getByRole('button', { name: 'Submit package bids' });
    await user.click(submit);
    expect(screen.getByRole('alert')).toHaveFocus();
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.queryByRole('checkbox', { name: /Beta/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole('checkbox', { name: /Alpha/ }));
    await user.type(screen.getByRole('spinbutton', { name: 'Bid for Alpha' }), '55');
    await user.click(submit);
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({
        type: 'package_bids',
        payload: { bids: [{ item_ids: ['a'], amount: 55 }] },
      }),
    );
  });
});
