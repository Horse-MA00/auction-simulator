import { useId } from 'react';
import { providerNames, type LlmProvider } from './api';

export default function ProviderModelFields({
  provider,
  model,
  disabled,
  onProviderChange,
  onModelChange,
}: {
  provider: LlmProvider;
  model: string;
  disabled: boolean;
  onProviderChange: (provider: LlmProvider) => void;
  onModelChange: (model: string) => void;
}) {
  const id = useId();
  const isRouter = provider === 'openrouter';
  return (
    <>
      <label>
        Model provider
        <select
          name="provider"
          value={provider}
          disabled={disabled}
          onChange={(event) => onProviderChange(event.target.value as LlmProvider)}
        >
          {Object.entries(providerNames).map(([value, name]) => (
            <option key={value} value={value}>
              {name}
            </option>
          ))}
        </select>
      </label>
      <div>
        <label htmlFor={id}>{providerNames[provider]} model</label>
        <input
          id={id}
          name="model"
          value={model}
          required
          maxLength={128}
          pattern={
            isRouter
              ? String.raw`[A-Za-z0-9][A-Za-z0-9._\-]*/[A-Za-z0-9][A-Za-z0-9._:\-]*`
              : String.raw`[A-Za-z0-9][A-Za-z0-9._:\-]*`
          }
          aria-describedby={isRouter ? id + '-hint' : undefined}
          autoCapitalize="none"
          spellCheck={false}
          disabled={disabled}
          onChange={(event) => onModelChange(event.target.value)}
        />
        {isRouter && (
          <small id={id + '-hint'} className="field-hint">
            Enter the full model ID, such as openai/gpt-4o-mini.
          </small>
        )}
      </div>
    </>
  );
}
