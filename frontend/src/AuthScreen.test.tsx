import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import AuthScreen from './AuthScreen';
import type { Session } from './api';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it('signs into the Experiment Lab with the existing account credentials', async () => {
  const session: Session = {
    user: { id: 'account-1', username: 'researcher', role: 'admin' },
    csrf_token: 'csrf',
  };
  const fetchMock = vi.fn((_url: string, _options?: RequestInit) =>
    Promise.resolve(Response.json(session)),
  );
  const onAuthenticated = vi.fn();
  vi.stubGlobal('fetch', fetchMock);
  render(<AuthScreen onAuthenticated={onAuthenticated} notice="" />);

  expect(screen.getByRole('heading', { name: 'Experiment Lab' })).toBeInTheDocument();
  expect(screen.getByLabelText('Password')).toHaveAttribute('autocomplete', 'current-password');
  expect(screen.queryByRole('navigation')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Create an account' })).not.toBeInTheDocument();

  await userEvent.type(screen.getByLabelText('Username'), 'researcher');
  await userEvent.type(screen.getByLabelText('Password'), 'example-password');
  await userEvent.click(screen.getByRole('button', { name: 'Sign in' }));

  await waitFor(() => expect(onAuthenticated).toHaveBeenCalledWith(session));
  const [path, options] = fetchMock.mock.calls[0];
  expect(path).toBe('/api/auth/login');
  expect(JSON.parse(options?.body as string)).toEqual({
    username: 'researcher',
    password: 'example-password',
  });
});
