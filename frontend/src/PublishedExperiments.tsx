import { useEffect, useState } from 'react';
import { credits, humanize, request } from './api';
import './published-experiments.css';

interface PublishedFile {
  id: string;
  title: string;
  rows: number;
}

interface Study {
  id: string;
  title: string;
  description: string;
  files: PublishedFile[];
}

interface ResultPage {
  columns: string[];
  rows: string[][];
  total: number;
}

const pageSize = 25;

function usePublishedData<T>(path: string) {
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{ path: string; data?: T; error?: string }>();
  useEffect(() => {
    const controller = new AbortController();
    request<T>(path, { signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted) setResult({ path, data });
      })
      .catch((cause) => {
        if (!controller.signal.aborted)
          setResult({ path, error: cause instanceof Error ? cause.message : 'Request failed.' });
      });
    return () => controller.abort();
  }, [path, attempt]);
  return {
    ...(result?.path === path ? result : undefined),
    retry() {
      setResult(undefined);
      setAttempt((previous) => previous + 1);
    },
  };
}

function LoadError({ message, retry }: { message: string; retry: () => void }) {
  return (
    <div className="published-error">
      <p role="alert" className="error-banner">
        {message}
      </p>
      <button className="button secondary" onClick={retry}>
        Try again
      </button>
    </div>
  );
}

export default function PublishedExperiments() {
  const catalog = usePublishedData<{ datasets: Study[] }>('/lab/published');
  const [studyId, setStudyId] = useState('');
  if (catalog.error) return <LoadError message={catalog.error} retry={catalog.retry} />;
  if (!catalog.data) return <p role="status">Loading published experiments…</p>;
  if (!catalog.data.datasets.length) return <p>No experiments have been published.</p>;

  const studies = catalog.data.datasets;
  const study = studies.find((entry) => entry.id === studyId) ?? studies[0];
  return (
    <section className="published-results" aria-label="Published research datasets">
      <p className="published-intro">
        Browse the research data published with the simulator or download a complete table as CSV.
      </p>
      <div className="panel published-panel">
        <label className="published-field">
          Study
          <select value={study.id} onChange={(event) => setStudyId(event.target.value)}>
            {studies.map((entry) => (
              <option key={entry.id} value={entry.id}>
                {entry.title}
              </option>
            ))}
          </select>
        </label>
        <p className="published-description">{study.description}</p>
        <StudyTables key={study.id} study={study} />
      </div>
    </section>
  );
}

function StudyTables({ study }: { study: Study }) {
  const [fileId, setFileId] = useState(study.files[0]?.id);
  const file = study.files.find((entry) => entry.id === fileId);
  if (!file) return <p>This study has no published tables.</p>;
  const path = `/lab/published/${encodeURIComponent(study.id)}/${encodeURIComponent(file.id)}`;
  return (
    <>
      <div className="published-toolbar">
        <label className="published-field">
          Results table
          <select value={file.id} onChange={(event) => setFileId(event.target.value)}>
            {study.files.map((entry) => (
              <option key={entry.id} value={entry.id}>
                {entry.title}
              </option>
            ))}
          </select>
        </label>
        <a className="button secondary" href={`/api${path}/download`} download>
          Download CSV
        </a>
      </div>
      <DataPreview key={file.id} path={path} file={file} />
    </>
  );
}

// Blank CSV cells can describe deliberate actions or inapplicable comparisons.
function emptyCell(fileId: string, column: string, columns: string[], row: string[]) {
  if (fileId === 'outcomes' && column.endsWith('_bid')) return 'Abstained';
  if (column === 'round9_bid' && row[columns.indexOf('round9_status')] === 'valid')
    return 'Abstained';
  if (column === 'post_hoc_summary' && row[columns.indexOf('prompt')] === 'v1')
    return 'Not requested';
  if (fileId === 'summary' && row[columns.indexOf('arm')] === 'all_equilibrium')
    return 'Not applicable';
  return 'Unavailable';
}

function DataPreview({ path, file }: { path: string; file: PublishedFile }) {
  const [offset, setOffset] = useState(0);
  const query = usePublishedData<ResultPage>(`${path}?offset=${offset}&limit=${pageSize}`);
  const page = query.data;
  const total = page?.total ?? file.rows;
  const end = Math.min(total, offset + pageSize);
  return (
    <>
      <div className="published-pagination">
        <p aria-live="polite">
          {total ? `Rows ${credits(offset + 1)}–${credits(end)} of ${credits(total)}` : '0 rows'}
        </p>
        {total > pageSize && (
          <div className="button-group">
            <button
              className="button quiet"
              disabled={offset === 0}
              onClick={() => setOffset(offset - pageSize)}
            >
              Previous
            </button>
            <button
              className="button quiet"
              disabled={end >= total}
              onClick={() => setOffset(offset + pageSize)}
            >
              Next
            </button>
          </div>
        )}
      </div>
      {query.error ? (
        <LoadError message={query.error} retry={query.retry} />
      ) : !page ? (
        <p role="status">Loading results…</p>
      ) : page.rows.length ? (
        <div
          tabIndex={0}
          role="region"
          aria-label={`${file.title} data`}
          className="published-table-scroll"
        >
          <table aria-label={file.title}>
            <thead>
              <tr>
                {page.columns.map((column) => (
                  <th scope="col" key={column}>
                    {humanize(column)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {page.rows.map((row, index) => (
                <tr key={offset + index}>
                  {row.map((value, col) => (
                    <td key={page.columns[col]}>
                      {value === '' ? (
                        <span className="published-empty">
                          {emptyCell(file.id, page.columns[col], page.columns, row)}
                        </span>
                      ) : (
                        value
                      )}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p>No rows in this table.</p>
      )}
    </>
  );
}
