import {
  Fragment,
  useContext,
  useId,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type FormEvent,
} from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronDown, Search } from 'lucide-react'

import { api } from '../api/client'
import { Select, TextInput } from './Control'
import { Menu } from './Menu'
import { SettingField } from './SettingField'
import { ConnectSteps, useProviderConnect } from './ProviderConnectFlow'
import {
  type Harness,
  type Account,
  type InstructionSetting,
  type AppSettingChoices,
  type AppSettings,
  type Billing,
  type NotificationChannel,
  type Pat,
  type PersonalSettings,
  type Provider,
  type ProviderCatalog,
  type ProviderDirectoryEntry,
  type ProviderKey,
  type ProviderSubscription,
  type SkillCollection,
  type UpdateAppsSettingsRequest,
  type UsageMetric,
  type UsageProviderSummary,
  type UsageResponse,
} from '../api/types'
import { appLabel } from '../apps/registry'
import { refreshInbox } from '../lib/inbox'
import { clockTime, money, relTimeFromIso, secondsUntil } from '../lib/format'
import { useUsageToday } from '../lib/useUsage'
import { useTicker } from '../lib/useTicker'
import { ScreenWakeLockContext } from '../lib/useScreenWakeLock'
import { useFormatters } from '../lib/preferences'
import { Bar } from './UsagePanel'
import { harnessColors } from '../lib/harnessColors'
import {
  SETTINGS_FIELDS,
  isFieldVisible,
  withLiveChoices,
  type Catalog,
  type CatalogChoice,
  type Defaults,
} from './settings'

const keyOnly = (harness: Harness | undefined) =>
  Boolean(harness) && !harness!.billingOptions.includes('subscription')

const harnessNeedsKey = (harness: Harness, catalog: Catalog) =>
  keyOnly(harness) && !catalog.hasApiKeyFor(harness)

const BILLINGS: Billing[] = ['subscription', 'api_key']
const billingLabel = (billing: string) => (billing === 'api_key' ? 'API key' : 'subscription')

const TIMEOUTS = [600, 900, 1800, 3600, 7200]

export function Switch({
  on,
  onClick,
  disabled,
  label,
  id,
}: {
  on: boolean
  onClick: () => void
  disabled?: boolean
  label?: string
  id?: string
}) {
  return (
    <button
      type="button"
      id={id}
      className={'set-switch' + (on ? ' on' : '')}
      onClick={onClick}
      disabled={disabled}
      aria-pressed={on}
      aria-label={label}
    />
  )
}

interface ModelChoice extends CatalogChoice {
  harness?: string
  harnessLabel?: string
  harnessDescription?: string
}

export function ModelChooser({
  id,
  value,
  displayValue,
  choices,
  onPick,
  disabled,
  label,
  inheritLabel,
  isOverride = false,
  onAddProvider,
  harness,
  groupBy = 'provider',
  onOpenChange,
}: {
  id?: string
  value: string | null
  displayValue: string
  choices: ModelChoice[]
  onPick: (value: string | null, harness?: string) => void
  disabled: boolean
  label: string
  inheritLabel?: string
  isOverride?: boolean
  onAddProvider: () => void
  harness?: string
  groupBy?: 'provider' | 'harness'
  onOpenChange?: (open: boolean) => void
}) {
  const [anchor, setAnchor] = useState<HTMLButtonElement | null>(null)
  const [search, setSearch] = useState('')
  const choicesId = useId()
  const selected = choices.find((choice) => choice.id === (value ?? displayValue) && (groupBy === 'provider' || choice.harness === harness))

  const query = search.trim().toLocaleLowerCase()
  const visible = choices.filter((choice) =>
    [choice.label, choice.id, choice.providerLabel, choice.provider, choice.harnessLabel ?? ''].some((term) =>
      term.toLocaleLowerCase().includes(query),
    ),
  )
  const grouped = visible.reduce((groups, choice) => {
    const group = groupBy === 'harness' ? choice.harness! : choice.provider
    const models = groups.get(group) ?? []
    models.push(choice)
    groups.set(group, models)
    return groups
  }, new Map<string, ModelChoice[]>())
  const hasRunnable = choices.some((choice) => choice.enabled)
  const close = () => {
    if (document.activeElement?.closest('.model-chooser')) anchor?.focus()
    setAnchor(null)
    setSearch('')
    onOpenChange?.(false)
  }
  const pick = (next: string | null, harness?: string) => {
    onPick(next, harness)
    close()
  }
  return (
    <>
      <button
        id={id}
        type="button"
        className="druks-picker-trigger model-chooser-trigger"
        aria-label={`${label}: ${inheritLabel && !isOverride ? 'Inherit · ' : ''}${selected?.label ?? displayValue}${selected || value ? ` · ${groupBy === 'harness' ? selected?.harnessLabel ?? harness : value ?? displayValue}` : ''}`}
        title={selected?.label ?? displayValue}
        aria-haspopup="dialog"
        aria-expanded={Boolean(anchor)}
        aria-controls={anchor ? choicesId : undefined}
        disabled={disabled}
        onClick={(event) => {
          onOpenChange?.(!anchor)
          setAnchor(anchor ? null : event.currentTarget)
        }}
      >
        <span className="cell-val druks-picker-trigger__value">
          {inheritLabel && !isOverride && <span className="cell-inherit">Inherit</span>}
          <span>{selected?.label ?? displayValue}</span>
          {selected && (groupBy === 'harness' ? <small>in {selected.harnessLabel}</small> : <code>{selected.id}</code>)}
        </span>
        <ChevronDown className="cell-arrow druks-picker-trigger__indicator" aria-hidden="true" />
      </button>
      {anchor && (
        <Menu anchor={anchor} onClose={close}>
          <div className="model-chooser" id={choicesId} role="dialog" aria-label={`${label} choices`}>
            <label className="druks-field druks-field--compact">
              <Search aria-hidden="true" />
              <input
                autoFocus
                type="search"
                className="model-chooser-search"
                aria-label="Search models"
                placeholder="Search models or providers"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
              />
            </label>
            <div className="model-chooser-options">
              {inheritLabel && (
                <button
                  type="button"
                  aria-pressed={!isOverride}
                  className="model-chooser-option"
                  onClick={() => pick(null)}
                >
                  <span>Inherit</span>
                  <small>{inheritLabel}</small>
                </button>
              )}
              {[...grouped.entries()].map(([providerId, models]) => (
                <div className="model-chooser-group" role="group" aria-label={groupBy === 'harness' ? models[0]!.harnessLabel : models[0]!.providerLabel} key={providerId}>
                  <div className="model-chooser-provider">
                    <span>{groupBy === 'harness' ? models[0]!.harnessLabel : models[0]!.providerLabel}</span>
                    {groupBy === 'harness' ? <small>{models[0]!.harnessDescription}</small> : <code>{providerId}</code>}
                  </div>
                  {models.map((model) => (
                    <button
                      type="button"
                      aria-pressed={value === model.id && (groupBy === 'provider' || harness === model.harness)}
                      aria-disabled={!model.enabled}
                      className="model-chooser-option"
                      disabled={!model.enabled}
                      key={model.id}
                      onClick={() => pick(model.id, model.harness)}
                    >
                      <span>{model.label}</span>
                      <small>{model.enabled ? model.id : model.unavailableReason}</small>
                    </button>
                  ))}
                </div>
              ))}
            </div>
            {visible.length === 0 && <p className="model-chooser-empty" role="status">No model matches this search.</p>}
            {!hasRunnable &&
              choices.some((choice) => choice.unavailableReason?.toLocaleLowerCase().startsWith('add ')) && (
                <button type="button" className="model-chooser-setup druks-button druks-button--quiet druks-button--compact" onClick={onAddProvider}>
                  Add a provider key
                </button>
              )}
          </div>
        </Menu>
      )}
    </>
  )
}

type CellValue = string | number | null

function InheritCell({
  agentLabel,
  kind,
  value,
  resolvedLabel,
  inheritLabel,
  harness,
  billing,
  harnesses,
  catalog,
  allowedEfforts,
  onPick,
  onAddProvider,
  disabled,
  fixed = false,
}: {
  agentLabel: string
  kind: 'harness' | 'model' | 'billing' | 'effort' | 'timeout'
  value: CellValue
  resolvedLabel: string
  inheritLabel: string
  harness: string
  billing: Billing
  harnesses: Harness[]
  catalog: Catalog
  allowedEfforts: string[]
  onPick: (value: CellValue) => void
  onAddProvider: () => void
  disabled: boolean
  fixed?: boolean
}) {
  const isOverride = value !== null && value !== undefined
  if (kind === 'model') {
    return (
      <ModelChooser
        value={typeof value === 'string' ? value : null}
        displayValue={resolvedLabel}
        choices={catalog.modelsOf(harness, billing)}
        onPick={onPick}
        disabled={disabled}
        label={`Model for ${agentLabel}`}
        inheritLabel={inheritLabel}
        isOverride={isOverride}
        onAddProvider={onAddProvider}
      />
    )
  }
  const options = kind === 'harness'
    ? harnesses.map((entry) => ({
        value: entry.name,
        label: harnessNeedsKey(entry, catalog) ? `${entry.name} — add an API key` : entry.name,
        disabled: harnessNeedsKey(entry, catalog),
      }))
    : kind === 'billing'
      ? BILLINGS.map((entry) => ({ value: entry, label: billingLabel(entry), disabled: false }))
      : kind === 'effort'
        ? allowedEfforts.map((entry) => ({ value: entry, label: entry, disabled: false }))
        : TIMEOUTS.map((entry) => ({ value: String(entry), label: `${entry}s`, disabled: false }))
  // An override saved outside today's choices still shows as itself, not as Inherit.
  if (isOverride && !options.some((option) => option.value === String(value)))
    options.push({ value: String(value), label: kind === 'timeout' ? `${value}s` : String(value), disabled: false })
  return (
    <Select
      aria-label={`${kind} for ${agentLabel}`}
      value={isOverride ? String(value) : ''}
      onChange={(event) => onPick(event.target.value === '' ? null : kind === 'timeout' ? Number(event.target.value) : event.target.value)}
      disabled={disabled}
    >
      <option value="">{fixed ? `Fixed · ${resolvedLabel}` : `Inherit · ${inheritLabel}`}</option>
      {options.map((option) => (
        <option key={option.value} value={option.value} disabled={option.disabled}>
          {option.label}
        </option>
      ))}
    </Select>
  )
}

export function PreferencesPane({
  timezone,
  setTimezone,
  theme,
  setTheme,
  notificationChannelId,
  setNotificationChannelId,
  notificationChannels,
  chatSubscription,
  setChatSubscription,
  subscriptions,
  busy,
}: {
  timezone: string
  setTimezone: (timezone: string) => void
  theme: PersonalSettings['theme']
  setTheme: (theme: PersonalSettings['theme']) => void
  notificationChannelId: string | null
  setNotificationChannelId: (channelId: string | null) => void
  notificationChannels: NotificationChannel[] | null
  chatSubscription: PersonalSettings['chatSubscription']
  setChatSubscription: (chatSubscription: PersonalSettings['chatSubscription']) => void
  subscriptions: ProviderSubscription[]
  busy: boolean
}) {
  useTicker()
  const timezones = useMemo(() => ['UTC', ...Intl.supportedValuesOf('timeZone')], [])
  const clock = clockTime(new Date().toISOString(), timezone)
  const screen = useContext(ScreenWakeLockContext)!
  let screenStatus = 'It is off now. The browser turns it off while the tab does not show.'
  if (!screen.isSupported) screenStatus = 'This browser cannot keep the screen on.'
  else if (!screen.isEnabled) screenStatus = 'It is off now.'
  else if (screen.error) screenStatus = `The browser refused: ${screen.error}`
  else if (screen.isActive) screenStatus = 'It is on now.'

  // The subscription that your chats run on stays listed after it expires, so the field
  // never shows a blank.
  const isListed = (provider: string) =>
    provider === chatSubscription ||
    subscriptions.some((row) => row.provider === provider && row.connected)
  return (
    <div className="nv-prefs druks-panel">
      <div className="nv-pref" data-setting={SETTINGS_FIELDS.timezone.field}>
        <div>
          <label htmlFor="personal-timezone">Timezone</label>
          <p id="timezone-help">
            The times that you see, and the local time of your reminders and of the schedules
            that you ask an agent for. Workflow schedules use the timezone of the installation.
            It is {clock} there now.
          </p>
        </div>
        <Select
          id="personal-timezone"
          aria-describedby="timezone-help"
          value={timezone}
          onChange={(event) => setTimezone(event.target.value)}
          disabled={busy}
        >
          {timezones.map((timezone) => (
            <option key={timezone} value={timezone}>
              {timezone}
            </option>
          ))}
        </Select>
      </div>
      <div className="nv-pref">
        <div>
          <label htmlFor="personal-theme">Theme</label>
          <p id="theme-help">Light, dark, or the same as this computer.</p>
        </div>
        <Select
          id="personal-theme"
          aria-describedby="theme-help"
          value={theme}
          onChange={(event) => setTheme(event.target.value as PersonalSettings['theme'])}
          disabled={busy}
        >
          <option value="system">System</option>
          <option value="light">Light</option>
          <option value="dark">Dark</option>
        </Select>
      </div>
      {notificationChannels && (
        <div className="nv-pref" data-setting={SETTINGS_FIELDS.notifications.field}>
          <div>
            <label htmlFor="personal-notifications">Notifications</label>
            <p id="notifications-help">
              Where the bot sends your notifications. Invite the bot to a channel to see it here.
            </p>
          </div>
          <Select
            id="personal-notifications"
            aria-describedby="notifications-help"
            value={notificationChannelId ?? ''}
            onChange={(event) => setNotificationChannelId(event.target.value || null)}
            disabled={busy}
          >
            <option value="">Slack direct message</option>
            {notificationChannelId && !notificationChannels.some((channel) => channel.id === notificationChannelId) && (
              <option value={notificationChannelId}>{notificationChannelId}</option>
            )}
            {notificationChannels.map((channel) => (
              <option key={channel.id} value={channel.id}>
                #{channel.name}
              </option>
            ))}
          </Select>
        </div>
      )}
      <div className="nv-pref">
        <div>
          <label htmlFor="personal-chat-subscription">Chat model</label>
          <p id="chat-model-help">
            What your own chats with Chat run on. Agents and runs keep the team's settings.
          </p>
        </div>
        <Select
          id="personal-chat-subscription"
          aria-describedby="chat-model-help"
          value={chatSubscription ?? ''}
          onChange={(event) => setChatSubscription((event.target.value || null) as PersonalSettings['chatSubscription'])}
          disabled={busy}
        >
          <option value="">Follow the team</option>
          {isListed('anthropic') && <option value="anthropic">Your Claude plan</option>}
          {isListed('openai') && <option value="openai">Your ChatGPT plan</option>}
        </Select>
      </div>
      <div className="nv-pref">
        <div>
          <label htmlFor="personal-screen">Screen</label>
          <p id="screen-help" aria-live="polite">
            Keep the screen on while Druks shows, in this browser. {screenStatus}
          </p>
        </div>
        <Select
          id="personal-screen"
          aria-describedby="screen-help"
          value={screen.isEnabled ? 'on' : 'off'}
          onChange={(event) => screen.keepScreenOn(event.target.value === 'on')}
          disabled={!screen.isSupported}
        >
          <option value="on">Stays on</option>
          <option value="off">Can turn off</option>
        </Select>
      </div>
    </div>
  )
}

export function InstructionsPane({
  defaults,
  onDefaults,
  accounts,
  apps,
  harnessByName,
  harnessColor,
  catalog,
  allowedEfforts,
  onOpenApp,
  onAddProvider,
  busy,
}: {
  defaults: Defaults
  onDefaults: (next: Defaults) => void
  accounts: Account[]
  apps: AppSettings[]
  harnessByName: Record<string, Harness>
  harnessColor: Record<string, string>
  catalog: Catalog
  allowedEfforts: string[]
  onOpenApp: (app: string) => void
  onAddProvider: () => void
  busy: boolean
}) {
  const fieldId = useId()
  const id = (field: string) => `${fieldId}-${field}`
  const harnesses = Object.values(harnessByName)
  const models = catalog.modelsOf(defaults.defaultHarness, defaults.defaultBilling)
  const defaultKeyOnly = keyOnly(harnessByName[defaults.defaultHarness])
  const timeouts = TIMEOUTS.includes(defaults.defaultTimeout)
    ? TIMEOUTS
    : [...TIMEOUTS, defaults.defaultTimeout].sort((a, b) => a - b)
  const set = (patch: Partial<Defaults>) => onDefaults({ ...defaults, ...patch })
  const setTriple = (harness: string, billing: Billing) => {
    const choices = catalog.modelsOf(harness, billing)
    const currentIsRunnable = choices.some(
      (choice) => choice.id === defaults.defaultModel && choice.enabled,
    )
    set({
      defaultHarness: harness,
      defaultBilling: billing,
      defaultModel: currentIsRunnable
        ? defaults.defaultModel
        : (choices.find((choice) => choice.enabled)?.id ?? defaults.defaultModel),
    })
  }
  const setHarness = (name: string) =>
    setTriple(name, keyOnly(harnessByName[name]) ? 'api_key' : defaults.defaultBilling)

  return (
    <div className="set-pane mcp-pane settings-instructions">
      <header className="mcp-pane-head">
        <p className="mcp-pane-sub">Shared execution settings for this installation. Instruction overrides take priority.</p>
      </header>

      <section className="set-group settings-default-execution">
        <h2>Default execution</h2>
        <p>All accounts use these defaults unless an instruction has an override.</p>
        <div className="set-defaults">
          <div className="mcp-field" data-setting={SETTINGS_FIELDS.harness.field}>
            <label className="mcp-label" htmlFor={id('harness')}>
              Harness
            </label>
            <Select
              id={id('harness')}
              value={defaults.defaultHarness}
              onChange={(e) => setHarness(e.target.value)}
              disabled={busy}
            >
              {harnesses.map((harness) => (
                <option
                  key={harness.name}
                  value={harness.name}
                  disabled={harnessNeedsKey(harness, catalog)}
                >
                  {harness.name}
                  {harnessNeedsKey(harness, catalog) ? ' — add an API key' : ''}
                </option>
              ))}
            </Select>
          </div>
          <div className="mcp-field" data-setting={SETTINGS_FIELDS.model.field}>
            <label className="mcp-label" htmlFor={id('model')}>
              Model
            </label>
            <ModelChooser
              id={id('model')}
              value={defaults.defaultModel}
              displayValue={defaults.defaultModel}
              choices={models}
              onPick={(model) => model && set({ defaultModel: model })}
              disabled={busy}
              label="Model"
              onAddProvider={onAddProvider}
            />
          </div>
          <div className="mcp-field" data-setting={SETTINGS_FIELDS.billing.field}>
            <label className="mcp-label" htmlFor={id('billing')}>
              Billing
            </label>
            <Select
              id={id('billing')}
              value={defaults.defaultBilling}
              onChange={(e) => setTriple(defaults.defaultHarness, e.target.value as Billing)}
              disabled={busy || defaultKeyOnly}
            >
              {BILLINGS.map((billing) => (
                <option key={billing} value={billing}>
                  {billingLabel(billing)}
                </option>
              ))}
            </Select>
          </div>
          <div className="mcp-field" data-setting={SETTINGS_FIELDS.effort.field}>
            <label className="mcp-label" htmlFor={id('effort')}>
              Effort
            </label>
            <Select
              id={id('effort')}
              value={defaults.defaultEffort}
              onChange={(e) => set({ defaultEffort: e.target.value })}
              disabled={busy}
            >
              {allowedEfforts.map((effort) => (
                <option key={effort} value={effort}>
                  {effort}
                </option>
              ))}
            </Select>
          </div>
          <div className="mcp-field" data-setting={SETTINGS_FIELDS.timeout.field}>
            <label className="mcp-label" htmlFor={id('timeout')}>
              Timeout
            </label>
            <Select
              id={id('timeout')}
              value={String(defaults.defaultTimeout)}
              onChange={(e) => set({ defaultTimeout: Number(e.target.value) })}
              disabled={busy}
            >
              {timeouts.map((timeout) => (
                <option key={timeout} value={timeout}>
                  {timeout}s
                </option>
              ))}
            </Select>
          </div>
          <div className="mcp-field" data-setting={SETTINGS_FIELDS.unattendedAccount.field}>
            <label className="mcp-label" htmlFor={id('unattended-account')}>Unattended runs use</label>
            <TextInput
              id={id('unattended-account')}
              readOnly
              value={accounts.find((account) => account.isDefault)?.username ?? 'Complete account setup'}
            />
            <span className="set-field-help">
              The default account supplies subscriptions for unattended runs.
            </span>
          </div>
        </div>
        <div className="settings-switches">
          <div className="settings-switch" data-setting={SETTINGS_FIELDS.fastMode.field}>
          <div>
            <label className="mcp-label" htmlFor={id('fast')}>
              Fast mode
            </label>
            <span className="set-field-help">
              Use fast mode where the selected model supports it.
            </span>
          </div>
          <Switch
            id={id('fast')}
            on={defaults.fastMode}
            onClick={() => set({ fastMode: !defaults.fastMode })}
            disabled={busy}
            label="Fast mode"
          />
          </div>
          <div className="settings-switch" data-setting={SETTINGS_FIELDS.includeApps.field}>
          <div>
            <label className="mcp-label" htmlFor={id('include-apps')}>
              Include apps
            </label>
            <span className="set-field-help">
              claude.ai connectors and ChatGPT apps in sandboxes, from the subscription a run
              uses.
            </span>
          </div>
          <Switch
            id={id('include-apps')}
            on={defaults.includeApps}
            onClick={() => set({ includeApps: !defaults.includeApps })}
            disabled={busy}
            label="Include apps"
          />
          </div>
        </div>
        {!models.some((model) => model.id === defaults.defaultModel && model.enabled) && (
          <div className="model-chooser-warning" role="status">
            Choose a model with a connected credential before you save these defaults.
          </div>
        )}
      </section>

      <div className="set-group">
        <div className="set-group-label">Resolved instructions and bots</div>
        <p className="set-field-help">These instructions and bots use the installation defaults and shared app overrides.</p>
        <div className="set-table instructions-table">
          <div className="set-thead">
            <div>name</div>
            <div>harness</div>
            <div>model</div>
            <div>billing</div>
            <div>effort</div>
            <div>timeout</div>
          </div>
          {apps.filter((app) => app.instructions.length > 0).map((app) => (
            <Fragment key={app.name}>
              <div className="instructions-app">
                <span>{appLabel(app.name)}</span>
                <button
                  type="button"
                  className="instructions-app-link druks-button druks-button--quiet druks-button--compact"
                  onClick={() => onOpenApp(app.name)}
                  aria-label={`Open ${appLabel(app.name)}`}
                >
                  ›
                </button>
              </div>
              {app.instructions.map((agent) => (
                <ResolvedInstructionRow
                  key={agent.name}
                  agent={agent}
                  harnessByName={harnessByName}
                  harnessColor={harnessColor}
                />
              ))}
            </Fragment>
          ))}
        </div>
        <div className="instructions-legend">
          <span>
            <span className="ov-dot" /> overridden on the app&apos;s page
          </span>
          <span>⚬ fixed: this harness takes keys only</span>
        </div>
      </div>
    </div>
  )
}

function ResolvedInstructionRow({
  agent,
  harnessByName,
  harnessColor,
}: {
  agent: InstructionSetting
  harnessByName: Record<string, Harness>
  harnessColor: Record<string, string>
}) {
  const locked = keyOnly(harnessByName[agent.harness])
  const cell = (value: string, overridden: boolean) => (
    <span className="instructions-cell">
      {overridden && <span className="ov-dot" />}
      {value}
    </span>
  )
  return (
    <div className="set-trow">
      <div className="agent-cell instructions-name">
        <span className="agent-name">{agent.label}</span>
        <span className="agent-desc">{agent.description}</span>
      </div>
      <div>
        <span
          className="instructions-cell"
          style={{ '--fam': harnessColor[agent.harness] } as CSSProperties}
        >
          {agent.harnessSource === 'override' && <span className="ov-dot" />}
          {agent.harness}
        </span>
      </div>
      <div>{cell(agent.model, agent.source === 'override')}</div>
      <div>
        <span className={'instructions-cell' + (locked ? ' instructions-locked' : '')}>
          {agent.billingSource === 'override' && !locked && <span className="ov-dot" />}
          {billingLabel(agent.billing)}
          {locked && ' ⚬'}
        </span>
      </div>
      <div>{cell(agent.effort, agent.effortSource === 'override')}</div>
      <div>{cell(agent.timeout + 's', agent.timeoutSource === 'override')}</div>
    </div>
  )
}

const subscriptionReasons: Record<string, string> = {
  user: 'by you',
  client_replaced: 'client credentials replaced',
  card_changed: 'service settings changed',
  service_disconnected: 'service disconnected',
  server_removed: 'server removed',
  invalid_grant: 'the provider ended this sign-in',
  replaced: 'replaced by a new sign-in',
}

function SubscriptionStatus({ connected, label }: { connected: boolean; label?: string }) {
  return (
    <span className={'mcp-conn' + (connected ? ' is-live' : '')}>
      <span className="mcp-conn-dot" />
      {label ?? (connected ? 'Connected' : 'Not connected')}
    </span>
  )
}

export function ProvidersPane({
  adding,
  onAddingChange,
  providers,
  registeredProviders,
  subscriptions,
  keys,
  catalogs,
  loading,
  requestError,
  onRetry,
  isAdmin,
}: {
  adding: boolean
  onAddingChange: (adding: boolean) => void
  providers: Provider[]
  registeredProviders: Provider[]
  subscriptions: ProviderSubscription[]
  keys: ProviderKey[]
  catalogs: ProviderCatalog[]
  loading: boolean
  requestError: string | null
  onRetry: () => void
  isAdmin: boolean
}) {
  const [managing, setManaging] = useState<string | null>(null)
  const [search, setSearch] = useState('')
  const [pendingProviders, setPendingProviders] = useState<Provider[]>([])
  const directoryQuery = useQuery({
    queryKey: ['providerDirectory'],
    queryFn: () => api.providerDirectory(),
    enabled:
      (isAdmin && adding) ||
      providers.some(
        (provider) => !registeredProviders.some((entry) => entry.id === provider.id),
      ),
    staleTime: 60_000,
    retry: 1,
  })
  const usageQuery = useQuery<UsageResponse>({
    queryKey: ['usage'],
    queryFn: () => api.usage(),
    retry: 1,
    refetchOnWindowFocus: 'always',
  })
  const todayQuery = useUsageToday()
  const configuredIds = new Set([
    ...subscriptions.map((row) => row.provider),
    ...keys.map((row) => row.provider),
    ...pendingProviders.map((provider) => provider.id),
    ...(isAdmin || loading || requestError ? [] : registeredProviders)
      .filter((provider) => provider.billingOptions.includes('subscription'))
      .map((provider) => provider.id),
  ])
  const configured = [
    ...providers,
    ...pendingProviders.filter(
      (pending) => !providers.some((known) => known.id === pending.id),
    ),
  ].filter((provider) => configuredIds.has(provider.id))
  const providerColor = harnessColors(configured.map((provider) => provider.id))
  const query = search.trim().toLocaleLowerCase()
  const candidates = [
    ...registeredProviders.map((provider) => ({
      provider: provider.id,
      label: provider.label,
      documentationUrl: null,
      apiUrl: null,
    })),
    ...(directoryQuery.data ?? []),
  ]
    .filter((entry) => !configuredIds.has(entry.provider))
    .map((entry) => ({
      ...entry,
      models:
        catalogs.find(
          (catalog) => catalog.provider === entry.provider && catalog.billing === 'api_key',
        )?.models ?? [],
      nameMatches: [entry.label, entry.provider].some((text) =>
        text.toLocaleLowerCase().includes(query),
      ),
    }))
    .filter(
      (entry) =>
        entry.nameMatches ||
        entry.models.some((model) =>
          [model.label, model.id].some((text) => text.toLocaleLowerCase().includes(query)),
        ),
    )
    .sort(
      (left, right) =>
        Number(right.nameMatches) - Number(left.nameMatches) ||
        left.label.localeCompare(right.label),
    )
  return (
    <div className="set-pane mcp-pane hrs-pane providers-pane">
      {adding && (
        <div id="provider-add-panel" className="druks-panel provider-add-panel">
          <div className="provider-add-head">
            <label htmlFor="provider-search">Add provider</label>
            <button
              type="button"
              className="druks-button"
              onClick={() => {
                onAddingChange(false)
                setSearch('')
              }}
            >
              Close
            </button>
          </div>
          <div className="druks-field druks-field--compact">
            <Search aria-hidden="true" />
            <input
              autoFocus
              id="provider-search"
              type="search"
              placeholder="Search providers or models"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
            />
          </div>
          <p className="provider-directory-note">
            Druks keeps this list of providers. Model names come from{' '}
            <a href="https://models.dev" target="_blank" rel="noopener noreferrer">
              Models.dev
            </a>
            .
          </p>
          <div className="provider-results" role="list" aria-label="Provider search results">
            {candidates.map((entry) => {
              const provider: Provider = providers.find(
                (registered) => registered.id === entry.provider,
              ) ?? {
                id: entry.provider,
                label: entry.label,
                billingOptions: ['api_key'],
                signIn: '',
              }
              const endpoint = providerWebUrl(entry.apiUrl)
              const documentation = providerWebUrl(entry.documentationUrl)
              return (
                <div className="provider-result" role="listitem" key={provider.id}>
                  <button
                    type="button"
                    className="provider-result-select"
                    onClick={() => {
                      setPendingProviders((current) => [...current, provider])
                      setManaging(provider.id)
                      onAddingChange(false)
                      setSearch('')
                    }}
                  >
                    <strong>{provider.label}</strong>
                    <code>{endpoint ? entry.apiUrl!.split('/')[2] : provider.id}</code>
                  </button>
                  {documentation && (
                    <a
                      href={documentation.href}
                      target="_blank"
                      rel="noopener noreferrer"
                      aria-label={`Documentation for ${provider.label}`}
                    >
                      Docs
                    </a>
                  )}
                </div>
              )
            })}
            {directoryQuery.isLoading && (
              <p className="provider-state" role="status">
                Reading the list of providers…
              </p>
            )}
            {directoryQuery.error instanceof Error && (
              <p className="mcp-error" role="alert">
                {directoryQuery.error.message}
              </p>
            )}
            {directoryQuery.isSuccess && candidates.length === 0 && (
              <p className="provider-state">No supported provider matches this search.</p>
            )}
          </div>
        </div>
      )}
      {loading && (
        <div className="provider-state" role="status">
          Loading providers…
        </div>
      )}
      {requestError && (
        <div className="mcp-error" role="alert">
          {requestError}{' '}
          <button className="druks-button" onClick={onRetry}>
            Try again
          </button>
        </div>
      )}
      <div className="hrs-list">
        {configured.map((provider) => {
          const subscription = subscriptions.find((row) => row.provider === provider.id) ?? null
          const credential = subscription?.providerEmail === null ? 'Setup token' : 'Subscription'
          const unavailableLabel = `${credential} ${subscription?.revokedAt ? 'disconnected' : 'expired'}`
          const apiKey = keys.find((row) => row.provider === provider.id) ?? null
          const usage = usageQuery.data?.providers.find((row) => row.id === provider.id)
          const weekly = usage?.weeks.find((week) => week.model === null)
          const lists = catalogs.filter((entry) => entry.provider === provider.id)
          const isDirectoryProvider = !registeredProviders.some(
            (entry) => entry.id === provider.id,
          )
          const directoryEntry = directoryQuery.data?.find(
            (entry) => entry.provider === provider.id,
          )
          return (
            <article
              key={provider.id}
              aria-label={provider.label}
              className="provider-section druks-panel"
              style={{ '--fam': providerColor[provider.id] } as CSSProperties}
            >
              <div className="provider-summary">
                <header className="hr-ident">
                  <span className="hr-ident-dot" aria-hidden="true" />
                  <div>
                    <h3 className="hr-name">{provider.label}</h3>
                    <p className="provider-account">
                      {subscription
                        ? (subscription.providerEmail ?? 'Setup token')
                        : apiKey
                          ? `API key …${apiKey.keyTail}`
                          : isAdmin
                            ? 'Setup incomplete'
                            : 'Not connected'}
                    </p>
                  </div>
                </header>
                <div className="provider-access">
                  {subscription && (
                    <SubscriptionStatus
                      connected={subscription.connected}
                      label={
                        subscription.connected
                          ? `${credential} connected`
                          : unavailableLabel
                      }
                    />
                  )}
                  {apiKey && <span>API key set</span>}
                </div>
                <div className="provider-summary-usage">
                  {(subscription || apiKey) && (
                    <>
                      {usage?.unlimited ? (
                        <p>Quota: unmetered</p>
                      ) : weekly ? (
                        <QuotaRow label="Weekly" metric={weekly} />
                      ) : (
                        <p>
                          {usageQuery.isPending
                            ? 'Loading quota…'
                            : subscription
                              ? 'Weekly quota unavailable'
                              : 'API key billing · quota unavailable'}
                        </p>
                      )}
                      {usage?.scrapedAt && (
                        <p className={usage.stale ? 'provider-stale' : ''}>
                          Usage {usage.stale ? 'stale · ' : ''}checked{' '}
                          <time
                            dateTime={usage.scrapedAt}
                            title={new Date(usage.scrapedAt).toLocaleString()}
                          >
                            {relTimeFromIso(usage.scrapedAt)}
                          </time>
                        </p>
                      )}
                      {(usage?.error || usageQuery.isError) && (
                        <p className="provider-stale">Usage refresh failed.</p>
                      )}
                    </>
                  )}
                </div>
                <button
                  className="druks-button"
                  aria-label={`${managing === provider.id ? 'Close' : 'Manage'} ${provider.label}`}
                  aria-expanded={managing === provider.id}
                  aria-controls={`provider-details-${provider.id}`}
                  onClick={() => setManaging(managing === provider.id ? null : provider.id)}
                >
                  {managing === provider.id ? 'Close' : 'Manage'}
                </button>
              </div>
              <div
                id={`provider-details-${provider.id}`}
                className="provider-details"
                hidden={managing !== provider.id}
              >
                {isDirectoryProvider && (
                  <div className="provider-source">
                    {directoryEntry ? (
                      <ProviderSource entry={directoryEntry} />
                    ) : (
                      <p className="provider-state" role="status">
                        {directoryQuery.isLoading
                          ? 'Loading provider details…'
                          : 'Provider details are unavailable.'}
                      </p>
                    )}
                  </div>
                )}
                <ProviderConnect
                  provider={provider}
                  directoryEntry={directoryEntry}
                  subscription={subscription}
                  apiKey={apiKey}
                  usage={usage ?? null}
                  keySpendToday={
                    todayQuery.data?.providers.find((row) => row.id === provider.id)
                      ?.keySpendUsd ?? null
                  }
                  isAdmin={isAdmin}
                />
                <div className="provider-catalog">
                  {lists.map((list) => (
                    <p key={list.billing}>
                      {lists.length > 1 && (list.billing === 'subscription' ? 'Your plan: ' : 'API key: ')}
                      {list.models.length} {list.models.length === 1 ? 'model' : 'models'} ·
                      Catalog fetched{' '}
                      <time
                        dateTime={list.fetchedAt}
                        title={new Date(list.fetchedAt).toLocaleString()}
                      >
                        {relTimeFromIso(list.fetchedAt)}
                      </time>
                    </p>
                  ))}
                  {lists.length === 0 && <p>Model catalog unavailable</p>}
                </div>
              </div>
            </article>
          )
        })}
      </div>
      {!loading && !requestError && configured.length === 0 && (
        <div className="druks-empty-state">
          <h3>No AI provider connected</h3>
          <p>
            {isAdmin
              ? 'Add one to make models available to agents.'
              : 'An admin can add one to make models available to agents.'}
          </p>
          {isAdmin && (
            <button type="button" className="druks-button druks-button--primary" onClick={() => onAddingChange(true)}>
              Add provider
            </button>
          )}
        </div>
      )}
      {isAdmin && configured.length > 0 && (
        <p className="provider-save-note">
          Save keys in Manage. Connection and removal actions take effect immediately.
        </p>
      )}
    </div>
  )
}

export function ProviderConnect({
  provider,
  directoryEntry,
  subscription,
  apiKey,
  usage = null,
  keySpendToday = null,
  isAdmin,
}: {
  provider: Provider
  directoryEntry?: ProviderDirectoryEntry
  subscription: ProviderSubscription | null
  apiKey: ProviderKey | null
  usage?: UsageProviderSummary | null
  keySpendToday?: number | null
  isAdmin: boolean
}) {
  const { absTime } = useFormatters()
  const queryClient = useQueryClient()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [key, setKey] = useState('')
  const [settings, setSettings] = useState<Record<string, string>>({})
  const [replacing, setReplacing] = useState(false)
  const [keyFormOpen, setKeyFormOpen] = useState(false)
  const [token, setToken] = useState('')
  const [tokenFormOpen, setTokenFormOpen] = useState(false)
  const [notice, setNotice] = useState('')

  const refresh = async () => {
    refreshInbox(queryClient)
    await queryClient.invalidateQueries({ queryKey: ['providerSubscriptions'] })
    await queryClient.invalidateQueries({ queryKey: ['providerCatalogs'] })
    await queryClient.invalidateQueries({ queryKey: ['usage'] })
    // A disconnect sets your chats back to the team.
    await queryClient.invalidateQueries({ queryKey: ['personalSettings'] })
  }
  const refreshKeys = async () => {
    await queryClient.invalidateQueries({ queryKey: ['providerKeys'] })
    await queryClient.invalidateQueries({ queryKey: ['providerCatalogs'] })
  }
  const flow = useProviderConnect(provider.id, async () => {
    await refresh()
  })
  const acceptsSubscription = provider.billingOptions.includes('subscription')
  const acceptsApiKey = provider.billingOptions.includes('api_key')
  const pastesToken = provider.signIn === 'token'

  const run = (action: () => Promise<unknown>, after: () => Promise<unknown>, done: string) => {
    setBusy(true)
    setError(null)
    setNotice('')
    void action()
      .then(after)
      .then(() => setNotice(done))
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setBusy(false))
  }

  const disconnect = () => {
    if (
      !window.confirm(
        `Disconnect the ${provider.label} ${hasToken ? 'setup token' : 'subscription'}? Agents billed to it will need another subscription.`,
      )
    )
      return
    run(() => api.disconnectProvider(provider.id), refresh, `${hasToken ? 'Setup token' : 'Subscription'} disconnected.`)
  }

  const removeKey = () => {
    if (
      !window.confirm(`Remove the ${provider.label} API key? Agents billed to it stop running.`)
    )
      return
    run(() => api.removeProviderKey(provider.id), refreshKeys, 'API key removed.')
  }

  const createKey = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    run(async () => {
      await api.createProviderKey(provider.id, key, settings)
      setKey('')
      setSettings({})
      setReplacing(false)
      setKeyFormOpen(false)
    }, refreshKeys, 'API key saved.')
  }

  const pasteToken = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    run(async () => {
      await api.signInWithToken(provider.id, token)
      setToken('')
      setTokenFormOpen(false)
    }, refresh, 'Setup token saved.')
  }

  // A setup token names no email.
  const hasToken = subscription?.providerEmail === null
  const login = hasToken ? null : subscription
  const setupToken = hasToken ? subscription : null
  const unavailableLabel = subscription?.revokedAt ? 'Disconnected' : 'Expired'
  const loginExpiresAt = login?.refreshTokenExpiresAt
  // The subscription stays connected until its next refresh fails.
  const loginExpired = loginExpiresAt ? secondsUntil(loginExpiresAt) <= 0 : false
  const status = subscription && (
    <SubscriptionStatus connected={subscription.connected} label={subscription.connected ? undefined : unavailableLabel} />
  )
  const disconnectButton = subscription && !subscription.revokedAt && (
    <button
      className="druks-button druks-button--danger"
      aria-label={`Disconnect ${provider.label} ${hasToken ? 'setup token' : 'subscription'}`}
      onClick={disconnect}
      disabled={busy || flow.busy}
    >
      Disconnect
    </button>
  )
  const revocation = subscription?.revokedAt && (
    <p className="provider-stale">
      Disconnected on{' '}
      <time dateTime={subscription.revokedAt}>
        {absTime(subscription.revokedAt)}
      </time>
      {' · '}Reason:{' '}
      {subscriptionReasons[subscription.revokedReason] ?? <code>{subscription.revokedReason}</code>}
    </p>
  )
  const showKeyForm = isAdmin && acceptsApiKey && (keyFormOpen || replacing)
  const settingNames = directoryEntry?.settings ?? []
  return (
    <div className="hr-connect">
      {acceptsSubscription && (!pastesToken || login) && (
        <section className="hr-block" aria-label={`${provider.label} subscription login`}>
          <div className="provider-method-head">
            <h4 className="hr-block-title">Subscription login</h4>
            {login && status}
            <div className="hr-conn-actions">
              {(!login?.connected || loginExpiresAt) && !pastesToken && !flow.challenge && (
                <button
                  className="druks-button druks-button--primary"
                  onClick={() => void flow.start()}
                  disabled={busy || flow.busy}
                >
                  {login ? 'Reconnect' : `Sign in with ${provider.label}`}
                </button>
              )}
              {login && disconnectButton}
            </div>
          </div>
          {login ? (
            <>
              <p className="provider-account">
                {usage?.planTier ? `${usage.planTier} · ` : ''}
                {login.providerEmail}
              </p>
              {revocation}
              {login.connected && loginExpiresAt && (
                <p className={loginExpired ? 'provider-stale' : 'provider-account'}>
                  {loginExpired ? 'Login expired' : 'Login expires'}{' '}
                  <time dateTime={loginExpiresAt}>{absTime(loginExpiresAt)}</time>.
                  {!pastesToken && (loginExpired ? ' Reconnect now.' : ' Reconnect before then.')}
                </p>
              )}
              {login.lastRefreshedAt && (
                <p className="provider-account">
                  Last refreshed{' '}
                  <time dateTime={login.lastRefreshedAt}>
                    {absTime(login.lastRefreshedAt)}
                  </time>
                </p>
              )}
              {usage?.fiveHour && !usage.unlimited && (
                <div className="provider-quotas">
                  <QuotaRow label="5-hour" metric={usage.fiveHour} />
                </div>
              )}
            </>
          ) : (
            <p className="provider-account">Not connected</p>
          )}
          <ConnectSteps flow={flow} />
        </section>
      )}
      {acceptsSubscription && (pastesToken || setupToken) && (
        <section className="hr-block" aria-label={`${provider.label} setup token`}>
          <div className="provider-method-head">
            <h4 className="hr-block-title">Setup token</h4>
            {setupToken && status}
            <div className="hr-conn-actions">
              {pastesToken && !setupToken?.connected && !tokenFormOpen && (
                <button
                  className="druks-button druks-button--primary"
                  type="button"
                  onClick={() => setTokenFormOpen(true)}
                  disabled={busy}
                >
                  Paste setup token
                </button>
              )}
              {setupToken && disconnectButton}
            </div>
          </div>
          {setupToken && revocation}
          {setupToken?.expiresAt && !setupToken.revokedAt && (
            <p className={setupToken.connected ? 'provider-account' : 'provider-stale'}>
              {setupToken.connected ? 'Token expires' : 'Token expired'}{' '}
              <time dateTime={setupToken.expiresAt}>{absTime(setupToken.expiresAt)}</time>.
            </p>
          )}
          {pastesToken && !setupToken?.connected && (
            <p className="provider-account">
              Run <code>claude setup-token</code>, and paste the token that it prints.
              {login?.connected && ' It replaces the login above.'}
            </p>
          )}
          {tokenFormOpen && (
            <form
              className="provider-key-form"
              aria-label={`${provider.label} setup token`}
              onSubmit={pasteToken}
            >
              <input
                aria-label="Setup token"
                autoComplete="off"
                className="hr-conn-input"
                disabled={busy}
                onChange={(event) => setToken(event.target.value)}
                placeholder="Paste setup token"
                spellCheck={false}
                type="password"
                value={token}
              />
              <button className="hr-conn-btn druks-button" disabled={busy || !token.trim()} type="submit">
                {busy ? 'Saving…' : 'Save'}
              </button>
              <button
                className="druks-button"
                type="button"
                onClick={() => {
                  setToken('')
                  setTokenFormOpen(false)
                }}
              >
                Cancel
              </button>
            </form>
          )}
        </section>
      )}
      {acceptsApiKey && (
        <section className="hr-block" aria-label={`${provider.label} API key`}>
          <div className="provider-method-head">
            <h4 className="hr-block-title">API key</h4>
            {isAdmin && !apiKey?.managed && <div className="hr-conn-actions">
              {apiKey ? (
                <>
                  <button
                    className="druks-button"
                    onClick={() => {
                      setSettings(apiKey.settings)
                      setReplacing((value) => !value)
                    }}
                    disabled={busy}
                  >
                    {replacing ? 'Keep' : 'Replace'}
                  </button>
                  <button
                    className="druks-button druks-button--danger"
                    aria-label={`Remove ${provider.label} API key`}
                    onClick={removeKey}
                    disabled={busy}
                  >
                    Remove
                  </button>
                </>
              ) : (
                !showKeyForm && (
                  <button
                    className="druks-button"
                    type="button"
                    aria-label="Add API key"
                    onClick={() => setKeyFormOpen(true)}
                  >
                    Add key
                  </button>
                )
              )}
            </div>}
          </div>
          {apiKey ? (
            <div className="provider-key-details">
              <code>…{apiKey.keyTail}</code>
              {Object.entries(apiKey.settings).map(([name, value]) => (
                <code key={name}>
                  {name}={value}
                </code>
              ))}
              <span>
                {apiKey.updatedBy ? `set by ${apiKey.updatedBy.username}` : 'Managed by configuration'}
                {' · '}
                {relTimeFromIso(apiKey.updatedAt)}
                {keySpendToday !== null && ` · ${money(keySpendToday)} today`}
              </span>
            </div>
          ) : (
            !showKeyForm && <p className="provider-account">Not configured</p>
          )}
          {showKeyForm && (
            <form
              className="provider-key-form"
              aria-label={`${provider.label} API key`}
              onSubmit={createKey}
            >
              <input
                aria-label="API key"
                autoComplete="off"
                className="hr-conn-input"
                disabled={busy || flow.busy}
                onChange={(event) => setKey(event.target.value)}
                placeholder="Paste API key"
                spellCheck={false}
                type="password"
                value={key}
              />
              {settingNames.map((name) => (
                <input
                  key={name}
                  aria-label={name}
                  autoComplete="off"
                  className="hr-conn-input"
                  disabled={busy || flow.busy}
                  onChange={(event) =>
                    setSettings((current) => ({ ...current, [name]: event.target.value }))
                  }
                  placeholder={name}
                  spellCheck={false}
                  value={settings[name] ?? ''}
                />
              ))}
              <button
                className="hr-conn-btn druks-button"
                disabled={
                  busy ||
                  flow.busy ||
                  !key.trim() ||
                  settingNames.some((name) => !settings[name]?.trim())
                }
                type="submit"
              >
                {busy ? 'Saving…' : 'Save'}
              </button>
              {!apiKey && (
                <button
                  className="druks-button"
                  type="button"
                  onClick={() => {
                    setKey('')
                    setSettings({})
                    setKeyFormOpen(false)
                  }}
                >
                  Cancel
                </button>
              )}
            </form>
          )}
        </section>
      )}
      {(error ?? flow.error) && (
        <div className="hr-conn-error" role="alert">
          {error ?? flow.error}
        </div>
      )}
      {busy && <p role="status">Saving…</p>}
      {notice && <p role="status">{notice}</p>}
    </div>
  )
}

function QuotaRow({ label, metric }: { label: string; metric: UsageMetric }) {
  useTicker(Boolean(metric.resetsAt))
  if (metric.percentLeft === null)
    return <p className="provider-state">{label} quota unavailable</p>
  const resets = metric.resetsAt
  const minutes = resets ? Math.max(0, Math.ceil(secondsUntil(resets) / 60)) : 0
  const remaining =
    minutes >= 1440
      ? `${Math.ceil(minutes / 1440)}d`
      : minutes >= 60
        ? `${Math.floor(minutes / 60)}h${minutes % 60 ? ` ${minutes % 60}m` : ''}`
        : `${minutes}m`
  return (
    <div className="hr-quota">
      <span className="hr-quota-label">{label}</span>
      <Bar pctLeft={metric.percentLeft} />
      <span
        className="hr-quota-pct mono"
        aria-label={`${metric.percentLeft}% remaining`}
        title="Remaining"
      >
        {metric.percentLeft}% left
      </span>
      {resets && (
        <time
          className="hr-quota-reset"
          dateTime={resets}
          title={new Date(resets).toLocaleString()}
        >
          {minutes > 0 ? `Resets in ${remaining}` : 'Reset due'}
        </time>
      )}
    </div>
  )
}

function providerWebUrl(value: string | null): URL | null {
  if (!value) return null
  try {
    const url = new URL(value)
    return url.protocol === 'https:' && !url.username && !url.password ? url : null
  } catch {
    return null
  }
}

function ProviderSource({ entry }: { entry: ProviderDirectoryEntry }) {
  const endpoint = providerWebUrl(entry.apiUrl)
  const documentation = providerWebUrl(entry.documentationUrl)
  return (
    <>
      <div>
        Models from{' '}
        <a href="https://models.dev" target="_blank" rel="noopener noreferrer">
          Models.dev
        </a>
        {' · '}
        {documentation ? (
          <a href={documentation.href} target="_blank" rel="noopener noreferrer">
            Documentation · {documentation.host}
          </a>
        ) : (
          'Documentation unavailable'
        )}
      </div>
      <div>Listed API endpoint: {endpoint ? <code>{entry.apiUrl}</code> : 'Unavailable'}</div>
    </>
  )
}

export function SkillsPane() {
  const queryClient = useQueryClient()
  const collectionsQuery = useQuery({
    queryKey: ['skills'],
    queryFn: () => api.skillCollections(),
  })
  const [repo, setRepo] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const collections = collectionsQuery.data ?? []

  const refresh = () => queryClient.invalidateQueries({ queryKey: ['skills'] })

  async function install() {
    const repository = repo.trim()
    if (!repository) return
    setBusy(true)
    setError(null)
    try {
      await api.installSkillCollection(repository)
      setRepo('')
      await refresh()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  async function remove(id: string) {
    setBusy(true)
    setError(null)
    try {
      await api.removeSkillCollection(id)
      await refresh()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  async function upload(files: File[], collectionId?: string) {
    const sent = getSkillFolderFiles(files)
    if (!sent.length) {
      setError('This folder has no SKILL.md.')
      return
    }
    setBusy(true)
    setError(null)
    try {
      await (collectionId
        ? api.uploadSkillFolderAgain(collectionId, sent)
        : api.uploadSkillFolder(sent))
      await refresh()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  async function sync(id: string) {
    setBusy(true)
    setError(null)
    try {
      await api.syncSkillCollection(id)
      await refresh()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  async function toggle(collectionId: string, name: string, enabled: boolean) {
    setBusy(true)
    setError(null)
    try {
      await api.setSkillEnabled(collectionId, name, enabled)
      await refresh()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const fieldId = useId()

  return (
    <div className="set-pane mcp-pane skills-pane">
      {collectionsQuery.isPending && <p role="status">Loading skill collections…</p>}
      {collectionsQuery.isError && (
        <p className="mcp-error" role="alert">
          Could not load skill collections.{' '}
          <button className="druks-button" onClick={() => void collectionsQuery.refetch()}>
            Try again
          </button>
        </p>
      )}
      <header className="mcp-pane-head">
        <p className="mcp-pane-sub">
          Import skill collections from GitHub, GitLab.com or Forgejo, or upload a folder. Enabled skills
          are available to agents in every sandbox.
        </p>
      </header>

      {error && (
        <div className="mcp-error" role="alert">
          {error}
        </div>
      )}

      <section className="mcp-section">
        <h3 className="mcp-h">
          Collections <span className="gl-count">{collections.length}</span>
        </h3>
        {collectionsQuery.isSuccess && collections.length === 0 && (
          <p className="mcp-help">No collections yet. Import one below.</p>
        )}
        {collections.length > 0 && (
          <div className="skill-cols">
            {collections.map((collection: SkillCollection) => (
              <CollectionCard
                key={collection.id}
                collection={collection}
                busy={busy}
                onSync={sync}
                onUploadAgain={(id, files) => upload(files, id)}
                onRemove={remove}
                onToggle={toggle}
              />
            ))}
          </div>
        )}
      </section>

      <section className="mcp-section">
        <h3 className="mcp-h">Add a collection</h3>
        <p className="mcp-help">
          A repository on GitHub, GitLab.com or Forgejo, or a folder, that druks scans for skills. Removing
          a collection removes its skills.
        </p>
        <div className="mcp-field">
          <label className="mcp-label" htmlFor={`${fieldId}-repo`}>
            Repository URL
          </label>
          <div className="skill-add">
            <TextInput
              id={`${fieldId}-repo`}
              type="url"
              placeholder="git.example.com/org/repo"
              value={repo}
              onChange={(e) => setRepo(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') void install()
              }}
              autoComplete="off"
              data-1p-ignore=""
              data-lpignore="true"
              disabled={busy}
            />
            <button
              className="druks-button druks-button--primary"
              disabled={busy || !repo.trim()}
              aria-busy={busy}
              onClick={() => void install()}
            >
              {busy ? 'Importing…' : 'Import collection'}
            </button>
          </div>
        </div>
        <div className="mcp-field">
          <p className="mcp-help">
            Or upload a folder from your computer. Druks sends only the folders that hold a
            SKILL.md, up to 25 MB.
          </p>
          <div>
            <FolderButton label="Upload a folder" busy={busy} onPick={(files) => upload(files)} />
          </div>
        </div>
      </section>
    </div>
  )
}

// The files of each folder that holds a SKILL.md, with everything under it. The rest
// of the picked folder, such as its .git, stays on the computer.
function getSkillFolderFiles(files: readonly File[]): File[] {
  const roots = files
    .map((file) => file.webkitRelativePath)
    .filter((path) => path.endsWith('/SKILL.md'))
    .map((path) => path.slice(0, -'SKILL.md'.length))
  return files.filter((file) => roots.some((root) => file.webkitRelativePath.startsWith(root)))
}

function FolderButton({
  label,
  busy,
  onPick,
}: {
  label: string
  busy: boolean
  onPick: (files: File[]) => Promise<void>
}) {
  const picker = useRef<HTMLInputElement>(null)
  return (
    <>
      <input
        ref={picker}
        hidden
        type="file"
        aria-label={label}
        // React has no prop for the folder picker, so it goes as a plain attribute.
        {...{ webkitdirectory: '' }}
        onChange={(event) => {
          const files = Array.from(event.target.files ?? [])
          // Picking the same folder again must fire a change too.
          event.target.value = ''
          if (files.length) void onPick(files)
        }}
      />
      <button className="druks-button" disabled={busy} onClick={() => picker.current?.click()}>
        {label}
      </button>
    </>
  )
}

function CollectionCard({
  collection,
  busy,
  onSync,
  onUploadAgain,
  onRemove,
  onToggle,
}: {
  collection: SkillCollection
  busy: boolean
  onSync: (id: string) => Promise<void>
  onUploadAgain: (id: string, files: File[]) => Promise<void>
  onRemove: (id: string) => Promise<void>
  onToggle: (collectionId: string, name: string, enabled: boolean) => Promise<void>
}) {
  const [open, setOpen] = useState(false)
  const switchId = useId()
  const count = collection.skills.length

  const remove = () => {
    const skills = `${count} skill${count === 1 ? '' : 's'}`
    if (!window.confirm(`Remove ${collection.name} and its ${skills}?`)) return
    void onRemove(collection.id)
  }

  return (
    <div className="druks-panel skill-col">
      <div className="skill-col-head">
        <button
          type="button"
          className="sc-toggle"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
        >
          <span className="chev" aria-hidden="true" />
          <span className="sc-id">
            <span className="sc-repo">{collection.name}</span>
            <span className="sc-meta">
              {count} skill{count === 1 ? '' : 's'} ·{' '}
              {collection.isUpload ? 'Uploaded folder' : collection.source} ·{' '}
              {collection.isUpload ? 'uploaded' : 'synced'}{' '}
              {relTimeFromIso(collection.updatedAt)}
            </span>
          </span>
        </button>
        <span className="sc-actions">
          {collection.isUpload ? (
            <FolderButton
              label="Upload again"
              busy={busy}
              onPick={(files) => onUploadAgain(collection.id, files)}
            />
          ) : (
            <button
              className="druks-button"
              onClick={() => void onSync(collection.id)}
              disabled={busy}
              title="Sync the collection from its repository"
            >
              Sync now
            </button>
          )}
          <button
            className="druks-button druks-button--danger"
            onClick={remove}
            disabled={busy}
            title="Remove the collection and its skills"
          >
            Remove
          </button>
        </span>
      </div>
      {open && (
        <div className="sc-skills">
          {collection.skills.length === 0 && (
            <p className="mcp-help sc-empty">No skills in this collection.</p>
          )}
          {collection.skills.map((skill) => (
            <div key={skill.name} className={'skill-row' + (skill.enabled ? '' : ' is-off')}>
              <span className="sk-name" title={skill.name}>
                {skill.name}
              </span>
              <span className="sk-desc" title={skill.description}>
                {skill.description}
              </span>
              <span className="sk-enable">
                <Switch
                  id={`${switchId}-${skill.name}`}
                  on={skill.enabled}
                  onClick={() => void onToggle(collection.id, skill.name, !skill.enabled)}
                  disabled={busy}
                  label={`Enabled: ${skill.name} skill`}
                />
                <label htmlFor={`${switchId}-${skill.name}`}>Enabled</label>
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

export function AgentAccessPane() {
  const tokenNameId = useId()
  const queryClient = useQueryClient()
  const patsQuery = useQuery({ queryKey: ['pats'], queryFn: () => api.pats() })
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // The mint answers only the plaintext; the name is the one the operator just
  // typed, held here alongside it for the copy-once banner.
  const [minted, setMinted] = useState<{ name: string; token: string } | null>(null)
  const [copied, setCopied] = useState(false)
  const pats = patsQuery.data ?? []

  const refresh = () => queryClient.invalidateQueries({ queryKey: ['pats'] })

  async function mint() {
    const value = name.trim()
    // No second mint while a secret is on screen — "done" acknowledges it first.
    if (!value || minted) return
    setBusy(true)
    setError(null)
    try {
      const created = await api.createPat(value)
      setMinted({ name: value, token: created.token })
      setCopied(false)
      setName('')
      await refresh()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  async function revoke(pat: Pat) {
    if (!window.confirm(`Revoke ${pat.name}? Agents using it lose access immediately.`)) return
    setBusy(true)
    setError(null)
    try {
      await api.revokePat(pat.id)
      await refresh()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  async function copy() {
    if (!minted) return
    try {
      await navigator.clipboard.writeText(minted.token)
      setCopied(true)
    } catch {
      // Clipboard denied — the token stays on screen to copy by hand.
    }
  }

  return (
    <div className="set-pane">
      {patsQuery.isPending && <p role="status">Loading API tokens…</p>}
      {patsQuery.isError && (
        <p className="mcp-error" role="alert">
          Could not load API tokens.{' '}
          <button className="druks-button" onClick={() => void patsQuery.refetch()}>
            Try again
          </button>
        </p>
      )}
      <div className="set-pane-head">
        <div className="set-pane-sub">
          Give an agent, script, or CLI a token to call druks as you — same account and
          permissions, no browser needed. Revoke it any time to cut access instantly.
        </div>
      </div>
      {pats.length > 0 && (
        <div className="set-group">
          <div className="set-group-label">
            tokens<span className="gl-count">{pats.length}</span>
          </div>
          <div className="mcp-servers">
            {pats.map((pat) => (
              <PatRow key={pat.id} pat={pat} busy={busy} onRevoke={revoke} />
            ))}
          </div>
        </div>
      )}
      {patsQuery.isSuccess && pats.length === 0 && <p className="mcp-help">No API tokens.</p>}

      <div className="set-group">
        <label className="set-group-label" htmlFor={tokenNameId}>
          Token name
        </label>
        <div className="skill-add">
          <TextInput
            id={tokenNameId}
            placeholder="What will hold it?  e.g. claude on my laptop"
            value={name}
            onChange={(e) => setName(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') void mint()
            }}
            autoComplete="off"
            data-1p-ignore=""
            data-lpignore="true"
            disabled={busy}
          />
          <button
            className="druks-button druks-button--primary"
            disabled={busy || !!minted || !name.trim()}
            onClick={() => void mint()}
          >
            {busy ? 'minting…' : 'mint'}
          </button>
        </div>
        {error && <div className="set-skill-error">{error}</div>}
      </div>
      {minted && (
        <div className="set-group">
          <div className="set-group-label">{minted.name} — copy it now</div>
          <div className="skill-add">
            <TextInput
              readOnly
              value={minted.token}
              onFocus={(e) => e.currentTarget.select()}
              aria-label="personal access token"
              data-1p-ignore=""
              data-lpignore="true"
            />
            <button className="druks-button druks-button--primary" onClick={() => void copy()}>
              {copied ? 'copied' : 'copy'}
            </button>
            <button className="druks-button" onClick={() => setMinted(null)}>
              done
            </button>
          </div>
          <div className="set-field-help">
            Send it as <b>Authorization: Bearer &lt;token&gt;</b>. This is the only time druks
            shows it — a hash is stored, not the token.
          </div>
        </div>
      )}
    </div>
  )
}

function PatRow({
  pat,
  busy,
  onRevoke,
}: {
  pat: Pat
  busy: boolean
  onRevoke: (pat: Pat) => Promise<void>
}) {
  const active = pat.status === 'active'
  return (
    <div className={'druks-panel mcp-row' + (active ? '' : ' is-off')}>
      <div className="mcp-id">
        <span className="mcp-name">{pat.name}</span>
        <span className="mcp-url">
          {pat.prefix}… · expires {new Date(pat.expiresAt).toLocaleDateString()}
        </span>
      </div>
      <span className="mcp-tok">
        last used {pat.lastUsedAt ? new Date(pat.lastUsedAt).toLocaleString() : 'never'}
      </span>
      <span className={'hr-chip ' + (active ? 'hr-chip-on' : 'hr-chip-off')}>{pat.status}</span>
      {pat.status !== 'revoked' && (
        <button
          className="druks-button druks-button--danger"
          onClick={() => void onRevoke(pat)}
          disabled={busy}
          title="revoke token"
        >
          Revoke
        </button>
      )}
    </div>
  )
}

export function AppPane({
  app,
  liveChoices,
  section,
  edits,
  fieldErrors,
  harnessByName,
  defaults,
  catalog,
  allowedEfforts,
  onAgentHarness,
  onAgentModel,
  onAgentBilling,
  onAgentEffort,
  onAgentTimeout,
  onAddProvider,
  onWorkflowField,
  onAppSetting,
  busy,
}: {
  app: AppSettings
  liveChoices: AppSettingChoices
  section: string
  edits: UpdateAppsSettingsRequest
  fieldErrors: Record<string, string>
  harnessByName: Record<string, Harness>
  defaults: Defaults | null
  catalog: Catalog
  allowedEfforts: string[]
  onAgentHarness: (name: string, harness: string | null) => void
  onAgentModel: (name: string, model: string | null) => void
  onAgentBilling: (name: string, billing: Billing | null) => void
  onAgentEffort: (name: string, effort: string | null) => void
  onAgentTimeout: (name: string, timeout: number | null) => void
  onAddProvider: () => void
  onWorkflowField: (kind: string, field: string, value: unknown) => void
  onAppSetting: (app: string, field: string, value: unknown) => void
  busy: boolean
}) {
  const optionFields = [
    ...app.workflows.flatMap((workflow) =>
      workflow.fields.map((field) => ({
        scope: 'workflow' as const,
        kind: workflow.kind,
        field,
      })),
    ),
    ...app.settings.map((field) => ({
      scope: 'app' as const,
      kind: app.name,
      field: withLiveChoices(field, liveChoices[field.name], edits.appSettings?.[app.name]?.[field.name]),
    })),
  ]
  const optionEdit = (option: (typeof optionFields)[number]) =>
    (option.scope === 'workflow' ? edits.workflowSettings : edits.appSettings)?.[option.kind]?.[
      option.field.name
    ]
  const optionValue = (option: (typeof optionFields)[number]) => {
    const edit = optionEdit(option)
    return edit !== undefined ? edit : option.field.value
  }
  const isOptionVisible = (option: (typeof optionFields)[number]) => {
    const fields = optionFields
      .filter(({ scope, kind }) => scope === option.scope && kind === option.kind)
      .map(({ field }) => field)
    const changes = (option.scope === 'workflow' ? edits.workflowSettings : edits.appSettings)?.[
      option.kind
    ]
    return isFieldVisible(option.field, fields, changes)
  }
  const visibleOptions = optionFields.filter(isOptionVisible)
  const sectionLabels = [
    '',
    ...new Set(visibleOptions.map(({ field }) => field.section).filter((label) => label !== '')),
  ]
  const visibleAppFields = new Set(
    visibleOptions.filter(({ scope }) => scope === 'app').map(({ field }) => field.name),
  )
  const hiddenFieldErrors = optionFields.filter(
    ({ scope, field }) =>
      scope === 'app' && fieldErrors[field.name] && !visibleAppFields.has(field.name),
  )
  const setOption = (option: (typeof optionFields)[number], value: unknown) =>
    option.scope === 'workflow'
      ? onWorkflowField(option.kind, option.field.name, value)
      : onAppSetting(option.kind, option.field.name, value)
  // Clearing a secret's box leaves its stored value unchanged.
  const setTypedOption = (option: (typeof optionFields)[number], next: string) => {
    if (option.field.type === 'secret') return setOption(option, next || undefined)
    if (option.field.type !== 'int') return setOption(option, next)
    setOption(option, next.trim() && Number.isInteger(Number(next)) ? Number(next) : next)
  }
  return (
    <div className="set-pane">
      {section === 'options' && optionFields.length > 0 && (
        <div className="set-group">
          <div className="set-group-label">{appLabel(app.name)} options</div>
          {sectionLabels
            .map((sectionLabel) => ({
              sectionLabel,
              sectionFields: visibleOptions.filter(({ field }) => field.section === sectionLabel),
            }))
            .filter(({ sectionFields }) => sectionFields.length > 0)
            .map(({ sectionLabel, sectionFields }) => {
              const boolFields = sectionFields.filter((option) => option.field.type === 'bool')
              const otherFields = sectionFields.filter((option) => option.field.type !== 'bool')
              return (
                <Fragment key={sectionLabel}>
                  {sectionLabel && <div className="set-group-label">{sectionLabel}</div>}
                  {boolFields.length > 0 && (
                    <div className="set-app-toggles">
                      {boolFields.map((option) => {
                        const on = Boolean(optionValue(option))
                        const fieldError =
                          option.scope === 'app' ? fieldErrors[option.field.name] : undefined
                        return (
                          <div
                            key={option.scope + '.' + option.kind + '.' + option.field.name}
                            className="set-app-toggle"
                            data-setting={`${option.scope}.${option.kind}.${option.field.name}`}
                          >
                            <div className="mt-text">
                              <span className="mt-name">{option.field.label}</span>
                              {option.field.help && (
                                <span className="mt-desc">{option.field.help}</span>
                              )}
                              {fieldError && <span className="set-field-error">{fieldError}</span>}
                            </div>
                            <Switch
                              on={on}
                              onClick={() => setOption(option, !on)}
                              disabled={busy}
                              label={option.field.label}
                            />
                          </div>
                        )
                      })}
                    </div>
                  )}
                  {otherFields.length > 0 && (
                    <div className="set-field-row">
                      {otherFields.map((option) => {
                        const override = optionEdit(option)
                        const currentValue = optionValue(option)
                        const fieldError =
                          option.scope === 'app' ? fieldErrors[option.field.name] : undefined
                        const secret = option.field.type === 'secret'
                        return (
                          <SettingField
                            key={option.scope + '.' + option.kind + '.' + option.field.name}
                            setting={`${option.scope}.${option.kind}.${option.field.name}`}
                            label={option.field.label}
                            help={option.field.managed ? 'Managed by configuration' : option.field.help}
                            type={option.field.type}
                            choices={option.field.choices}
                            choiceDetails={option.field.choiceDetails}
                            multiline={option.field.multiline}
                            secretSet={option.field.secretSet}
                            // A secret's stored value never reaches the client, so its
                            // box shows the pending edit only; every other kind shows
                            // the resolved value.
                            value={secret ? String(override ?? '') : String(currentValue ?? '')}
                            onChange={(next) => setTypedOption(option, next)}
                            error={fieldError}
                            disabled={busy || option.field.managed}
                          />
                        )
                      })}
                    </div>
                  )}
                </Fragment>
              )
            })}
          {hiddenFieldErrors.map(({ field }) => (
            <div key={field.name} className="set-field-error">
              {field.label}: {fieldErrors[field.name]}
            </div>
          ))}
        </div>
      )}

      {['instructions', 'bots'].includes(section) && defaults && (
        <div className="set-group">
          <div className="set-group-label">{section}</div>
          <AgentRecords
            agents={app.instructions.filter((agent) => section === 'bots' ? agent.name === app.bot : agent.name !== app.bot)}
            edits={edits}
            harnessByName={harnessByName}
            defaults={defaults}
            catalog={catalog}
            allowedEfforts={allowedEfforts}
            onAgentHarness={onAgentHarness}
            onAgentModel={onAgentModel}
            onAgentBilling={onAgentBilling}
            onAgentEffort={onAgentEffort}
            onAgentTimeout={onAgentTimeout}
            onAddProvider={onAddProvider}
            busy={busy}
          />
        </div>
      )}
    </div>
  )
}

function AgentRecords({
  agents,
  edits,
  harnessByName,
  defaults,
  catalog,
  allowedEfforts,
  onAgentHarness,
  onAgentModel,
  onAgentBilling,
  onAgentEffort,
  onAgentTimeout,
  onAddProvider,
  busy,
}: {
  agents: InstructionSetting[]
  edits: UpdateAppsSettingsRequest
  harnessByName: Record<string, Harness>
  defaults: Defaults
  catalog: Catalog
  allowedEfforts: string[]
  onAgentHarness: (name: string, harness: string | null) => void
  onAgentModel: (name: string, model: string | null) => void
  onAgentBilling: (name: string, billing: Billing | null) => void
  onAgentEffort: (name: string, effort: string | null) => void
  onAgentTimeout: (name: string, timeout: number | null) => void
  onAddProvider: () => void
  busy: boolean
}) {
  const harnesses = Object.values(harnessByName)
  const override = <T,>(
    pending: Record<string, T | null> | undefined,
    name: string,
    saved: T | null,
  ) => (pending && name in pending ? (pending[name] ?? null) : saved)
  return (
    <div className="agent-records">
      {agents.map((agent) => {
        const harnessOverride = override(
          edits.instructionHarnesses,
          agent.name,
          agent.harnessSource === 'override' ? agent.harness : null,
        )
        const harness = harnessOverride ?? defaults.defaultHarness
        const modelOverride = override(
          edits.instructionModels,
          agent.name,
          agent.source === 'override' ? agent.model : null,
        )
        const model = modelOverride ?? defaults.defaultModel
        const locked = keyOnly(harnessByName[harness])
        const billingOverride = override(
          edits.instructionBillings,
          agent.name,
          agent.billingSource === 'override' ? agent.billing : null,
        )
        const billing: Billing = locked ? 'api_key' : (billingOverride ?? defaults.defaultBilling)
        const effortOverride = override(
          edits.instructionEfforts,
          agent.name,
          agent.effortSource === 'override' ? agent.effort : null,
        )
        const effort = effortOverride ?? defaults.defaultEffort
        const timeoutOverride = override(
          edits.instructionTimeouts,
          agent.name,
          agent.timeoutSource === 'override' ? agent.timeout : null,
        )
        const timeout =
          timeoutOverride ??
          (agent.timeoutSource === 'declared' ? agent.timeout : defaults.defaultTimeout)
        const timeoutInherit =
          agent.timeoutSource === 'declared'
            ? 'declared · ' + agent.timeout + 's'
            : 'default · ' + defaults.defaultTimeout + 's'
        const pickHarness = (value: CellValue) => {
          const name = (value as string | null) ?? null
          const nextHarness = name ?? defaults.defaultHarness
          const nextBilling = keyOnly(harnessByName[nextHarness]) ? 'api_key' : billing
          onAgentHarness(agent.name, name)
          if (nextBilling !== billing) onAgentBilling(agent.name, nextBilling)
          const choices = catalog.modelsOf(nextHarness, nextBilling)
          if (!choices.some((choice) => choice.id === model && choice.enabled)) {
            const first = choices.find((choice) => choice.enabled)
            if (first) onAgentModel(agent.name, first.id)
          }
        }
        const pickBilling = (value: CellValue) => {
          const nextBilling = ((value as Billing | null) ?? defaults.defaultBilling) as Billing
          onAgentBilling(agent.name, (value as Billing | null) ?? null)
          const choices = catalog.modelsOf(harness, nextBilling)
          if (!choices.some((choice) => choice.id === model && choice.enabled)) {
            const first = choices.find((choice) => choice.enabled)
            if (first) onAgentModel(agent.name, first.id)
          }
        }
        const shared = {
          agentLabel: agent.label,
          harness,
          billing,
          harnesses,
          catalog,
          allowedEfforts,
          onAddProvider,
          disabled: busy,
        }
        return (
          <section key={agent.name} className="agent-record" aria-label={agent.label}>
            <header className="agent-identity">
              <h3>{agent.label}</h3>
              <p>{agent.description}</p>
            </header>
            <div className="agent-field agent-field-harness" role="group" aria-label="Harness" data-setting={`agent.${agent.name}.${SETTINGS_FIELDS.harness.field}`}>
              <span className="agent-field-label">Harness</span>
              <InheritCell
                kind="harness"
                value={harnessOverride}
                resolvedLabel={harness}
                inheritLabel={'default · ' + defaults.defaultHarness}
                onPick={pickHarness}
                {...shared}
              />
            </div>
            <div className="agent-field agent-field-model" role="group" aria-label="Model" data-setting={`agent.${agent.name}.${SETTINGS_FIELDS.model.field}`}>
              <span className="agent-field-label">Model</span>
              <InheritCell
                kind="model"
                value={modelOverride}
                resolvedLabel={model}
                inheritLabel={'default · ' + defaults.defaultModel}
                onPick={(value) => onAgentModel(agent.name, (value as string | null) ?? null)}
                {...shared}
              />
            </div>
            <div className="agent-field agent-field-billing" role="group" aria-label="Billing" data-setting={`agent.${agent.name}.${SETTINGS_FIELDS.billing.field}`}>
              <span className="agent-field-label">Billing</span>
              <InheritCell
                kind="billing"
                value={locked ? null : billingOverride}
                resolvedLabel={billingLabel(billing)}
                inheritLabel={'default · ' + billingLabel(defaults.defaultBilling)}
                onPick={pickBilling}
                {...shared}
                disabled={busy || locked}
                fixed={locked}
              />
              {locked && <span className="agent-field-help">This harness uses API keys only.</span>}
            </div>
            <div className="agent-field agent-field-effort" role="group" aria-label="Effort" data-setting={`agent.${agent.name}.${SETTINGS_FIELDS.effort.field}`}>
              <span className="agent-field-label">Effort</span>
              <InheritCell
                kind="effort"
                value={effortOverride}
                resolvedLabel={effort}
                inheritLabel={'default · ' + defaults.defaultEffort}
                onPick={(value) => onAgentEffort(agent.name, (value as string | null) ?? null)}
                {...shared}
              />
            </div>
            <div className="agent-field agent-field-timeout" role="group" aria-label="Timeout" data-setting={`agent.${agent.name}.${SETTINGS_FIELDS.timeout.field}`}>
              <span className="agent-field-label">Timeout</span>
              <InheritCell
                kind="timeout"
                value={timeoutOverride}
                resolvedLabel={timeout + 's'}
                inheritLabel={timeoutInherit}
                onPick={(value) => onAgentTimeout(agent.name, (value as number | null) ?? null)}
                {...shared}
              />
            </div>
          </section>
        )
      })}
    </div>
  )
}
