import { useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { request } from './api';
import type { LabStrategy, LabStrategySource } from './api';
import './strategy-library.css';

const examplePython = `class Strategy:
    def act(self, observation):
        amount = min(observation["valuation"], observation["budget"])
        return {"type": "bid", "payload": {"amount": amount}}
`;
const exampleMarkdown = `# Private-value bidder

You are bidding for one item in a sealed-bid auction.
Use the payment rule, your own valuation and your budget when choosing your bid.
`;
const samples = [
  { file: 'valuation_bidder.py', source: examplePython },
  { file: 'private_value_agent.md', source: exampleMarkdown },
];

export function StrategyLibrary({
  assets,
  onUpload,
}: {
  assets: LabStrategy[];
  onUpload: (asset: LabStrategy) => void;
}) {
  const [name, setName] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const errorRef = useRef<HTMLParagraphElement>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const [sources, setSources] = useState<Record<string, string>>({});
  const [sourceError, setSourceError] = useState('');

  async function toggleSource(asset: LabStrategy) {
    setSourceError('');
    if (openId === asset.id) {
      setOpenId(null);
      return;
    }
    setOpenId(asset.id);
    if (asset.id in sources) return;
    try {
      const stored = await request<LabStrategySource>(
        `/lab/strategies/${encodeURIComponent(asset.id)}/source`,
      );
      setSources((previous) => ({ ...previous, [asset.id]: stored.source }));
    } catch (cause) {
      setSourceError(cause instanceof Error ? cause.message : 'The source could not be loaded.');
    }
  }

  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!file || uploading) return;
    const form = event.currentTarget;
    setUploading(true);
    setNotice('');
    setError('');
    try {
      const extension = file.name.toLowerCase().split('.').pop();
      if (!['md', 'py'].includes(extension ?? '') || file.size > 32 * 1024) {
        throw new Error('Choose a .py or .md file up to 32 KiB.');
      }
      const bytes = await file.arrayBuffer();
      let source: string;
      try {
        source = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
      } catch {
        throw new Error('Save the strategy file as UTF-8 and upload it again.');
      }
      if (!source.trim()) throw new Error('Choose a file that contains a strategy.');
      const asset = await request<LabStrategy>('/lab/strategies', {
        method: 'POST',
        body: JSON.stringify({
          name: name.trim(),
          kind: extension === 'py' ? 'python' : 'markdown',
          source,
        }),
      });
      onUpload(asset);
      setNotice(`${asset.name} v${asset.version} is ready to use in a new experiment.`);
      form.reset();
      setFile(null);
      setName('');
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Upload failed. Try again.');
      requestAnimationFrame(() => errorRef.current?.focus());
    } finally {
      setUploading(false);
    }
  }
  return (
    <div className="lab-library">
      <form
        aria-labelledby="upload-heading"
        className="panel auction-setup"
        action="/api/lab/strategies"
        method="post"
        onSubmit={upload}
      >
        <h2 id="upload-heading">Upload a strategy</h2>
        <p>
          Use the same name and file type to add a version. Each experiment uses the version
          selected for its bidder.
        </p>
        <label htmlFor="strategy-file">Python class or Agent Markdown</label>
        <input
          id="strategy-file"
          name="file"
          type="file"
          accept=".py,.md"
          required
          disabled={uploading}
          aria-describedby="strategy-file-help"
          onChange={(event) => {
            const selected = event.target.files?.[0] ?? null;
            setFile(selected);
            if (selected && !name.trim())
              setName(selected.name.replace(/\.[^.]+$/, '').slice(0, 64));
            setError('');
            setNotice('');
          }}
        />
        <small id="strategy-file-help">UTF-8 text · .py or .md · up to 32 KiB</small>
        <label htmlFor="strategy-name">Strategy name</label>
        <input
          id="strategy-name"
          name="name"
          type="text"
          required
          pattern=".*\S.*"
          maxLength={64}
          value={name}
          disabled={uploading}
          onChange={(event) => setName(event.target.value)}
        />
        <div className="lab-upload-actions">
          <button className="button primary" type="submit" disabled={uploading}>
            {uploading ? 'Uploading…' : 'Upload version'}
          </button>
          {samples.map((sample) => (
            <a
              key={sample.file}
              href={`data:text/plain;charset=utf-8,${encodeURIComponent(sample.source)}`}
              download={sample.file}
            >
              {sample.file.endsWith('.py') ? 'Python example' : 'Markdown example'}
            </a>
          ))}
        </div>
        {error && (
          <p className="error-banner" role="alert" tabIndex={-1} ref={errorRef}>
            {error}
          </p>
        )}
        {notice && <p role="status">{notice}</p>}
      </form>
      <section className="panel lab-versions" aria-labelledby="versions-heading">
        <h2 id="versions-heading">Available versions</h2>
        {assets.length ? (
          <ul>
            {assets.map((asset) => {
              const open = openId === asset.id;
              const label = `${asset.name} ${asset.kind === 'python' ? 'Python' : 'Agent Markdown'} v${asset.version}`;
              return (
                <li key={asset.id}>
                  <strong>{asset.name}</strong>
                  <span>
                    {asset.kind === 'python' ? 'Python' : 'Agent Markdown'} · v{asset.version}
                  </span>
                  <button
                    type="button"
                    className="button secondary lab-source-toggle"
                    aria-expanded={open}
                    aria-controls={`source-${asset.id}`}
                    aria-label={`${open ? 'Hide' : 'View'} source of ${label}`}
                    onClick={() => toggleSource(asset)}
                  >
                    {open ? 'Hide source' : 'View source'}
                  </button>
                  {open && (
                    <div id={`source-${asset.id}`}>
                      {sourceError ? (
                        <p className="error-banner" role="alert">
                          {sourceError}
                        </p>
                      ) : asset.id in sources ? (
                        <pre className="lab-source" tabIndex={0} aria-label={`Source of ${label}`}>
                          {sources[asset.id]}
                        </pre>
                      ) : (
                        <p role="status">Loading source…</p>
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        ) : (
          <p>Your uploaded versions will appear here.</p>
        )}
      </section>
    </div>
  );
}
