import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import AuthScreen from './AuthScreen';
import type { Session } from './api';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it('signs in through the selected auctioneer entrance without offering public registration', async () => {
  const session: Session = {
    user: { id: 'host-1', username: 'host', role: 'auctioneer' },
    csrf_token: 'host-csrf',
  };
  const fetchMock = vi.fn((_url: string, _options?: RequestInit) =>
    Promise.resolve(Response.json(session)),
  );
  const onAuthenticated = vi.fn();
  vi.stubGlobal('fetch', fetchMock);
  render(<AuthScreen onAuthenticated={onAuthenticated} notice="" portal="auctioneer" />);

  const auctioneer = screen.getByRole('link', { name: /^Auctioneer/ });
  expect(auctioneer).toHaveAttribute('href', '/auctioneer');
  expect(auctioneer).toHaveAttribute('aria-current', 'page');
  expect(screen.getByRole('link', { name: /^Bidder/ })).toHaveAttribute('href', '/bidder');
  expect(screen.getByRole('link', { name: /^Admin experiments/ })).toHaveAttribute(
    'href',
    '/admin',
  );
  expect(screen.queryByRole('button', { name: 'Create an account' })).toBeNull();

  await userEvent.type(screen.getByLabelText('Username'), 'host');
  await userEvent.type(screen.getByLabelText('Password'), 'example-password');
  await userEvent.click(screen.getByRole('button', { name: 'Sign in' }));

  await waitFor(() => expect(onAuthenticated).toHaveBeenCalledWith(session));
  const [path, options] = fetchMock.mock.calls[0];
  expect(path).toBe('/api/auth/login');
  expect(JSON.parse(options?.body as string)).toEqual({
    username: 'host',
    password: 'example-password',
    portal: 'auctioneer',
  });
});
