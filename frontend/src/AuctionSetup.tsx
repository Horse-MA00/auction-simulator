import { useEffect, useRef, useState } from 'react';
import type { FormEvent, InputHTMLAttributes } from 'react';
import type {
  Bidder,
  BidderStrategy,
  BundleValue,
  DefaultModels,
  Item,
  MechanismName,
  LabStrategy,
  StrategyCatalog,
  RunConfig,
} from './api';
import { fallbackModels, providerNames } from './api';
import ProviderModelFields from './ProviderModelFields';
import { isOpenAuction, mechanismInfo, strategyInfo } from './auction-options';

const MAX_CREDITS = 1_000_000_000;
const MAX_ITEMS = 8;
const MAX_PACKAGES = 16;
const MAX_PRICE_STEPS = 1000;
const exampleSignals = [15, 75, 80];
const defaultItems: Item[] = [
  { id: 'item_1', name: 'Item A' },
  { id: 'item_2', name: 'Item B' },
];

type Draft = RunConfig & {
  items: Item[];
  value_max: number;
  start_price: number;
  price_step: number;
  max_price: number;
  package_reserve: number;
};

const defaults: Draft = {
  item_name: 'GPU time allocation',
  reserve_price: 400,
  mechanism: 'first_price_sealed_bid',
  value_max: 1500,
  start_price: 1500,
  price_step: 50,
  max_price: 1500,
  package_reserve: 0,
  items: defaultItems,
  bidders: [
    { id: 'bidder_1', name: 'Aster', valuation: 1000, budget: 1000 },
    { id: 'bidder_2', name: 'Birch', valuation: 900, budget: 1000 },
    { id: 'bidder_3', name: 'Cedar', valuation: 1200, budget: 1500 },
  ],
};

function nextIndex(entries: { id: string }[]) {
  return Math.max(...entries.map(({ id }) => Number(id.split('_')[1]))) + 1;
}

function examplePackage(items: Item[], index: number): BundleValue {
  return index === 0
    ? { item_ids: items.slice(0, 2).map(({ id }) => id), amount: 100 }
    : { item_ids: [items[(index - 1) % items.length].id], amount: 60 };
}

function CreditField({
  id,
  label,
  value,
  onValue,
  min = 0,
  max = MAX_CREDITS,
  ...attributes
}: Omit<InputHTMLAttributes<HTMLInputElement>, 'onChange' | 'value'> & {
  id: string;
  label: string;
  value: number;
  onValue: (value: number) => void;
}) {
  return (
    <label htmlFor={id}>
      {label}
      <input
        {...attributes}
        id={id}
        type="number"
        required
        min={min}
        max={max}
        step="1"
        value={Number.isNaN(value) ? '' : value}
        onChange={(event) => onValue(event.target.valueAsNumber)}
      />
    </label>
  );
}

function PackageEditor({
  bidderId,
  bundles,
  items,
  onChange,
}: {
  bidderId: string;
  bundles: BundleValue[];
  items: Item[];
  onChange: (bundles: BundleValue[]) => void;
}) {
  function update(index: number, change: Partial<BundleValue>) {
    onChange(bundles.map((bundle, i) => (i === index ? { ...bundle, ...change } : bundle)));
  }

  return (
    <div className="roster-package-editor">
      <strong>Private package values</strong>
      {bundles.map((bundle, index) => {
        const prefix = `${bidderId}-package-${index}`;
        return (
          <fieldset className="package-option" key={prefix}>
            <legend>Package {index + 1}</legend>
            <div className="package-option__items">
              {items.map(({ id, name }) => (
                <label htmlFor={`${prefix}-${id}`} key={id}>
                  <input
                    id={`${prefix}-${id}`}
                    type="checkbox"
                    checked={bundle.item_ids.includes(id)}
                    onChange={(event) =>
                      update(index, {
                        item_ids: event.target.checked
                          ? [...bundle.item_ids, id]
                          : bundle.item_ids.filter((item) => item !== id),
                      })
                    }
                  />
                  {name || id}
                </label>
              ))}
            </div>
            <div className="package-option__actions">
              <CreditField
                id={`${prefix}-amount`}
                label="Package value"
                value={bundle.amount}
                onValue={(amount) => update(index, { amount })}
              />
              <button
                type="button"
                className="button secondary"
                aria-label={`Remove package ${index + 1}`}
                disabled={bundles.length <= 1}
                onClick={() => onChange(bundles.filter((_, i) => i !== index))}
              >
                Remove
              </button>
            </div>
          </fieldset>
        );
      })}
      <button
        type="button"
        className="button secondary"
        disabled={bundles.length >= Math.min(MAX_PACKAGES, 2 ** items.length - 1)}
        onClick={() => onChange([...bundles, { item_ids: [], amount: 60 }])}
      >
        Add package
      </button>
    </div>
  );
}

function RulesTicket({ mechanism }: { mechanism: MechanismName }) {
  const info = mechanismInfo[mechanism];
  return (
    <aside className="rules-ticket">
      <div className="rules-head">
        <span className="section-label">Auction rules</span>
        <h2>
          {info.heading[0]}
          <br />
          {info.heading[1]}
        </h2>
      </div>
      <dl className="rule-facts">
        <div>
          <dt>Format</dt>
          <dd>{info.kind === 'xor' ? 'Multiple items' : 'Single item'}</dd>
        </div>
        <div>
          <dt>Bidding</dt>
          <dd>{isOpenAuction(mechanism) ? 'Public actions' : 'Private submissions'}</dd>
        </div>
      </dl>
      <div className="rules-stub">
        <strong>Settlement</strong>
        <p>{info.settlement}</p>
      </div>
    </aside>
  );
}

export function Setup({
  onCreate,
  busy,
  assets = [],
  catalog = {},
  defaultModels = fallbackModels,
}: {
  onCreate: (config: RunConfig) => void;
  busy: boolean;
  assets?: LabStrategy[];
  catalog?: StrategyCatalog;
  defaultModels?: DefaultModels;
}) {
  const [config, setConfig] = useState<Draft>(defaults);
  const [error, setError] = useState('');
  const errorRef = useRef<HTMLParagraphElement>(null);
  const [commonStrategy, setCommonStrategy] = useState<'signal_update' | 'signal_fixed'>(
    'signal_update',
  );
  const { mechanism, bidders, items } = config;
  const provider = config.llm_provider ?? 'openai';
  const model = config.llm_model ?? defaultModels[provider];
  const info = mechanismInfo[mechanism];
  const isXor = info.kind === 'xor';
  const isOpen = isOpenAuction(mechanism);
  const isCommon = info.kind === 'japanese' && config.value_model === 'common_value_average';
  const hasMarkdown =
    !isCommon &&
    bidders.some((bidder) =>
      assets.some((asset) => asset.id === bidder.agent_id && asset.kind === 'markdown'),
    );
  const options = catalog[mechanism] ?? [];
  const experimentalEquilibrium =
    info.kind !== 'xor' &&
    mechanism !== 'second_price_sealed_bid' &&
    bidders.some(({ strategy }) => strategy === 'equilibrium');
  const usePrior = experimentalEquilibrium || bidders.some(({ strategy }) => strategy === 'robust');
  const priorMinimum = Math.max(1, ...bidders.map(({ valuation }) => valuation || 0));
  const reserve = isXor ? config.package_reserve : config.reserve_price;
  const priceLimit = Math.min(
    MAX_CREDITS,
    (config.reserve_price || 0) + (config.price_step || 1) * MAX_PRICE_STEPS,
  );

  useEffect(() => {
    if (error) errorRef.current?.focus();
  }, [error]);

  function reject(message: string) {
    if (message === error) errorRef.current?.focus();
    else setError(message);
  }

  function updateBidder(id: string, change: Partial<Bidder>) {
    setConfig((previous) => ({
      ...previous,
      bidders: previous.bidders.map((bidder) =>
        bidder.id === id ? { ...bidder, ...change } : bidder,
      ),
    }));
  }

  function selectMechanism(next: MechanismName) {
    const options = catalog[next] ?? [];
    setConfig((previous) => ({
      ...previous,
      mechanism: next,
      value_model: next === 'japanese_auction' ? previous.value_model : 'private',
      bidders: previous.bidders.map((bidder, index) => ({
        ...bidder,
        strategy: bidder.agent_id
          ? undefined
          : options.includes(bidder.strategy ?? 'fixed_80')
            ? bidder.strategy
            : options[0],
        ...(!bidder.bundle_values?.length && next === 'xor_combinatorial'
          ? { bundle_values: [examplePackage(previous.items, index)] }
          : {}),
      })),
    }));
  }

  function addBidder() {
    setConfig((previous) => {
      const next = nextIndex(previous.bidders);
      return {
        ...previous,
        bidders: [
          ...previous.bidders,
          {
            id: `bidder_${next}`,
            name: `Bidder ${next}`,
            valuation: 1000,
            budget: 1000,
            ...(isXor ? { bundle_values: [examplePackage(previous.items, next - 1)] } : {}),
          },
        ],
      };
    });
  }

  function removeItem(id: string) {
    setConfig((previous) => ({
      ...previous,
      items: previous.items.filter((item) => item.id !== id),
      bidders: previous.bidders.map((bidder) => ({
        ...bidder,
        bundle_values: bidder.bundle_values?.map((bundle) => ({
          ...bundle,
          item_ids: bundle.item_ids.filter((itemId) => itemId !== id),
        })),
      })),
    }));
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (
      experimentalEquilibrium &&
      (reserve !== 0 || bidders.some(({ budget, valuation }) => budget < valuation))
    ) {
      reject(
        'The equilibrium benchmark requires a zero reserve and budgets covering every valuation.',
      );
      return;
    }
    if (isXor) {
      for (const bidder of bidders) {
        const bundles = bidder.bundle_values ?? [];
        if (!bundles.length || bundles.some(({ item_ids }) => !item_ids.length)) {
          reject(`Select at least one item in every package for ${bidder.name}.`);
          return;
        }
        if (
          new Set(bundles.map(({ item_ids }) => [...item_ids].sort().join(','))).size !==
          bundles.length
        ) {
          reject(`Choose different items for each package for ${bidder.name}.`);
          return;
        }
      }
    }
    setError('');
    const request: RunConfig = {
      item_name: config.item_name,
      reserve_price: isCommon ? 0 : reserve,
      mechanism,
      bidders: bidders.map(({ bundle_values, signal, strategy, agent_id, ...bidder }, index) => ({
        ...bidder,
        ...(!isCommon ? (agent_id ? { agent_id } : { strategy }) : {}),
        ...(isXor ? { valuation: 1, bundle_values } : {}),
        ...(isCommon
          ? { valuation: 1, signal: signal ?? exampleSignals[index], strategy: commonStrategy }
          : {}),
      })),
      ...(isOpen ? { price_step: isCommon ? 1 : config.price_step } : {}),
      ...(info.kind === 'dutch' ? { start_price: config.start_price } : {}),
      ...(info.kind === 'english' || info.kind === 'japanese'
        ? { max_price: isCommon ? 100 : config.max_price }
        : {}),
      ...(hasMarkdown
        ? {
            llm_provider: provider,
            llm_model: model.trim(),
            max_llm_calls: config.max_llm_calls ?? 25,
          }
        : {}),
      ...(usePrior ? { value_max: config.value_max } : {}),
      ...(isXor ? { items } : {}),
      ...(isCommon ? { value_model: 'common_value_average' } : {}),
    };
    onCreate(request);
  }

  return (
    <>
      <form
        className="panel auction-setup"
        onSubmit={submit}
        onChange={() => error && setError('')}
      >
        <h2>Set up an auction</h2>
        <div className="auction-setup__fields">
          <label htmlFor="item-name">
            {isXor ? 'Auction name' : 'Item name'}
            <input
              id="item-name"
              required
              maxLength={120}
              value={config.item_name}
              disabled={busy}
              onChange={(event) => setConfig({ ...config, item_name: event.target.value })}
            />
          </label>
          {!isCommon && (
            <CreditField
              id="reserve-price"
              label={isXor ? 'Package reserve price' : 'Reserve price'}
              value={reserve}
              disabled={busy}
              onValue={(value) =>
                setConfig({
                  ...config,
                  ...(isXor ? { package_reserve: value } : { reserve_price: value }),
                })
              }
            />
          )}
          <div className="auction-setup__format">
            <label htmlFor="auction-format">Auction format</label>
            <select
              id="auction-format"
              value={mechanism}
              disabled={busy}
              onChange={(event) => selectMechanism(event.target.value as MechanismName)}
            >
              {(Object.keys(mechanismInfo) as MechanismName[]).map((name) => (
                <option key={name} value={name}>
                  {mechanismInfo[name].label}
                </option>
              ))}
            </select>
          </div>
          {hasMarkdown && (
            <>
              <ProviderModelFields
                provider={provider}
                model={model}
                disabled={busy}
                onProviderChange={(llm_provider) =>
                  setConfig({ ...config, llm_provider, llm_model: defaultModels[llm_provider] })
                }
                onModelChange={(llm_model) => setConfig({ ...config, llm_model })}
              />
              <CreditField
                id="max-llm-calls"
                label={`Maximum ${providerNames[provider]} calls`}
                min={1}
                max={1000}
                value={config.max_llm_calls ?? 25}
                disabled={busy}
                onValue={(max_llm_calls) => setConfig({ ...config, max_llm_calls })}
              />
            </>
          )}
          {info.kind === 'japanese' && (
            <div className="auction-setup__format">
              <label htmlFor="value-model">Value model</label>
              <select
                id="value-model"
                value={config.value_model ?? 'private'}
                aria-describedby="value-model-hint"
                disabled={busy}
                onChange={(event) =>
                  setConfig({ ...config, value_model: event.target.value as Draft['value_model'] })
                }
              >
                <option value="private">Independent private valuations</option>
                <option value="common_value_average" disabled={bidders.length !== 3}>
                  Common value · three private signals
                </option>
              </select>
              <small id="value-model-hint" className="field-hint">
                Common-value experiments require exactly three bidders.
              </small>
            </div>
          )}
          {isCommon && (
            <div className="auction-setup__format">
              <label htmlFor="common-strategy">Common-value strategy</label>
              <select
                id="common-strategy"
                value={commonStrategy}
                disabled={busy}
                aria-describedby="common-strategy-hint"
                onChange={(event) => setCommonStrategy(event.target.value as typeof commonStrategy)}
              >
                {(['signal_update', 'signal_fixed'] as const).map((option) => (
                  <option key={option} value={option}>
                    {strategyInfo[option].label}
                  </option>
                ))}
              </select>
              <small id="common-strategy-hint" className="field-hint">
                {strategyInfo[commonStrategy].description} All three bidders use the same strategy.
                The clock starts at zero and rises in one-credit steps.
              </small>
            </div>
          )}
          {isOpen && !isCommon && (
            <>
              <CreditField
                id="price-step"
                label={info.kind === 'english' ? 'Minimum raise' : 'Clock price step'}
                value={config.price_step}
                min={1}
                disabled={busy}
                onValue={(price_step) => setConfig({ ...config, price_step })}
              />
              {info.kind === 'dutch' ? (
                <CreditField
                  id="start-price"
                  label="Starting price"
                  value={config.start_price}
                  min={config.reserve_price || 0}
                  max={priceLimit}
                  disabled={busy}
                  onValue={(start_price) => setConfig({ ...config, start_price })}
                />
              ) : (
                <CreditField
                  id="max-price"
                  label="Maximum price"
                  value={config.max_price}
                  min={config.reserve_price || 0}
                  max={priceLimit}
                  disabled={busy}
                  onValue={(max_price) => setConfig({ ...config, max_price })}
                />
              )}
            </>
          )}
          {usePrior && (
            <CreditField
              id="value-max"
              label="Uniform valuation ceiling"
              aria-describedby="prior-hint"
              value={config.value_max}
              min={priorMinimum}
              disabled={busy}
              onValue={(value_max) => setConfig({ ...config, value_max })}
            />
          )}
        </div>
        {usePrior && (
          <p id="prior-hint" className="roster-rule">
            The valuation ceiling is public and must cover every valuation.
            {experimentalEquilibrium &&
              ' The equilibrium benchmark also requires a zero reserve and budgets covering every valuation.'}
          </p>
        )}
        {isXor && (
          <section className="auction-items">
            <div className="roster-heading">
              <h3>Auction items</h3>
              <button
                type="button"
                className="button secondary"
                disabled={busy || items.length >= MAX_ITEMS}
                onClick={() => {
                  const next = nextIndex(items);
                  setConfig({
                    ...config,
                    items: [...items, { id: `item_${next}`, name: `Item ${next}` }],
                  });
                }}
              >
                Add item
              </button>
            </div>
            {items.map((item, index) => (
              <div className="auction-item" key={item.id}>
                <label htmlFor={`auction-${item.id}`}>
                  Item {index + 1} name
                  <input
                    id={`auction-${item.id}`}
                    required
                    maxLength={60}
                    value={item.name}
                    disabled={busy}
                    onChange={(event) =>
                      setConfig({
                        ...config,
                        items: items.map((entry) =>
                          entry.id === item.id ? { ...entry, name: event.target.value } : entry,
                        ),
                      })
                    }
                  />
                </label>
                <button
                  type="button"
                  className="button secondary"
                  aria-label={`Remove item ${index + 1}`}
                  disabled={busy || items.length <= 2}
                  onClick={() => removeItem(item.id)}
                >
                  Remove
                </button>
              </div>
            ))}
          </section>
        )}
        <div className="roster-heading">
          <h3>Bidder strategies</h3>
          <button
            type="button"
            className="button secondary"
            onClick={addBidder}
            disabled={isCommon || bidders.length >= 8 || busy}
          >
            + Add bidder
          </button>
        </div>
        <p className="roster-rule">
          {isCommon
            ? 'Enter each bidder’s private signal from 0 to 100. The average determines the item’s final value.'
            : 'Choose a strategy for each bidder. Values and budgets are private.'}
        </p>
        <div className="roster-list">
          {bidders.map((bidder, index) => {
            const { id } = bidder;
            const strategy = bidder.strategy ?? options[0];
            const asset = assets.find((entry) => entry.id === bidder.agent_id);
            return (
              <fieldset className="roster-ticket" key={id} disabled={busy}>
                <legend className="auction-visually-hidden">Bidder {index + 1}</legend>
                <div className="roster-ticket__stub" aria-hidden="true">
                  <span>Bidder</span>
                  <b>{String(index + 1).padStart(2, '0')}</b>
                </div>
                <div className="roster-ticket__fields">
                  <label className="roster-name" htmlFor={`${id}-name`}>
                    Name
                    <input
                      id={`${id}-name`}
                      aria-label={`Bidder ${index + 1} name`}
                      required
                      maxLength={60}
                      value={bidder.name}
                      onChange={(event) => updateBidder(id, { name: event.target.value })}
                    />
                  </label>
                  {isCommon ? (
                    <CreditField
                      id={`${id}-signal`}
                      label="Private signal"
                      aria-label={`Bidder ${index + 1} private signal`}
                      value={bidder.signal ?? exampleSignals[index]}
                      max={100}
                      onValue={(signal) => updateBidder(id, { signal })}
                    />
                  ) : (
                    !isXor && (
                      <CreditField
                        id={`${id}-valuation`}
                        label="Valuation"
                        aria-label={`Bidder ${index + 1} valuation`}
                        min={1}
                        value={bidder.valuation}
                        onValue={(valuation) => updateBidder(id, { valuation })}
                      />
                    )
                  )}
                  <CreditField
                    id={`${id}-budget`}
                    label="Budget"
                    aria-label={`Bidder ${index + 1} budget`}
                    min={isCommon ? 100 : 0}
                    value={bidder.budget}
                    onValue={(budget) => updateBidder(id, { budget })}
                  />
                  {!isCommon && (
                    <div className="roster-strategy">
                      <label htmlFor={`${id}-strategy`}>Strategy</label>
                      <select
                        id={`${id}-strategy`}
                        aria-label={`Bidder ${index + 1} strategy`}
                        aria-describedby={`${id}-strategy-hint`}
                        value={bidder.agent_id ?? strategy}
                        onChange={(event) => {
                          const selected = event.target.value;
                          const external = assets.some((entry) => entry.id === selected);
                          updateBidder(
                            id,
                            external
                              ? { agent_id: selected, strategy: undefined }
                              : { agent_id: undefined, strategy: selected as BidderStrategy },
                          );
                        }}
                      >
                        {options.map((option) => (
                          <option key={option} value={option}>
                            {strategyInfo[option].label}
                          </option>
                        ))}
                        {assets.length > 0 && (
                          <optgroup label="Uploaded strategies">
                            {assets.map((asset) => (
                              <option key={asset.id} value={asset.id}>
                                {asset.name} · v{asset.version} ·{' '}
                                {asset.kind === 'python' ? 'Python' : 'Markdown'}
                              </option>
                            ))}
                          </optgroup>
                        )}
                      </select>
                      <small id={`${id}-strategy-hint`}>
                        {asset
                          ? asset.kind === 'python'
                            ? 'Runs the uploaded Python class.'
                            : `Sends this bidder’s observation and instructions to ${providerNames[provider]}.`
                          : strategyInfo[strategy]?.description}
                      </small>
                    </div>
                  )}
                  {isXor && (
                    <PackageEditor
                      bidderId={id}
                      bundles={bidder.bundle_values ?? []}
                      items={items}
                      onChange={(bundle_values) => updateBidder(id, { bundle_values })}
                    />
                  )}
                </div>
                <button
                  className="roster-remove"
                  type="button"
                  aria-label={`Remove bidder ${index + 1}`}
                  disabled={isCommon || bidders.length <= 2}
                  onClick={() =>
                    setConfig({ ...config, bidders: bidders.filter((entry) => entry.id !== id) })
                  }
                >
                  <svg
                    aria-hidden="true"
                    width="18"
                    height="18"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.7"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  >
                    <path d="M4 7h16M9 7V4h6v3M6.5 7l1 13h9l1-13M10 10.5v6M14 10.5v6" />
                  </svg>
                </button>
              </fieldset>
            );
          })}
        </div>
        {error && (
          <p className="error-banner" role="alert" tabIndex={-1} ref={errorRef}>
            {error}
          </p>
        )}
        <div className="auction-setup__submit">
          <span>{bidders.length} bidders</span>
          <button className="button primary" type="submit" disabled={busy}>
            {busy ? 'Creating…' : 'Create auction →'}
          </button>
        </div>
      </form>
      <RulesTicket mechanism={mechanism} />
    </>
  );
}
