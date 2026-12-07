import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import App from './App';
import PublishedExperiments from './PublishedExperiments';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const catalog = {
  datasets: [
    {
      id: 'unified-4096',
      title: 'Model study',
      description: 'Four models at 4,096 tokens.',
      files: [
        { id: 'checkpoint-decisions', title: 'Checkpoint decisions', rows: 26 },
        { id: 'coverage', title: 'Study coverage', rows: 1 },
      ],
    },
    {
      id: 'sealed-bid-controls',
      title: 'Sealed-bid controls',
      description: 'Matched valuations.',
      files: [{ id: 'summary', title: 'Control summary', rows: 1 }],
    },
  ],
};

it('opens released results from the lab, pages them and switches between tables and studies', async () => {
  vi.stubGlobal('fetch', async (path: string) => {
    if (path === '/api/auth/me')
      return Response.json({
        user: { id: 'local', username: 'admin', role: 'admin' },
        csrf_token: 'test',
      });
    if (path === '/api/runs') return Response.json({ runs: [] });
    if (path === '/api/lab/published') return Response.json(catalog);
    if (path === '/api/lab/published/unified-4096/checkpoint-decisions?offset=0&limit=25') {
      return Response.json({
        columns: ['case', 'utility'],
        rows: Array.from({ length: 25 }, (_, i) => [String(i + 1), i === 0 ? '' : '0']),
        total: 26,
      });
    }
    if (path === '/api/lab/published/unified-4096/checkpoint-decisions?offset=25&limit=25') {
      return Response.json({ columns: ['case', 'utility'], rows: [['26', '8']], total: 26 });
    }
    if (path === '/api/lab/published/unified-4096/coverage?offset=0&limit=25') {
      return Response.json({ columns: ['model', 'valid'], rows: [['model-a', '0']], total: 1 });
    }
    if (path === '/api/lab/published/sealed-bid-controls/summary?offset=0&limit=25') {
      return Response.json({
        columns: ['arm', 'runs', 'utility_gain_vs_fixed_80'],
        rows: [['all_equilibrium', '1002', '']],
        total: 1,
      });
    }
    throw new Error(`Unexpected fetch: ${path}`);
  });
  const user = userEvent.setup();
  render(<App />);
  await user.click(await screen.findByRole('button', { name: 'Published experiments' }));
  const table = await screen.findByRole('table', { name: 'Checkpoint decisions' });
  expect(within(table).getByRole('columnheader', { name: 'Utility' })).toBeInTheDocument();
  expect(within(table).getByText('Unavailable')).toBeInTheDocument();
  expect(within(table).getAllByRole('cell', { name: '0' })).toHaveLength(24);
  await user.click(screen.getByRole('button', { name: 'Next' }));
  expect(await screen.findByRole('cell', { name: '26' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
  await user.selectOptions(screen.getByLabelText('Results table'), 'coverage');
  expect(await screen.findByRole('cell', { name: 'model-a' })).toBeInTheDocument();
  await user.selectOptions(screen.getByLabelText('Study'), 'sealed-bid-controls');
  expect(await screen.findByRole('cell', { name: '1002' })).toBeInTheDocument();
  expect(screen.getByRole('cell', { name: 'Not applicable' })).toBeInTheDocument();
  expect(screen.getByRole('link', { name: 'Download CSV' })).toHaveAttribute(
    'href',
    '/api/lab/published/sealed-bid-controls/summary/download',
  );
});

it('allows retrying a results page without leaving the selected table', async () => {
  let failed = false;
  vi.stubGlobal('fetch', async (path: string) => {
    if (path === '/api/lab/published') return Response.json(catalog);
    if (!failed) {
      failed = true;
      return Response.json({ detail: 'Cannot load this table' }, { status: 503 });
    }
    return Response.json({ columns: ['case'], rows: [['recovered']], total: 1 });
  });
  render(<PublishedExperiments />);
  expect(await screen.findByRole('alert')).toHaveTextContent('Cannot load this table');
  await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
  expect(await screen.findByRole('cell', { name: 'recovered' })).toBeInTheDocument();
});
