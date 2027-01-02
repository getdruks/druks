import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'

import { App } from '../App'
import { api } from '../api/client'
import { UserPreferencesProvider } from '../lib/preferences'
import { acme } from '../test/connections'
import { AuthedApp } from './AuthedApp'
import { SETTINGS_FIELDS } from './settings'
import type {
  InstructionSetting,
  AccountRole,
  AppSettingChoices,
  PersonalSettings,
  AppsSettingsResponse,
  UpdateAppsSettingsRequest,
  WorkflowMapPart,
} from '../api/types'

vi.mock('../apps', () => ({}))
vi.mock('../pages/EventsPage', () => ({
  EventsPage: () => (
    <>
      <h1>Current work</h1>
      <input aria-label="Work draft" defaultValue="original" />
    </>
  ),
}))

const harnesses = [
  { name: 'claude', provider: 'anthropic', billingOptions: ['api_key', 'subscription'], hasDirectoryProviders: false, hasChat: true },
  { name: 'codex', provider: 'openai', billingOptions: ['api_key', 'subscription'], hasDirectoryProviders: false, hasChat: true },
  { name: 'opencode', provider: null, billingOptions: ['api_key'], hasDirectoryProviders: true, hasChat: true },
  { name: 'pi', provider: null, billingOptions: ['api_key'], hasDirectoryProviders: false, hasChat: false },
]

const userSettings = {
  defaultHarness: 'claude',
  defaultModel: 'anthropic/claude-opus-4-7',
  defaultBilling: 'subscription',
  defaultEffort: 'high',
  fastMode: false,
  includeApps: false,
  defaultTimeout: 1800,
  updatedAt: '2026-08-01T00:00:00Z',
}

const coder: InstructionSetting = {
  name: 'software_factory.coder',
  label: 'coder',
  description: 'writes the change',
  harness: 'codex',
  harnessSource: 'override',
  model: 'openai/gpt-5.5',
  source: 'override',
  billing: 'subscription',
  billingSource: 'default',
  effort: 'high',
  effortSource: 'default',
  timeout: 1800,
  timeoutSource: 'default',
}

const critic: InstructionSetting = {
  name: 'review.critic',
  label: 'critic',
  description: 'reviews the change',
  harness: 'opencode',
  harnessSource: 'override',
  model: 'anthropic/claude-sonnet-5',
  source: 'override',
  billing: 'api_key',
  billingSource: 'override',
  effort: 'high',
  effortSource: 'default',
  timeout: 1800,
  timeoutSource: 'default',
}

const providerCatalogs = [
  {
    provider: 'anthropic',
    label: 'Anthropic',
    billing: 'api_key',
    models: [{ id: 'anthropic/claude-opus-4-7', label: 'Claude Opus 4.7' }],
    fetchedAt: '2026-09-05T08:00:00Z',
  },
  // The connected subscription's own plan list.
  {
    provider: 'anthropic',
    label: 'Anthropic',
    billing: 'subscription',
    models: [{ id: 'anthropic/claude-opus-4-7', label: 'Claude Opus 4.7' }],
    fetchedAt: '2026-09-05T08:00:00Z',
  },
  {
    provider: 'groq',
    label: 'Groq',
    billing: 'api_key',
    models: [{ id: 'groq/llama-4', label: 'Llama 4' }],
    fetchedAt: '2026-09-05T08:00:00Z',
  },
]

const providerDirectory = [
  {
    provider: 'untrusted',
    label: 'Untrusted',
    documentationUrl: 'javascript:alert(1)',
    apiUrl: 'https://trusted.example@evil.example/v1',
  },
  {
    provider: 'groq',
    label: 'Groq',
    documentationUrl: 'https://console.groq.com/docs',
    apiUrl: 'https://api.groq.com/openai/v1',
  },
  ...Array.from({ length: 35 }, (_, index) => ({
    provider: `gateway-${index}`,
    label: `Gateway ${index}`,
  })),
  {
    provider: 'kimi-for-coding',
    label: 'Kimi For Coding',
    documentationUrl: 'https://www.kimi.com/code/docs/',
    apiUrl: 'https://api.kimi.com/coding/v1',
  },
  {
    provider: 'moonshotai',
    label: 'Moonshot AI',
  },
  {
    provider: 'moonshotai-cn',
    label: 'Moonshot AI (China)',
  },
  {
    provider: 'cerebras',
    label: 'Cerebras',
  },
]

const patched: Record<string, unknown>[] = []
const personalPatched: Record<string, unknown>[] = []
let rejectPersonalPatch = false

const appSettings: AppsSettingsResponse = {
  allowedEfforts: ['low', 'medium', 'high'],
  channels: [],
  apps: [
    {
      name: 'software_factory',
      description: 'Software Factory settings',
      icon: 'factory',
      builtin: false,
      bot: null,
      botAccess: null,
      instructions: [coder],
      workflows: [],
      settings: [
        {
          name: 'tracker',
          label: 'Tracker',
          help: '',
          type: 'enum',
          value: 'linear',
          default: 'linear',
          choices: ['none', 'linear', 'jira'], choiceDetails: {},
          section: '',
          visibleWhenField: '',
          visibleWhenValues: [],
          secretSet: null,
          multiline: false,
          overridden: false,
          managed: false,
        },
        {
          name: 'trigger_status',
          label: 'Trigger status',
          help: 'A ticket entering this status opens a build.',
          type: 'str',
          value: 'Ready for Agent',
          default: 'Ready for Agent',
          choices: null, choiceDetails: {},
          section: 'Statuses',
          visibleWhenField: 'tracker',
          visibleWhenValues: ['linear', 'jira'],
          secretSet: null,
          multiline: false,
          overridden: false,
          managed: false,
        },
      ],
    },
    {
      name: 'review',
      description: 'Review settings',
      icon: 'git-pull-request',
      builtin: false,
      bot: null,
      botAccess: null,
      instructions: [critic],
      workflows: [],
      settings: [
        {
          name: 'app_id',
          label: 'Review App ID',
          help: '',
          type: 'secret',
          value: null,
          default: null,
          choices: null, choiceDetails: {},
          section: '',
          visibleWhenField: '',
          visibleWhenValues: [],
          secretSet: false,
          multiline: false,
          overridden: false,
          managed: false,
        },
        {
          name: 'private_key',
          label: 'Review App private key',
          help: '',
          type: 'secret',
          value: null,
          default: null,
          choices: null, choiceDetails: {},
          section: '',
          visibleWhenField: '',
          visibleWhenValues: [],
          secretSet: true,
          multiline: true,
          overridden: true,
          managed: false,
        },
      ],
    },
    {
      name: 'field_notes',
      description: 'Field notes settings',
      icon: 'box',
      builtin: false,
      bot: null,
      botAccess: null,
      instructions: [],
      workflows: [],
      settings: [
        {
          name: 'notebook',
          label: 'Notebook',
          help: '',
          type: 'str',
          value: 'default',
          default: 'default',
          choices: null, choiceDetails: {},
          section: '',
          visibleWhenField: '',
          visibleWhenValues: [],
          secretSet: null,
          multiline: false,
          overridden: false,
          managed: false,
        },
      ],
    },
  ],
}
const defaultPreferences: PersonalSettings = {
  timezone: 'UTC',
  theme: 'system',
  notificationChannelId: null,
  chatSubscription: null,
  dockApps: null,
}
const fieldNotes: WorkflowMapPart = {
  kind: 'App', name: 'field_notes', title: 'Field Notes', description: 'Collect notes from the team.',
  file: 'field-notes.yaml', uses: [], workflows: [], records: {}, problems: 0, agentId: null,
  inputs: [], outputs: [], event: null, live: 0, isIdle: false, hasSignIn: false, isConnected: false,
}

function stubFetch(
  shouldRejectPatch = true,
  detail: Record<string, Record<string, string>> = {
    review: {
      app_id: 'The review App ID is invalid.',
      private_key: 'Required once the review App ID is set.',
    },
  },
  initialApps: AppsSettingsResponse = appSettings,
) {
  let savedSettings = { ...userSettings }
  let savedPersonal: PersonalSettings | null = null
  const savedApps = structuredClone(initialApps)
  const slack = {
    ...acme, isSetUp: true, connectedMethod: 'oauth', sharedMethods: ['oauth'],
    slug: 'slack', title: 'Slack', description: 'Chat in Slack.', connected: true,
  }
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      const path = String(input)
      if (path === '/api/workflows/map' || path === '/api/workflows/events')
        return new Response('{}')
      if (path === '/api/workflows/files/field-notes.yaml')
        return new Response(JSON.stringify({
          kind: 'App', name: 'field_notes', text: 'kind: App\nname: field_notes\n',
          changedAt: new Date(Date.now() - 9 * 86_400_000).toISOString(),
        }))
      if (path === '/api/apps')
        return new Response(
          JSON.stringify(
            appSettings.apps.map((app) => ({
              name: app.name,
              description: app.description,
              icon: app.icon,
              builtin: false,
              subjectTypes: [],
              hasFrontend: false,
              hasAppFile: false,
              navigation: [],
              pages: [],
              operations: [],
            })),
          ),
          { status: 200 },
        )
      if (path === '/api/settings/apps' && init?.method === 'PATCH') {
        if (!shouldRejectPatch) {
          const edits: UpdateAppsSettingsRequest = JSON.parse(String(init.body))
          for (const app of savedApps.apps) {
            for (const field of app.settings) {
              const value = edits.appSettings?.[app.name]?.[field.name]
              if (value !== undefined) {
                if (field.type === 'secret') field.secretSet = Boolean(value)
                else field.value = value
                field.overridden = true
              }
            }
            for (const agent of app.instructions) {
              const effort = edits.instructionEfforts?.[agent.name]
              if (effort !== undefined) {
                agent.effort = effort ?? savedSettings.defaultEffort
                agent.effortSource = effort === null ? 'default' : 'override'
              }
            }
          }
          return new Response(JSON.stringify(savedApps), { status: 200 })
        }
        return new Response(JSON.stringify({ detail }), {
          status: 422,
          statusText: 'Unprocessable Entity',
        })
      }
      if (path === '/api/settings/apps') {
        return new Response(JSON.stringify(savedApps), { status: 200 })
      }
      if (path === '/api/settings/harnesses') {
        return new Response(JSON.stringify(harnesses), { status: 200 })
      }
      if (path === '/api/auth/accounts') {
        return new Response(JSON.stringify([{ id: 'acc-1', username: 'paulo@example.com', isDefault: true, role: 'admin' }]), {
          status: 200,
        })
      }
      if (path === '/api/settings/personal') {
        const preferences = savedPersonal ?? {
          timezone: 'UTC',
          theme: 'system',
          notificationChannelId: null,
          chatSubscription: null,
          dockApps: null,
        }
        if (init?.method === 'PATCH') {
          const changes = JSON.parse(String(init.body))
          personalPatched.push(changes)
          if (rejectPersonalPatch) return new Response('{}', { status: 503 })
          savedPersonal = { ...preferences, ...changes }
        }
        return new Response(JSON.stringify(savedPersonal ?? preferences), { status: 200 })
      }
      if (path === '/api/settings' && init?.method === 'PATCH') {
        patched.push(JSON.parse(String(init.body)))
        savedSettings = { ...savedSettings, ...JSON.parse(String(init.body)) }
        return new Response(JSON.stringify(savedSettings), { status: 200 })
      }
      if (path === '/api/providers/catalogs') {
        return new Response(JSON.stringify(providerCatalogs), { status: 200 })
      }
      if (path === '/api/providers/directory') {
        return new Response(JSON.stringify(providerDirectory), { status: 200 })
      }
      if (path === '/api/providers/subscriptions') {
        return new Response(
          JSON.stringify([
            {
              provider: 'anthropic',
              providerEmail: 'seat@example.com',
              expiresAt: null,
              updatedAt: '2026-09-05T08:00:00Z',
              connected: true,
            },
          ]),
          { status: 200 },
        )
      }
      if (path === '/api/providers/keys') {
        return new Response(
          JSON.stringify([
            {
              provider: 'groq',
              keyTail: '4f2a',
              updatedBy: {
                id: 'acc-1',
                username: 'paulo@example.com',
                isDefault: true,
                role: 'admin',
              },
              updatedAt: '2026-09-05T08:00:00Z',
              settings: {},
            },
          ]),
          { status: 200 },
        )
      }
      if (path === '/api/providers') {
        return new Response(
          JSON.stringify([
            {
              id: 'anthropic',
              label: 'Anthropic',
              billingOptions: ['api_key', 'subscription'],
              signIn: 'login',
            },
            {
              id: 'openai',
              label: 'OpenAI',
              billingOptions: ['api_key', 'subscription'],
              signIn: 'login',
            },
          ]),
          { status: 200 },
        )
      }
      if (path === '/api/auth/personal-tokens') {
        return new Response(
          init?.method === 'POST' ? JSON.stringify({ token: 'test-copy-once-token' }) : '[]',
          { status: 200 },
        )
      }
      if (path === '/api/browsers/profiles' || path === '/api/browsers/recordings') {
        return new Response('[]', { status: 200 })
      }
      if (path === '/api/services') {
        return new Response(JSON.stringify([slack]))
      }
      if (
        [
          '/api/inbox/needs-you',
          '/api/oauth/connections',
          '/api/apps/skills',
          '/api/mcp-servers',
          '/api/agents',
          '/api/apps/chat/services/waha/sessions',
        ].includes(path)
      ) {
        return new Response('[]', { status: 200 })
      }
      if (path === '/api/settings') {
        return new Response(JSON.stringify(savedSettings), { status: 200 })
      }
      if (path === '/api/notifications/channels') {
        return new Response(JSON.stringify([{ id: 'C1', name: 'alerts' }]), { status: 200 })
      }
      return new Response('{}', { status: 404 })
    }),
  )
  return { slack }
}

const signedInUsername = 'sam@example.invalid'
const settingsLink = `Settings for ${signedInUsername}`

function renderSettings(workPath?: string, role: AccountRole = 'admin', width = 1280, username = signedInUsername) {
  window.history.replaceState(null, '', workPath ?? '/settings/personal')
  vi.stubGlobal('matchMedia', vi.fn(() => ({
    matches: width >= 650,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })))
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <UserPreferencesProvider accountId="operator">
        <App
          account={{
            id: 'operator',
            username,
            isDefault: true,
            role,
          }}
        />
      </UserPreferencesProvider>
    </QueryClientProvider>,
  )
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  patched.length = 0
  personalPatched.length = 0
  rejectPersonalPatch = false
  window.localStorage.removeItem('druks:theme:operator')
  window.localStorage.removeItem('druks:screen')
})

describe('SettingsPages app fields', () => {
  it('opens Preferences at /settings and shows operator without sign-in', async () => {
    stubFetch()
    renderSettings('/settings', 'admin', 1280, 'operator')

    await screen.findByRole('heading', { name: 'Preferences' })
    expect(window.location.pathname).toBe('/settings/personal')
    const tile = screen.getByRole('link', { name: 'Settings for operator', current: 'page' })
    expect(within(tile).getByText('operator')).toBeTruthy()
    const group = screen.getByRole('group', { name: 'operator' })
    expect(within(group).getByText('operator')).toBeTruthy()
  })

  it('shows the sections in their groups, with their icons, in the column beside the dock', () => {
    stubFetch()
    renderSettings('/settings/providers')
    const sidebar = within(screen.getByRole('complementary', { name: 'Druks navigation' }))
    const dock = within(sidebar.getByRole('navigation', { name: 'Dock' }))
    expect(dock.getByRole('link', { name: settingsLink, current: 'page' })).toBeTruthy()
    const column = within(sidebar.getByRole('navigation', { name: 'Settings' }))
    expect(column.getByRole('heading', { name: 'Settings' })).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'Back to Druks' })).toBeNull()
    const personal = within(column.getByRole('group', { name: signedInUsername }))
    expect(personal.getByText(signedInUsername).title).toBe(signedInUsername)
    expect(column.queryByText(/admin/i)).toBeNull()
    expect(column.getAllByRole('group').map((group) => [
      group.getAttribute('aria-label'),
      ...within(group).getAllByRole('link').map((link) => link.textContent),
    ])).toEqual([
      [signedInUsername, 'Preferences', 'API tokens', 'Phones'],
      ['AI execution', 'Providers', 'Instructions'],
      ['Tools & access', 'Connections', 'MCP', 'Skills'],
      ['Organization', 'People', 'Teams'],
    ])
    for (const link of column.getAllByRole('link')) {
      expect(link.firstElementChild?.tagName).toBe('svg')
    }
  })

  it('hides shared settings destinations from a member', async () => {
    stubFetch()
    renderSettings('/settings/connections', 'member')

    expect(await screen.findByRole('heading', { name: 'Connections' })).toBeTruthy()
    const column = within(screen.getByRole('navigation', { name: 'Settings' }))
    expect(column.getAllByRole('link').map((link) => link.textContent)).toEqual([
      'Preferences', 'API tokens', 'Phones', 'Providers', 'Connections', 'MCP', 'People',
    ])
    fireEvent.change(screen.getByLabelText('Search settings'), {
      target: { value: 'Field Notes' },
    })
    expect(screen.getByText('No matching settings.')).toBeTruthy()
    fireEvent.change(screen.getByLabelText('Search settings'), {
      target: { value: 'Teams' },
    })
    expect(screen.getByText('No matching settings.')).toBeTruthy()

    cleanup()
    renderSettings('/settings/providers', 'member')
    await screen.findByRole('heading', { name: 'Providers' })
    expect(screen.queryByRole('button', { name: 'Add provider' })).toBeNull()

    cleanup()
    renderSettings('/settings/phones', 'member')
    expect(await screen.findByRole('heading', { name: 'Phones' })).toBeTruthy()

    cleanup()
    renderSettings('/settings/providers')
    await screen.findByRole('heading', { name: 'Providers' })
    expect(screen.getByRole('link', { name: 'Teams' })).toBeTruthy()
  })

  it('gives the gear and Details of an App file to an admin only, and reads no map for a member', async () => {
    stubFetch()
    const roster = await api.listApps()
    vi.spyOn(api, 'listApps').mockResolvedValue(roster.map((app) => ({ ...app, hasAppFile: true })))
    const readWorkflowMap = vi.spyOn(api, 'readWorkflowMap').mockResolvedValue({ 'App:field_notes': fieldNotes })
    renderSettings('/field_notes', 'member')

    const path = await screen.findByRole('navigation', { name: 'App path' })
    expect(within(path).getByRole('link', { name: 'Field Notes' })).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'Field Notes app settings' })).toBeNull()
    expect(readWorkflowMap).not.toHaveBeenCalled()

    cleanup()
    renderSettings('/field_notes')
    fireEvent.click(await screen.findByRole('link', { name: 'Field Notes app settings' }))
    expect(window.location.pathname).toBe('/apps/field_notes/settings/details')
    const line = within(await screen.findByRole('navigation', { name: 'App path' }))
    expect(line.getByRole('link', { name: 'Field Notes' }).getAttribute('href')).toBe('/field_notes')
    expect(line.getByRole('button', { name: 'Keep Field Notes in the dock' })).toBeTruthy()
    expect(line.getByRole('link', { name: 'Field Notes app settings' })).toBeTruthy()
    const title = await screen.findByRole('heading', { level: 1 })
    expect(within(title).getByText('App')).toBeTruthy()
    expect(title.textContent).toContain('Field Notes')
    expect(screen.getByText('Field notes settings')).toBeTruthy()
  })

  it('treats shared and app settings addresses as unknown for a member', async () => {
    stubFetch()
    renderSettings('/settings/instructions', 'member')
    expect(await screen.findByText('No settings page matches this address.')).toBeTruthy()

    cleanup()
    renderSettings('/apps/field_notes/settings', 'member')
    expect(await screen.findByText('No settings page matches this address.')).toBeTruthy()
  })

  it('opens Browsers at the browser settings address', async () => {
    stubFetch()
    renderSettings('/settings/connections?tab=browser', 'member')
    expect(await screen.findByRole('heading', { name: 'Browsers' })).toBeTruthy()
    expect(window.location.pathname).toBe('/browsers')
    expect(window.location.search).toBe('')
    expect(screen.getByRole('link', { name: 'Profiles' }).getAttribute('aria-current')).toBe('page')
  })

  it('opens app settings from the gear beside the app link', async () => {
    stubFetch()
    renderSettings('/field_notes')

    const path = await screen.findByRole('navigation', { name: 'App path' })
    const settings = await within(path).findByRole('link', { name: 'Field Notes app settings' })
    expect(settings.getAttribute('href')).toBe('/apps/field_notes/settings')
    fireEvent.click(settings)

    expect(await screen.findByText('Field Notes options')).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Back to Field Notes' })).toBeTruthy()
  })

  it('renders every 422 message under the field named by the backend', async () => {
    stubFetch()
    renderSettings('/apps/review/settings')

    const appIdField = (await screen.findByText('Review App ID')).closest('.set-field')
    const appIdInput = appIdField?.querySelector('input')
    expect(appIdInput).toBeTruthy()
    fireEvent.change(appIdInput as HTMLInputElement, { target: { value: '42' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))

    const pairError = await screen.findByText('Required once the review App ID is set.')
    const appIdError = await screen.findByText('The review App ID is invalid.')
    expect(pairError.closest('.set-field')?.textContent).toContain('Review App private key')
    expect(appIdError.closest('.set-field')?.textContent).toContain('Review App ID')
    expect(screen.getByRole('alert').textContent).toBe(
      'Check Review App ID, Review App private key under Options.',
    )
    expect(window.location.pathname).toBe('/apps/review/settings')
  })

  it('marks a refused workflow setting at its field and names it from another tab', async () => {
    const settings = structuredClone(appSettings)
    settings.apps[0]!.workflows = [{
      kind: 'software_factory.build',
      fields: [{
        name: 'max_implementation_revisions', label: 'Max implementation revisions', help: '', type: 'int',
        value: 5, default: 5, choices: null, choiceDetails: {}, section: '', visibleWhenField: '',
        visibleWhenValues: [], secretSet: null, multiline: false, overridden: false, managed: false,
      }],
    }]
    const reason = 'Input should be less than or equal to 20'
    stubFetch(true, { 'software_factory.build': { max_implementation_revisions: reason } }, settings)
    renderSettings('/apps/software_factory/settings/instructions')

    fireEvent.change(await screen.findByRole('combobox', { name: /^effort for / }), {
      target: { value: 'low' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))

    expect((await screen.findByRole('alert')).textContent).toBe(
      'Check Max implementation revisions under Options.',
    )
    fireEvent.click(screen.getByRole('link', { name: 'Options' }))
    const error = await screen.findByText(reason)
    expect(error.closest('.set-field')?.textContent).toContain('Max implementation revisions')
  })

  it('reveals the chosen section immediately and prunes edits hidden before save', async () => {
    stubFetch(false)
    const choices = vi.spyOn(api, 'getAppSettingChoices').mockResolvedValue({})
    renderSettings('/apps/software_factory/settings')

    const options = (await screen.findByText('Software Factory options')).closest('.set-group')
    expect(options?.textContent?.indexOf('Tracker')).toBeLessThan(
      options?.textContent?.indexOf('Statuses') ?? -1,
    )
    const statusField = screen.getByText('Trigger status').closest('.set-field')
    fireEvent.change(statusField?.querySelector('input') as HTMLInputElement, {
      target: { value: 'Agent Queue' },
    })
    const trackerSelect = screen.getByText('Tracker').closest('.set-field')?.querySelector('select')
    fireEvent.change(trackerSelect as HTMLSelectElement, { target: { value: 'jira' } })
    expect(screen.getByText('Trigger status')).toBeTruthy()
    fireEvent.change(trackerSelect as HTMLSelectElement, { target: { value: 'none' } })

    expect(screen.queryByText('Trigger status')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))

    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Save changes' }).hasAttribute('disabled')).toBe(
        true,
      ),
    )
    const patchCall = vi
      .mocked(fetch)
      .mock.calls.find(
        ([input, init]) => String(input) === '/api/settings/apps' && init?.method === 'PATCH',
      )
    const body = JSON.parse(String(patchCall?.[1]?.body))
    expect(body.appSettings.software_factory).toEqual({ tracker: 'none' })
    await waitFor(() => expect(choices).toHaveBeenCalledTimes(2))
  })

  it('renders a multiline secret as a textarea and PATCHes the paste with newlines intact', async () => {
    stubFetch(false)
    renderSettings('/apps/review/settings')

    const pemField = (await screen.findByText('Review App private key')).closest('.set-field')
    const textarea = pemField?.querySelector('textarea')
    expect(textarea).toBeTruthy()
    expect((textarea as HTMLTextAreaElement).value).toBe('')
    expect((textarea as HTMLTextAreaElement).placeholder).toBe('•••••••• (set)')
    const appIdField = screen.getByText('Review App ID').closest('.set-field')
    expect(appIdField?.querySelector('input')).toBeTruthy()
    expect(appIdField?.querySelector('textarea')).toBeNull()

    const pem = '-----BEGIN RSA PRIVATE KEY-----\nline-one\nline-two\n-----END RSA PRIVATE KEY-----'
    fireEvent.change(textarea as HTMLTextAreaElement, { target: { value: pem } })
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))

    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Save changes' }).hasAttribute('disabled')).toBe(
        true,
      ),
    )
    const patchCall = vi
      .mocked(fetch)
      .mock.calls.find(
        ([input, init]) => String(input) === '/api/settings/apps' && init?.method === 'PATCH',
      )
    const body = JSON.parse(String(patchCall?.[1]?.body))
    expect(body.appSettings.review).toEqual({ private_key: pem })
  })

  it('shows a secret that a file sets as managed and keeps its box disabled', async () => {
    const settings = structuredClone(appSettings)
    const appId = settings.apps.find((app) => app.name === 'review')!.settings[0]!
    Object.assign(appId, { secretSet: true, managed: true })
    stubFetch(false, {}, settings)
    renderSettings('/apps/review/settings')

    const appIdField = (await screen.findByText('Review App ID')).closest('.set-field')
    expect(appIdField?.textContent).toContain('Managed by configuration')
    expect(appIdField?.querySelector('input')?.disabled).toBe(true)
  })

  it('shows live choices as a select that keeps the stored value', async () => {
    stubFetch()
    const choices = vi
      .spyOn(api, 'getAppSettingChoices')
      .mockResolvedValue({ trigger_status: [{ value: 'Agent Queue', label: 'Agent Queue', group: 'To do' }] })
    renderSettings('/apps/software_factory/settings')

    const statusField = (await screen.findByText('Trigger status')).closest('.set-field')
    const select = await waitFor(() => {
      const found = statusField?.querySelector('select')
      expect(found).toBeTruthy()
      return found as HTMLSelectElement
    })
    expect(Array.from(select.options, (option) => [option.value, option.text])).toEqual([
      ['Agent Queue', 'Agent Queue'],
      ['Ready for Agent', 'Ready for Agent (current value, not found in available choices)'],
    ])
    expect(select.value).toBe('Ready for Agent')
    expect(statusField?.textContent).toContain('A ticket entering this status opens a build.')
    expect(choices).toHaveBeenCalledWith('software_factory')
  })

  it('keeps an edit made before live choices load as the selected choice', async () => {
    stubFetch()
    let answer: (choices: AppSettingChoices) => void = () => {}
    vi.spyOn(api, 'getAppSettingChoices').mockReturnValue(
      new Promise((resolve) => {
        answer = resolve
      }),
    )
    renderSettings('/apps/software_factory/settings')

    fireEvent.change(await screen.findByLabelText('Trigger status'), {
      target: { value: 'Agent Queue' },
    })
    answer({ trigger_status: [{ value: '', label: '' }, { value: 'Todo', label: 'Todo', group: 'To do' }] })

    const select = await waitFor(() => {
      const found = screen.getByText('Trigger status').closest('.set-field')?.querySelector('select')
      expect(found).toBeTruthy()
      return found as HTMLSelectElement
    })
    expect(Array.from(select.options, (option) => option.value)).toEqual([
      '',
      'Todo',
      'Ready for Agent',
      'Agent Queue',
    ])
    expect(select.value).toBe('Agent Queue')
  })

  it('renders a 422 message for a field hidden by the tracker selection', async () => {
    stubFetch(true, { software_factory: { trigger_status: 'Not a tracker status name.' } })
    renderSettings('/apps/software_factory/settings')

    const trackerField = (await screen.findByText('Tracker')).closest('.set-field')
    fireEvent.change(trackerField?.querySelector('select') as HTMLSelectElement, {
      target: { value: 'none' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))

    expect(await screen.findByText('Trigger status: Not a tracker status name.')).toBeTruthy()
  })
})

describe('SettingsPages instructions', () => {
  it.each([false, true])('enables a key-only harness only with a key of a provider that it runs (key: %s)', async (hasKey) => {
    // The key is for Groq, a Models.dev provider. Only opencode runs those.
    const harnesses = [['pi', false], ['opencode', hasKey]] as const
    stubFetch(false)
    if (!hasKey) vi.spyOn(api, 'providerKeys').mockResolvedValue([])
    renderSettings('/settings/instructions')
    await screen.findByLabelText('Harness')
    for (const [name, enabled] of harnesses) {
      const choice = screen.getByRole('option', { name: new RegExp(`^${name}`) }) as HTMLOptionElement
      expect(choice.disabled).toBe(!enabled)
    }
    fireEvent.click(screen.getByRole('button', { name: 'Open Software Factory' }))
    fireEvent.click(await screen.findByRole('link', { name: 'Instructions' }))
    const harness = await screen.findByRole('combobox', { name: /^harness for / })
    for (const [name, enabled] of harnesses) {
      const choice = within(harness).getByRole('option', { name: new RegExp(`^${name}`) }) as HTMLOptionElement
      expect(choice.disabled).toBe(!enabled)
    }
  })

  it('offers Instructions separately from Preferences', async () => {
    stubFetch()
    renderSettings()

    expect(await screen.findByRole('link', { name: 'Instructions' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Harnesses' })).toBeNull()
    expect(screen.queryByText('default model')).toBeNull()
  })

  it('renders the defaults, the unattended-runs account, and every instruction resolved', async () => {
    stubFetch()
    renderSettings()
    fireEvent.click(await screen.findByRole('link', { name: 'Instructions' }))

    expect(await screen.findByRole('heading', { name: 'Instructions' })).toBeTruthy()
    expect((screen.getByLabelText('Harness') as HTMLSelectElement).value).toBe('claude')
    expect((screen.getByLabelText('Billing') as HTMLSelectElement).value).toBe('subscription')
    expect((screen.getByLabelText('Unattended runs use') as HTMLInputElement).value).toBe('paulo@example.com')
    expect(
      screen.getByText('The default account supplies subscriptions for unattended runs.'),
    ).toBeTruthy()
    expect(await screen.findByText('coder')).toBeTruthy()
    expect(screen.getByText('critic')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Open Software Factory' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Open Field Notes' })).toBeNull()
    expect(screen.getByText('API key ⚬')).toBeTruthy()
    expect(screen.getByText('openai/gpt-5.5')).toBeTruthy()
  })

  it('a key-only default harness locks billing to API key and Save sends the changed defaults', async () => {
    stubFetch()
    renderSettings()
    fireEvent.click(await screen.findByRole('link', { name: 'Instructions' }))
    await screen.findByRole('heading', { name: 'Instructions' })

    fireEvent.change(screen.getByLabelText('Harness'), { target: { value: 'opencode' } })
    const billing = screen.getByLabelText('Billing') as HTMLSelectElement
    expect(billing.value).toBe('api_key')
    expect(billing.disabled).toBe(true)
    fireEvent.change(screen.getByLabelText('Effort'), { target: { value: 'low' } })

    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(patched).toHaveLength(1))
    expect(patched[0]).toEqual({
      defaultHarness: 'opencode',
      defaultModel: 'groq/llama-4',
      defaultBilling: 'api_key',
      defaultEffort: 'low',
    })
  })

  it('the app page carries harness and billing cells that follow the chosen harness', async () => {
    stubFetch()
    renderSettings('/apps/software_factory/settings')
    fireEvent.click(await screen.findByRole('link', { name: 'Instructions' }))
    await screen.findByText('coder')
    expect(screen.getByRole('button', { name: /^Model for coder:/ })).toBeTruthy()
    const harnessCell = screen.getByRole('combobox', { name: /^harness for / }) as HTMLSelectElement
    expect(harnessCell.value).toBe('codex')
    fireEvent.change(harnessCell, { target: { value: 'opencode' } })
    const billingCell = screen.getByRole('combobox', { name: /^billing for / }) as HTMLSelectElement
    expect(billingCell.disabled).toBe(true)
    expect(billingCell.selectedOptions[0]?.textContent).toContain('API key')
  })

  it('searches the providers that an admin can add', async () => {
    stubFetch()
    renderSettings()
    fireEvent.click(await screen.findByRole('link', { name: 'Providers' }))

    expect(await screen.findByRole('article', { name: 'Anthropic' })).toBeTruthy()
    expect(screen.getByRole('article', { name: 'Groq' })).toBeTruthy()
    expect(screen.queryByText('OpenAI')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Add provider' }))
    fireEvent.change(screen.getByLabelText('Add provider'), { target: { value: 'cereb' } })

    expect(await screen.findByText('Cerebras')).toBeTruthy()
    expect(screen.queryByText('OpenAI')).toBeNull()
  })

  it('selects a configured third-party OpenCode model', async () => {
    stubFetch()
    renderSettings()
    fireEvent.click(await screen.findByRole('link', { name: 'Instructions' }))

    fireEvent.change(screen.getByLabelText('Harness'), { target: { value: 'opencode' } })
    fireEvent.click(await screen.findByRole('button', { name: /^Model:/ }))
    const search = screen.getByLabelText('Search models')
    fireEvent.change(search, { target: { value: 'groq' } })
    expect(screen.getByRole('dialog', { name: 'Model choices' })).toBeTruthy()
    fireEvent.click(within(screen.getByRole('dialog', { name: 'Model choices' })).getByRole('button', { name: /Llama 4/ }))
    expect(screen.getByRole('button', { name: /^Model:/ }).textContent).toContain('Llama 4')
  })

  it.each([
    [' KIMI ', 'Kimi For Coding', 1],
    ['moonshot', 'Moonshot AI', 2],
  ])('finds each provider whose name matches %s', async (query, label, matches) => {
    stubFetch()
    renderSettings()
    fireEvent.click(await screen.findByRole('link', { name: 'Providers' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Add provider' }))
    fireEvent.change(screen.getByLabelText('Add provider'), { target: { value: query } })

    const results = screen.getByRole('list', { name: 'Provider search results' })
    await within(results).findByText(label)
    const buttons = within(results).getAllByRole('button')
    expect(buttons[0]!.textContent).toContain(label)
    expect(buttons).toHaveLength(matches)
    expect(within(results).queryByText(/\d+ models/)).toBeNull()

    fireEvent.click(buttons[0]!)
    const card = screen.getByText(label).closest('article')!
    expect(within(card).getByRole('button', { name: 'Add API key' })).toBeTruthy()
    expect(card.querySelector('.provider-summary')?.textContent).toBe(`${label}Setup incompleteClose`)
  })

  it('shows the source, endpoint, and documentation before a directory key is entered', async () => {
    stubFetch()
    renderSettings()
    fireEvent.click(await screen.findByRole('link', { name: 'Providers' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Add provider' }))
    fireEvent.change(screen.getByLabelText('Add provider'), {
      target: { value: 'kimi-for-coding' },
    })

    const docs = await screen.findByRole('link', { name: 'Documentation for Kimi For Coding' })
    expect(docs.getAttribute('href')).toBe('https://www.kimi.com/code/docs/')
    expect(screen.getByText('api.kimi.com')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /Kimi For Coding/ }))
    const card = screen.getByText('Kimi For Coding').closest('article')!
    expect(within(card).getByRole('link', { name: 'Models.dev' }).getAttribute('href')).toBe(
      'https://models.dev',
    )
    expect(within(card).getByText('https://api.kimi.com/coding/v1')).toBeTruthy()
    expect(within(card).queryByLabelText('API key')).toBeNull()
    fireEvent.click(within(card).getByRole('button', { name: 'Add API key' }))
    expect(within(card).getByRole('form', { name: 'Kimi For Coding API key' })).toBeTruthy()
  })

  it('does not link unsafe directory URLs or endpoints with embedded credentials', async () => {
    stubFetch()
    renderSettings()
    fireEvent.click(await screen.findByRole('link', { name: 'Providers' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Add provider' }))
    fireEvent.change(screen.getByLabelText('Add provider'), { target: { value: 'untrusted' } })
    fireEvent.click(await screen.findByRole('button', { name: /Untrusted/ }))

    const card = screen.getByText('Untrusted').closest('article')!
    expect(within(card).queryByRole('link', { name: /Documentation/ })).toBeNull()
    expect(within(card).getByText(/Documentation unavailable/)).toBeTruthy()
    expect(within(card).getByText('Listed API endpoint: Unavailable')).toBeTruthy()
  })

  it('closes the model chooser with Escape without closing settings', async () => {
    stubFetch()
    renderSettings()
    fireEvent.click(await screen.findByRole('link', { name: 'Instructions' }))
    fireEvent.click(await screen.findByRole('button', { name: /^Model:/ }))

    const search = screen.getByLabelText('Search models')
    fireEvent.keyDown(search, { key: 'Escape' })

    expect(screen.queryByLabelText('Search models')).toBeNull()
    expect(document.activeElement).toBe(screen.getByRole('button', { name: /^Model:/ }))
    expect(window.location.pathname.startsWith('/settings/')).toBe(true)
  })
})

describe('settings drafts and navigation', () => {
  it('previews theme choices and persists them with Personal Settings', async () => {
    stubFetch(false)
    renderSettings('/settings/personal')

    const theme = await screen.findByRole('combobox', { name: 'Theme' })
    expect((theme as HTMLSelectElement).value).toBe('system')
    expect(document.documentElement.dataset.theme).toBeUndefined()

    fireEvent.change(theme, { target: { value: 'light' } })
    await waitFor(() => expect(document.documentElement.dataset.theme).toBe('light'))
    expect(document.documentElement.dataset.theme).toBe('light')
    expect((theme as HTMLSelectElement).value).toBe('light')
    expect(personalPatched).toEqual([])
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(personalPatched).toEqual([{ theme: 'light' }]))

    fireEvent.change(theme, { target: { value: 'dark' } })
    await waitFor(() => expect(document.documentElement.dataset.theme).toBe('dark'))
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(personalPatched).toEqual([{ theme: 'light' }, { theme: 'dark' }]))
  })

  it('keeps a failed theme save as a draft', async () => {
    stubFetch(false)
    rejectPersonalPatch = true
    renderSettings('/settings/personal')

    const theme = await screen.findByRole('combobox', { name: 'Theme' })
    fireEvent.change(theme, { target: { value: 'dark' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))

    await screen.findByRole('alert')
    expect(document.documentElement.dataset.theme).toBe('dark')
    expect((theme as HTMLSelectElement).value).toBe('dark')
  })

  it('keeps shared drafts across pages and saves only the current page', async () => {
    stubFetch(false)
    renderSettings()
    fireEvent.change(await screen.findByRole('combobox', { name: 'Timezone' }), {
      target: { value: 'Europe/Madrid' },
    })
    fireEvent.click(screen.getByRole('link', { name: 'Instructions' }))
    fireEvent.change(await screen.findByLabelText('Effort'), { target: { value: 'low' } })
    const preferences = screen.getByRole('link', { name: 'Preferences' })
    expect(preferences.getAttribute('aria-description')).toBe('Unsaved changes')
    expect(preferences.textContent).toBe('Preferences•')
    fireEvent.click(preferences)
    expect((screen.getByLabelText('Timezone') as HTMLSelectElement).value).toBe('Europe/Madrid')
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(personalPatched).toEqual([{ timezone: 'Europe/Madrid' }]))
    fireEvent.click(screen.getByRole('link', { name: 'Instructions' }))
    expect((screen.getByLabelText('Effort') as HTMLSelectElement).value).toBe('low')
    expect(
      (screen.getByRole('button', { name: 'Save changes' }) as HTMLButtonElement).disabled,
    ).toBe(false)
  })

  it('asks before another tile of the dock opens, and offers Stay and Discard', async () => {
    stubFetch(false)
    renderSettings('/events?app=field_notes#recent')
    await screen.findByRole('heading', { name: 'Current work' })
    fireEvent.click(screen.getByRole('link', { name: settingsLink }))
    fireEvent.change(await screen.findByRole('combobox', { name: 'Timezone' }), {
      target: { value: 'Europe/Madrid' },
    })
    const inbox = within(screen.getByRole('navigation', { name: 'Dock' })).getByRole('link', { name: 'Inbox' })
    fireEvent.click(inbox)
    let dialog = screen.getByRole('dialog', { name: 'Save your changes?' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Stay' }))
    expect(window.location.pathname).toBe('/settings/personal')
    expect((screen.getByRole('combobox', { name: 'Timezone' }) as HTMLSelectElement).value).toBe(
      'Europe/Madrid',
    )
    fireEvent.click(inbox)
    dialog = screen.getByRole('dialog', { name: 'Save your changes?' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Discard' }))
    await waitFor(() => expect(screen.queryByRole('navigation', { name: 'Settings' })).toBeNull())
    expect(window.location.pathname).not.toMatch(/^\/settings/)
    expect(personalPatched).toEqual([])
    expect(patched).toEqual([])
  })

  it('stays on a failed page after earlier shared drafts save successfully', async () => {
    stubFetch(false)
    const update = vi
      .spyOn(api, 'updateSettings')
      .mockRejectedValueOnce(new Error('Could not save the agent defaults.'))
    renderSettings('/events')
    fireEvent.click(await screen.findByRole('link', { name: settingsLink }))
    fireEvent.change(await screen.findByLabelText('Timezone'), {
      target: { value: 'Europe/Madrid' },
    })
    fireEvent.click(screen.getByRole('link', { name: 'Instructions' }))
    fireEvent.change(await screen.findByLabelText('Effort'), { target: { value: 'low' } })
    fireEvent.click(within(screen.getByRole('navigation', { name: 'Dock' })).getByRole('link', { name: 'Inbox' }))
    fireEvent.click(
      within(screen.getByRole('dialog', { name: 'Save your changes?' })).getByRole('button', {
        name: 'Save',
      }),
    )
    await screen.findByText('Could not save the agent defaults.')
    expect(window.location.pathname).toBe('/settings/instructions')
    expect((screen.getByLabelText('Effort') as HTMLSelectElement).value).toBe('low')
    expect(personalPatched).toEqual([{ timezone: 'Europe/Madrid' }])
    expect(update.mock.calls.map(([body]) => body)).toEqual([{ defaultEffort: 'low' }])
    expect(screen.queryByRole('dialog', { name: 'Save your changes?' })).toBeNull()
    fireEvent.click(screen.getByRole('link', { name: 'Preferences' }))
    expect((screen.getByLabelText('Timezone') as HTMLSelectElement).value).toBe('Europe/Madrid')
    expect(
      (screen.getByRole('button', { name: 'Save changes' }) as HTMLButtonElement).disabled,
    ).toBe(true)
  })

  it('restores a blocked browser Back before asking, and Discard returns to the page with its state', async () => {
    stubFetch(false)
    renderSettings('/events?app=field_notes#recent')
    const workDraft = await screen.findByRole('textbox', { name: 'Work draft' })
    fireEvent.change(workDraft, { target: { value: 'unfinished work' } })
    const main = screen.getByRole('main')
    main.scrollTop = 250
    await act(async () => {
      window.location.hash = 'main-content'
    })
    await waitFor(() => expect(window.history.state?.druksPosition).toBe(1))
    fireEvent.click(await screen.findByRole('link', { name: settingsLink }))
    fireEvent.change(await screen.findByRole('combobox', { name: 'Timezone' }), {
      target: { value: 'Europe/Madrid' },
    })
    await act(async () => {
      window.history.go(-2)
    })
    await screen.findByRole('dialog', { name: 'Save your changes?' })
    await waitFor(() => expect(window.location.pathname).toBe('/settings/personal'))
    fireEvent.click(screen.getByRole('button', { name: 'Stay' }))
    await act(async () => {
      window.history.go(-2)
    })
    const dialog = await screen.findByRole('dialog', { name: 'Save your changes?' })
    await waitFor(() => expect(window.location.pathname).toBe('/settings/personal'))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Discard' }))
    await screen.findByRole('heading', { name: 'Current work' })
    expect(window.location.pathname + window.location.search + window.location.hash).toBe(
      '/events?app=field_notes#recent',
    )
    expect(screen.getByRole('textbox', { name: 'Work draft' })).toBe(workDraft)
    expect((workDraft as HTMLInputElement).value).toBe('unfinished work')
    expect(main.scrollTop).toBe(250)
    expect(document.activeElement).toBe(main)
  })
})

describe('settings resource and keyboard behavior', () => {
  it('keeps an unsubmitted resource input and a copy-once token across pages', async () => {
    stubFetch(false)
    renderSettings()
    fireEvent.click(screen.getByRole('link', { name: 'API tokens' }))
    const name = await screen.findByPlaceholderText(/What will hold it/)
    fireEvent.change(name, { target: { value: 'local client' } })
    fireEvent.click(screen.getByRole('link', { name: 'Preferences' }))
    fireEvent.click(screen.getByRole('link', { name: 'API tokens' }))
    expect((screen.getByPlaceholderText(/What will hold it/) as HTMLInputElement).value).toBe(
      'local client',
    )
    fireEvent.click(screen.getByRole('button', { name: 'mint' }))
    const secret = await screen.findByLabelText('personal access token')
    fireEvent.click(screen.getByRole('link', { name: 'Preferences' }))
    fireEvent.click(screen.getByRole('link', { name: 'API tokens' }))
    expect(screen.getByLabelText('personal access token')).toBe(secret)
    expect((secret as HTMLInputElement).value).toBe('test-copy-once-token')
    expect(patched).toEqual([])
  })

  it('blocks duplicate shortcut saves while a request is pending', async () => {
    stubFetch(false)
    let finish!: (settings: PersonalSettings) => void
    const update = vi.spyOn(api, 'updatePersonalSettings').mockReturnValue(
      new Promise((resolve) => {
        finish = resolve
      }),
    )
    renderSettings()
    const timezone = await screen.findByRole('combobox', { name: 'Timezone' })
    fireEvent.change(timezone, { target: { value: 'Europe/Madrid' } })
    fireEvent.keyDown(timezone, { key: 'Enter', ctrlKey: true })
    fireEvent.keyDown(timezone, { key: 'Enter', ctrlKey: true })
    expect(update).toHaveBeenCalledTimes(1)
    expect(update).toHaveBeenCalledWith({ timezone: 'Europe/Madrid' })
    await act(async () => {
      finish({ ...defaultPreferences, timezone: 'Europe/Madrid' })
    })
    expect(
      (screen.getByRole('button', { name: 'Save changes' }) as HTMLButtonElement).disabled,
    ).toBe(true)
  })

  it('does not bypass model credential validation through the save shortcut', async () => {
    stubFetch(false)
    renderSettings()
    fireEvent.click(screen.getByRole('link', { name: 'Instructions' }))
    const harness = await screen.findByLabelText('Harness')
    fireEvent.change(harness, { target: { value: 'codex' } })
    fireEvent.keyDown(harness, { key: 'Enter', ctrlKey: true })
    expect(
      (screen.getByRole('button', { name: 'Save changes' }) as HTMLButtonElement).disabled,
    ).toBe(true)
    expect(patched).toEqual([])
  })

  it('lists the settings in the phone drawer and focuses the heading of the chosen one', async () => {
    stubFetch(false)
    renderSettings('/settings/personal', 'admin', 375)
    fireEvent.click(screen.getByRole('button', { name: 'Open navigation' }))
    const drawer = screen.getByRole('dialog', { name: 'Druks navigation' })
    expect(within(drawer).getByRole('link', { name: settingsLink, current: 'page' })).toBeTruthy()
    const column = within(within(drawer).getByRole('navigation', { name: 'Settings' }))
    expect(column.getAllByRole('link')).toHaveLength(10)
    fireEvent.click(column.getByRole('link', { name: 'Instructions' }))
    const heading = await screen.findByRole('heading', { name: 'Instructions' })
    expect(document.activeElement).toBe(heading)
    expect(drawer.hasAttribute('open')).toBe(false)
  })
})

describe('App file settings', () => {
  beforeEach(() => {
    vi.spyOn(api, 'listApps').mockResolvedValue([{
      name: 'field_notes', description: '', icon: 'notebook', builtin: false, subjectTypes: [], hasFrontend: false, hasAppFile: true,
      navigation: [], pages: [], operations: [],
    }])
  })

  it('puts Details first and keeps Options at the settings address', async () => {
    const app = {
      ...appSettings.apps[2]!,
      bot: 'field_notes.bot',
      botAccess: 'public' as const,
      instructions: [{ ...coder, name: 'field_notes.write' }, { ...coder, name: 'field_notes.bot' }],
    }
    stubFetch(true, undefined, { ...appSettings, apps: [app], channels: ['call'] })
    vi.spyOn(api, 'readWorkflowMap').mockResolvedValue({ 'App:field_notes': fieldNotes })
    renderSettings('/apps/field_notes/settings/details')
    const tabs = within(await screen.findByRole('navigation', { name: 'App settings sections' }))
    expect(tabs.getAllByRole('link').map((link) => [link.textContent, link.getAttribute('href')])).toEqual([
      ['Details', '/apps/field_notes/settings/details'],
      ['Options', '/apps/field_notes/settings'],
      ['Instructions', '/apps/field_notes/settings/instructions'],
      ['Bots', '/apps/field_notes/settings/bots'],
      ['Channels', '/apps/field_notes/settings/channels'],
    ])
    expect(tabs.getByRole('link', { current: 'page' }).textContent).toBe('Details')
    fireEvent.click(tabs.getByRole('link', { name: 'Options' }))
    await screen.findByLabelText('Notebook')
    expect(tabs.getByRole('link', { current: 'page' }).textContent).toBe('Options')
  })

  it('keeps Instructions open at the settings address when the app has no options', async () => {
    const app = { ...appSettings.apps[2]!, settings: [], instructions: [{ ...coder, name: 'field_notes.write' }] }
    stubFetch(true, undefined, { ...appSettings, apps: [app] })
    vi.spyOn(api, 'readWorkflowMap').mockResolvedValue({ 'App:field_notes': fieldNotes })
    renderSettings('/apps/field_notes/settings')
    const tabs = within(await screen.findByRole('navigation', { name: 'App settings sections' }))
    expect(tabs.getAllByRole('link').map((link) => link.textContent)).toEqual(['Details', 'Instructions'])
    expect(tabs.getByRole('link', { current: 'page' }).textContent).toBe('Instructions')
    expect(await screen.findByRole('region', { name: 'coder' })).toBeTruthy()
  })

  it('shows Details without a tab row when the file has no controls', async () => {
    stubFetch(true, undefined, { ...appSettings, apps: [{ ...appSettings.apps[2]!, settings: [] }] })
    vi.spyOn(api, 'readWorkflowMap').mockResolvedValue({ 'App:field_notes': fieldNotes })
    renderSettings('/apps/field_notes/settings')
    await screen.findByRole('heading', { name: 'Setup' })
    expect(screen.queryByRole('navigation', { name: 'App settings sections' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Save changes' })).toBeNull()
  })

  it('opens the App file for reading from the pencil beside the title', async () => {
    stubFetch()
    vi.spyOn(api, 'readWorkflowMap').mockResolvedValue({ 'App:field_notes': fieldNotes })
    renderSettings('/apps/field_notes/settings/details')
    const edit = await screen.findByRole('link', { name: 'Edit the file' })
    expect(edit.getAttribute('href')).toBe('/workflows/edit?file=field-notes.yaml')
    fireEvent.click(edit)
    await screen.findByText('field_notes', { exact: false })
    expect(screen.queryByRole('textbox')).toBeNull()
  })

  it('names the app over the title, with no gear, when the app has a column', async () => {
    stubFetch()
    vi.spyOn(api, 'listApps').mockResolvedValue([{
      name: 'field_notes', description: '', icon: 'notebook', builtin: false, subjectTypes: [], hasFrontend: false, hasAppFile: true,
      navigation: [['/field_notes', 'Overview'], ['/field_notes/authors', 'Authors']], pages: [], operations: [],
    }])
    vi.spyOn(api, 'readWorkflowMap').mockResolvedValue({ 'App:field_notes': fieldNotes })
    renderSettings('/apps/field_notes/settings/details')
    const path = within(await screen.findByRole('navigation', { name: 'App path' }))
    expect(path.getByRole('link', { name: 'Field Notes' }).getAttribute('href')).toBe('/field_notes')
    expect(path.queryByRole('link', { name: 'Field Notes app settings' })).toBeNull()
  })

  it('shows what starts each workflow and counts the workflows', async () => {
    stubFetch()
    const workflow = { record: 'Note', timezone: 'UTC', steps: {}, uses: [], live: 0 }
    vi.spyOn(api, 'readWorkflowMap').mockResolvedValue({
      'App:field_notes': {
        ...fieldNotes, records: { Note: ['title', 'archive_at'] },
        workflows: [
          { ...workflow, name: 'read_note', runs: { onRecordAdd: true, onDemand: true } },
          { ...workflow, name: 'tag_note', runs: { onRecordAdd: true, onRecordChange: ['Note.title', 'Note.text'] } },
          { ...workflow, name: 'send_note', runs: { onDemand: true } },
          { ...workflow, name: 'archive', scheduleLabel: 'archive date', runs: { onSchedule: 'archive_at' } },
          { ...workflow, name: 'count_notes', runs: { onSchedule: '0 9 * * *', onRecordChange: ['Tag.name'] } },
          { ...workflow, name: 'keep', runs: {} },
        ],
      },
    })
    renderSettings('/apps/field_notes/settings/details')
    const workflows = within((await screen.findByRole('heading', { name: 'Workflows inside 6' })).closest('section')!)
    for (const [name, start] of [
      ['Read note', 'On each new Note, or when a person starts it'],
      ['Tag note', 'On each new Note, or on each change of Note'],
      ['Send note', 'Only when a person starts it'],
      ['Archive', 'At the archive date of each Note'],
      ['Count notes', 'On each change of Tag, or every day at 09:00 (UTC)'],
      ['Keep', 'Nothing starts it'],
    ] as const) {
      const row = workflows.getByText(name).closest('li')!
      expect(within(row).getByText(start)).toBeTruthy()
    }
  })

  it('lists the fields of each record with both counts', async () => {
    stubFetch()
    vi.spyOn(api, 'readWorkflowMap').mockResolvedValue({
      'App:field_notes': { ...fieldNotes, records: { Note: ['title', 'text'], Author: ['name'] } },
    })
    renderSettings('/apps/field_notes/settings/details')
    const records = within((await screen.findByRole('heading', { name: 'Records 2' })).closest('section')!)
    const [note, author] = records.getAllByRole('listitem')
    expect(within(note!).getByText('Note')).toBeTruthy()
    expect(within(note!).getByText('title, text')).toBeTruthy()
    expect(within(note!).getByText('2 fields')).toBeTruthy()
    expect(within(author!).getByText('Author')).toBeTruthy()
    expect(within(author!).getByText('name')).toBeTruthy()
    expect(within(author!).getByText('1 field')).toBeTruthy()
    expect(screen.getByText('A record is a table')).toBeTruthy()
  })

  it('shows the agent, one sign-in note for the services and the file in Setup', async () => {
    stubFetch()
    const service = { ...fieldNotes, kind: 'Service' as const, file: null, hasSignIn: true }
    vi.spyOn(api, 'readWorkflowMap').mockResolvedValue({
      'App:field_notes': { ...fieldNotes, uses: ['Agent:writer', 'Service:mail', 'Service:calendar'] },
      'Agent:writer': { ...fieldNotes, kind: 'Agent', name: 'writer', title: 'Team writer', agentId: 'writer', file: null },
      'Service:mail': { ...service, name: 'mail', title: 'Mail' },
      'Service:calendar': { ...service, name: 'calendar', title: 'Calendar' },
    })
    renderSettings('/apps/field_notes/settings/details')
    const setup = within((await screen.findByRole('heading', { name: 'Setup' })).closest('section')!)
    expect(setup.getByRole('link', { name: 'Team writer' }).getAttribute('href')).toBe('/agents/writer')
    expect(setup.getByText('Mail')).toBeTruthy()
    expect(setup.getByText('Calendar')).toBeTruthy()
    expect(setup.getByText('With the sign-in of each person')).toBeTruthy()
    expect(setup.getByText('field-notes.yaml')).toBeTruthy()
    expect(await setup.findByText('2 lines · changed 9 days ago')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Show the file' }))
    expect(screen.getByText('field_notes', { exact: false })).toBeTruthy()
  })

  it('keeps the sign-in with its service when another service uses a saved key', async () => {
    stubFetch()
    const service = { ...fieldNotes, kind: 'Service' as const, file: null, isConnected: true }
    vi.spyOn(api, 'readWorkflowMap').mockResolvedValue({
      'App:field_notes': { ...fieldNotes, uses: ['Service:mail', 'Service:calendar'] },
      'Service:mail': { ...service, name: 'mail', title: 'Mail', hasSignIn: true },
      'Service:calendar': { ...service, name: 'calendar', title: 'Calendar' },
    })
    renderSettings('/apps/field_notes/settings/details')
    const setup = within((await screen.findByRole('heading', { name: 'Setup' })).closest('section')!)
    const mail = setup.getByRole('link', { name: 'Mail' })
    const calendar = setup.getByRole('link', { name: 'Calendar' })
    expect(mail.nextElementSibling?.textContent).toBe('With the sign-in of each person')
    expect(calendar.nextElementSibling?.textContent).toBe('The key is saved')
  })
})

describe('canonical app settings', () => {
  it('removes the central index and its navigation and search destination', async () => {
    stubFetch(false)
    renderSettings('/settings/apps')

    expect(await screen.findByText('No settings page matches this address.')).toBeTruthy()
    const navigation = within(screen.getByRole('navigation', { name: 'Settings' }))
    expect(navigation.queryByText('Apps')).toBeNull()
    expect(navigation.queryByRole('link', { name: 'App settings' })).toBeNull()
    expect(screen.queryByRole('heading', { name: 'App settings' })).toBeNull()
    expect(navigation.queryByRole('link', { name: 'Field Notes' })).toBeNull()

    fireEvent.change(screen.getByLabelText('Search settings'), {
      target: { value: 'app settings' },
    })
    const results = within(screen.getByLabelText('Settings search results'))
    expect(results.queryByRole('link', { name: 'App settings Apps · Section' })).toBeNull()
    fireEvent.click(results.getByRole('link', { name: 'Field Notes App settings · Section' }))
    expect(await screen.findByLabelText('Notebook')).toBeTruthy()
    expect(window.location.pathname).toBe('/apps/field_notes/settings')
  })

  it('shows a load failure with Retry on a direct app settings link', async () => {
    stubFetch(false)
    vi.spyOn(api, 'getAppSettings')
      .mockRejectedValueOnce(new Error('Offline'))
      .mockResolvedValue(appSettings)
    renderSettings('/apps/field_notes/settings')
    expect(await screen.findByRole('alert')).toHaveProperty(
      'textContent',
      'Could not load settings. Try again',
    )
    expect(screen.queryByText('No settings page matches this address.')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await screen.findByLabelText('Notebook')
  })

  it('keeps the loading state until the app settings lookup completes', async () => {
    stubFetch(false)
    let resolveSettings!: (value: typeof appSettings) => void
    vi.spyOn(api, 'getAppSettings').mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveSettings = resolve
        }),
    )
    renderSettings('/apps/field_notes/settings')
    expect(await screen.findByText('Loading app settings…')).toBeTruthy()
    expect(screen.queryByText('No settings page matches this address.')).toBeNull()
    await act(async () => resolveSettings(appSettings))
    await screen.findByLabelText('Notebook')
  })

  it.each([
    { hasInstructions: true, hasBot: false, channels: ['whatsapp'], tabs: [] },
    { hasInstructions: false, hasBot: true, channels: ['whatsapp'], tabs: ['Bots', 'Channels'] },
    { hasInstructions: true, hasBot: true, channels: ['whatsapp'], tabs: ['Instructions', 'Bots', 'Channels'] },
    { hasInstructions: true, hasBot: true, channels: [], tabs: ['Instructions', 'Bots'] },
    { hasInstructions: false, hasBot: false, channels: ['whatsapp'], tabs: [] },
  ])('shows settings tabs for instructions=$hasInstructions, bot=$hasBot, and channels=$channels', async ({ hasInstructions, hasBot, channels, tabs }) => {
    const helpdesk = {
      ...appSettings.apps[2]!,
      name: 'helpdesk',
      description: 'Helpdesk settings',
      bot: hasBot ? 'helpdesk.bot' : null,
      botAccess: hasBot ? 'public' as const : null,
      instructions: [
        ...(hasInstructions ? [{ ...coder, name: 'helpdesk.coder' }] : []),
        ...(hasBot ? [{ ...coder, name: 'helpdesk.bot', label: 'bot' }] : []),
      ],
      settings: hasInstructions || hasBot ? [] : appSettings.apps[2]!.settings,
    }
    stubFetch(true, undefined, { ...appSettings, apps: [...appSettings.apps, helpdesk], channels })
    renderSettings('/apps/helpdesk/settings')
    if (hasInstructions) {
      expect(await screen.findByRole('region', { name: 'coder' })).toBeTruthy()
      expect(screen.queryByRole('region', { name: 'bot' })).toBeNull()
    }
    if (hasBot) {
      const navigation = within(await screen.findByRole('navigation', { name: 'App settings sections' }))
      expect(navigation.getAllByRole('link').map((link) => link.textContent)).toEqual(tabs)
      expect(navigation.getByRole('link', { name: tabs[0] }).getAttribute('aria-current')).toBe('page')
      fireEvent.click(navigation.getByRole('link', { name: 'Bots' }))
      expect(await screen.findByRole('region', { name: 'bot' })).toBeTruthy()
      expect(screen.queryByRole('region', { name: 'coder' })).toBeNull()
      if (channels.length) {
        fireEvent.click(navigation.getByRole('link', { name: 'Channels' }))
        expect(await screen.findByRole('heading', { name: 'WhatsApp numbers' })).toBeTruthy()
        expect(window.location.pathname).toBe('/apps/helpdesk/settings/channels')
      }
    } else {
      if (!hasInstructions) await screen.findByLabelText('Notebook')
      expect(screen.queryByRole('navigation', { name: 'App settings sections' })).toBeNull()
    }
  })

  it('does not create settings destinations for apps without controls', async () => {
    stubFetch(false)
    vi.spyOn(api, 'getPersonalSettings').mockResolvedValue({ ...defaultPreferences, dockApps: ['software_factory'] })
    vi.spyOn(api, 'getAppSettings').mockResolvedValue({
      ...appSettings,
      apps: appSettings.apps.filter((entry) => entry.name !== 'software_factory'),
    })
    renderSettings('/events')
    await screen.findByRole('heading', { name: 'Current work' })
    const appLink = await screen.findByRole('link', { name: 'Software Factory' })
    fireEvent.click(appLink)
    await waitFor(() => expect(window.location.pathname).toBe('/software_factory'))
    expect(screen.queryByRole('navigation', { name: 'Software Factory pages' })).toBeNull()
    expect(screen.queryByRole('link', { name: 'Software Factory app settings' })).toBeNull()
  })

  it('saves a workflow cadence through the app settings route', async () => {
    const settings = structuredClone(appSettings)
    settings.apps.find((app) => app.name === 'field_notes')!.workflows = [
      {
        kind: 'field_notes.sweep',
        fields: [
          {
            name: 'schedule',
            label: 'Cadence',
            help: '',
            type: 'cron',
            value: '0 0 * * *',
            default: '0 0 * * *',
            choices: null, choiceDetails: {},
            section: '',
            visibleWhenField: '',
            visibleWhenValues: [],
            secretSet: null,
            multiline: false,
            overridden: false,
            managed: false,
          },
        ],
      },
    ]
    stubFetch(false, {}, settings)
    renderSettings('/apps/field_notes/settings')
    const cadence = (await screen.findByLabelText('Cadence')) as HTMLSelectElement
    expect(cadence.value).toBe('0 0 * * *')
    fireEvent.change(cadence, { target: { value: '0 * * * *' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(screen.getByText('Saved')).toBeTruthy())
    const request = vi
      .mocked(fetch)
      .mock.calls.find(
        ([url, init]) => String(url) === '/api/settings/apps' && init?.method === 'PATCH',
      )!
    expect(JSON.parse(String(request[1]!.body))).toEqual({
      appSettings: {},
      workflowSettings: { 'field_notes.sweep': { schedule: '0 * * * *' } },
    })
  })

  it('finds a section and an app field by label', async () => {
    stubFetch(false)
    renderSettings('/settings/providers')
    fireEvent.change(await screen.findByLabelText('Search settings'), {
      target: { value: 'notebook' },
    })
    const results = screen.getByLabelText('Settings search results')
    expect(within(results).getByRole('link', { name: /Notebook/ }).getAttribute('href')).toBe(
      '/apps/field_notes/settings?field=app.field_notes.notebook',
    )
    expect(within(results).getByText('Field Notes · Field')).toBeTruthy()
    fireEvent.change(screen.getByLabelText('Search settings'), { target: { value: 'mcp' } })
    expect(within(results).getByRole('link', { name: /MCP/ }).getAttribute('href')).toBe(
      '/settings/mcp',
    )
  })

  it.each(['instructions', 'bots'])('does not show an empty %s page for an app that only declares options', async (tab) => {
    stubFetch(false)
    renderSettings(`/apps/field_notes/settings/${tab}`)
    expect(await screen.findByText('No settings page matches this address.')).toBeTruthy()
    expect(screen.queryByLabelText('Notebook')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Save changes' })).toBeNull()
  })

  it('keeps Options, Instructions, and Bots drafts together and sends only that app', async () => {
    const settings = structuredClone(appSettings)
    const factory = settings.apps[0]!
    factory.bot = 'software_factory.bot'
    factory.botAccess = 'public'
    factory.instructions.push({ ...coder, name: factory.bot, label: 'bot' })
    stubFetch(false, undefined, settings)
    renderSettings('/apps/software_factory/settings')
    await screen.findByLabelText('Tracker')
    fireEvent.change(screen.getByLabelText('Trigger status'), {
      target: { value: 'Agent Queue' },
    })
    fireEvent.click(screen.getByRole('link', { name: 'Instructions' }))
    fireEvent.change(await screen.findByRole('combobox', { name: /^effort for / }), { target: { value: 'low' } })
    fireEvent.click(screen.getByRole('link', { name: 'Bots' }))
    fireEvent.change(await screen.findByRole('combobox', { name: /^effort for / }), { target: { value: 'medium' } })
    fireEvent.click(screen.getByRole('link', { name: 'Options' }))
    expect((screen.getByLabelText('Trigger status') as HTMLInputElement).value).toBe(
      'Agent Queue',
    )
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() =>
      expect(
        (screen.getByRole('button', { name: 'Save changes' }) as HTMLButtonElement).disabled,
      ).toBe(true),
    )
    const patch = vi
      .mocked(fetch)
      .mock.calls.find(
        ([path, init]) => String(path) === '/api/settings/apps' && init?.method === 'PATCH',
      )
    expect(JSON.parse(String(patch?.[1]?.body))).toEqual({
      instructionEfforts: { 'software_factory.coder': 'low', 'software_factory.bot': 'medium' },
      appSettings: { software_factory: { trigger_status: 'Agent Queue' } },
      workflowSettings: {},
    })
    expect(patched).toEqual([])
    expect(screen.getByRole('status').textContent).toBe('Saved')
    expect((screen.getByLabelText('Trigger status') as HTMLInputElement).value).toBe(
      'Agent Queue',
    )
    fireEvent.click(screen.getByRole('link', { name: 'Instructions' }))
    const savedEffort = await screen.findByRole('combobox', { name: /^effort for / }) as HTMLSelectElement
    expect(savedEffort.value).toBe('low')
    fireEvent.click(screen.getByRole('link', { name: 'Bots' }))
    expect((await screen.findByRole('combobox', { name: /^effort for / }) as HTMLSelectElement).value).toBe('medium')
  })

  it('asks before leaving a dirty app and keeps its draft after Stay', async () => {
    stubFetch(false)
    renderSettings('/apps/field_notes/settings')
    fireEvent.change(await screen.findByLabelText('Notebook'), { target: { value: 'travel' } })
    fireEvent.click(screen.getByRole('link', { name: 'Inbox' }))
    const dialog = screen.getByRole('dialog', { name: 'Save your changes?' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Stay' }))
    expect(window.location.pathname).toBe('/apps/field_notes/settings')
    expect((screen.getByLabelText('Notebook') as HTMLInputElement).value).toBe('travel')
    fireEvent.click(screen.getByRole('link', { name: 'Inbox' }))
    fireEvent.click(
      within(screen.getByRole('dialog', { name: 'Save your changes?' })).getByRole('button', {
        name: 'Discard',
      }),
    )
    await screen.findByRole('link', { name: 'Inbox', current: 'page' })
    expect(window.location.pathname).toBe('/')
    expect(vi.mocked(fetch).mock.calls.some(([, init]) => init?.method === 'PATCH')).toBe(false)
  })

  it('guards the shared-to-app context change and opens the canonical page after Save', async () => {
    stubFetch(false)
    renderSettings()
    fireEvent.change(await screen.findByLabelText('Timezone'), {
      target: { value: 'Europe/Madrid' },
    })
    fireEvent.change(screen.getByLabelText('Search settings'), {
      target: { value: 'field notes' },
    })
    const destination = await screen.findByRole('link', { name: 'Field Notes App settings · Section' })
    expect(destination.getAttribute('href')).toBe('/apps/field_notes/settings')
    fireEvent.click(destination)
    expect(window.location.pathname).toBe('/settings/personal')
    fireEvent.click(
      within(screen.getByRole('dialog', { name: 'Save your changes?' })).getByRole('button', {
        name: 'Save',
      }),
    )
    await screen.findByLabelText('Notebook')
    expect(window.location.pathname).toBe('/apps/field_notes/settings')
    expect(personalPatched).toEqual([{ timezone: 'Europe/Madrid' }])
    expect(screen.queryByRole('navigation', { name: 'App settings sections' })).toBeNull()
  })

  it('restores app settings from shared settings and guards new edits after return', async () => {
    stubFetch(false)
    renderSettings('/apps/software_factory/settings/instructions')
    await screen.findByRole('link', { name: 'Back to Software Factory' })
    fireEvent.click(screen.getByRole('link', { name: 'Shared defaults' }))
    await screen.findByRole('heading', { name: 'Instructions' })
    await act(async () => window.history.back())
    await screen.findByText('coder')
    expect(window.location.pathname).toBe('/apps/software_factory/settings/instructions')
    fireEvent.click(screen.getByRole('link', { name: 'Options' }))
    fireEvent.change(screen.getByLabelText('Trigger status'), {
      target: { value: 'Agent Queue' },
    })
    fireEvent.click(screen.getByRole('link', { name: 'Shared defaults' }))
    expect(screen.getByRole('dialog', { name: 'Save your changes?' })).toBeTruthy()
  })
})

describe('settings resource read failures', () => {
  it.each(['failed', 'pending'] as const)(
    'saves Preferences while execution reads are %s',
    async (state) => {
      stubFetch(false)
      for (const method of [
        'getSettings', 'getAppSettings', 'providerCatalogs', 'providerSubscriptions',
        'providerKeys', 'providers', 'harnesses', 'accounts',
      ] as const) {
        const request = vi.spyOn(api, method)
        if (state === 'failed') request.mockRejectedValue(new Error('Offline'))
        else request.mockImplementation(() => new Promise<never>(() => {}))
      }
      renderSettings('/settings/personal')
      fireEvent.change(await screen.findByRole('combobox', { name: 'Timezone' }), {
        target: { value: 'Europe/Madrid' },
      })
      fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
      await waitFor(() => expect(personalPatched).toEqual([{ timezone: 'Europe/Madrid' }]))
      expect(await screen.findByText('Saved')).toBeTruthy()
      expect(screen.queryByRole('alert')).toBeNull()
      expect(patched).toEqual([])
    },
  )

  it('retries a failed Preferences read without blocking Instructions', async () => {
    stubFetch(false)
    const original = api.getPersonalSettings
    const request = vi.spyOn(api, 'getPersonalSettings').mockRejectedValue(new Error('Offline'))
    renderSettings('/settings/personal')
    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toContain('Could not load preferences.')
    expect(screen.queryByRole('combobox', { name: 'Timezone' })).toBeNull()
    fireEvent.click(screen.getByRole('link', { name: 'Instructions' }))
    expect(await screen.findByRole('heading', { name: 'Default execution' })).toBeTruthy()
    fireEvent.click(screen.getByRole('link', { name: 'Preferences' }))
    request.mockImplementation(original)
    fireEvent.click(within(screen.getByRole('alert')).getByRole('button', { name: 'Try again' }))
    expect(await screen.findByRole('combobox', { name: 'Timezone' })).toBeTruthy()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('saves shared execution defaults while Preferences is pending', async () => {
    stubFetch(false)
    vi.spyOn(api, 'getPersonalSettings').mockImplementation(() => new Promise<never>(() => {}))
    renderSettings('/settings/instructions')
    fireEvent.change(await screen.findByRole('combobox', { name: 'Effort' }), {
      target: { value: 'low' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    expect(await screen.findByText('Saved')).toBeTruthy()
    expect(patched).toEqual([{ defaultEffort: 'low' }])
    expect(personalPatched).toEqual([])
  })

  it('uses a newly saved directory catalog in Instructions without remounting Settings', async () => {
    stubFetch(false)
    const originalFetch = fetch
    let keySaved = false
    const key = {
      provider: 'cerebras',
      keyTail: 'test',
      updatedBy: {
        id: 'acc-1',
        username: 'test@example.invalid',
        isDefault: true,
        role: 'admin',
      },
      updatedAt: '2026-09-05T08:00:00Z',
      settings: {},
    }
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
        const path = String(input)
        if (path === '/api/providers/cerebras/key' && init?.method === 'POST') {
          keySaved = true
          return new Response(JSON.stringify(key), { status: 200 })
        }
        if (keySaved && path === '/api/providers/keys')
          return new Response(JSON.stringify([key]), { status: 200 })
        if (keySaved && path === '/api/providers/catalogs')
          return new Response(
            JSON.stringify([
              ...providerCatalogs,
              {
                provider: 'cerebras',
                label: 'Cerebras',
                billing: 'api_key',
                fetchedAt: '2026-09-05T09:00:00Z',
                models: [{ id: 'cerebras/gpt-oss-120b', label: 'GPT OSS 120B' }],
              },
            ]),
            { status: 200 },
          )
        return originalFetch(input, init)
      }),
    )
    renderSettings('/settings/providers')
    fireEvent.click(await screen.findByRole('button', { name: 'Add provider' }))
    fireEvent.change(screen.getByLabelText('Add provider'), { target: { value: 'cerebras' } })
    fireEvent.click(await screen.findByRole('button', { name: /^Cerebras/ }))
    const resource = within(screen.getByRole('article', { name: 'Cerebras' }))
    fireEvent.click(resource.getByRole('button', { name: 'Add API key' }))
    fireEvent.change(resource.getByLabelText('API key'), { target: { value: 'local-test-key' } })
    fireEvent.click(resource.getByRole('button', { name: 'Save' }))
    await resource.findByText(/1 model · Catalog fetched/)
    fireEvent.click(screen.getByRole('link', { name: 'Instructions' }))
    fireEvent.change(await screen.findByLabelText('Harness'), { target: { value: 'opencode' } })
    fireEvent.click(screen.getByRole('button', { name: /^Model:/ }))
    expect((within(await screen.findByRole('dialog', { name: 'Model choices' })).getByRole('button', { name: /GPT OSS 120B/ }) as HTMLButtonElement).disabled).toBe(false)
  })

  it('lets an app integer be cleared, replaced, and saved as an integer', async () => {
    const settings = structuredClone(appSettings)
    const field = settings.apps.find((app) => app.name === 'field_notes')!.settings[0]!
    Object.assign(field, {
      name: 'board_size',
      label: 'Board size',
      type: 'int',
      value: 50,
      default: 50,
    })
    stubFetch(false, {}, settings)
    renderSettings('/apps/field_notes/settings')
    const input = (await screen.findByLabelText('Board size')) as HTMLInputElement
    fireEvent.change(input, { target: { value: '' } })
    expect(input.value).toBe('')
    fireEvent.change(input, { target: { value: '53' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(screen.getByText('Saved')).toBeTruthy())
    const request = vi
      .mocked(fetch)
      .mock.calls.find(
        ([url, init]) => String(url) === '/api/settings/apps' && init?.method === 'PATCH',
      )!
    expect(JSON.parse(String(request[1]!.body))).toEqual({
      appSettings: { field_notes: { board_size: 53 } },
      workflowSettings: {},
    })
    expect(input.value).toBe('53')
  })

  it.each([
    'providerCatalogs',
    'providerSubscriptions',
    'providerKeys',
    'providers',
    'harnesses',
    'accounts',
  ] as const)(
    'shows a failed %s read on Instructions and retries without false choices',
    async (method) => {
      stubFetch(false)
      const original = api[method]
      const request = vi
        .spyOn(api, method)
        .mockRejectedValueOnce(new Error('Offline'))
        .mockImplementation(original)
      renderSettings('/settings/instructions')
      const alert = await screen.findByRole('alert')
      expect(alert.textContent).toContain('Could not load execution settings.')
      expect(screen.queryByText(/Choose a model with a connected credential/)).toBeNull()
      expect(screen.queryByLabelText('Unattended runs use')).toBeNull()
      fireEvent.click(within(alert).getByRole('button', { name: 'Try again' }))
      await screen.findByText('Default execution')
      expect(screen.queryByRole('alert')).toBeNull()
      expect(request).toHaveBeenCalledTimes(2)
    },
  )

  it('shows a key that another tab added when this tab shows again', async () => {
    stubFetch()
    vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })))
    vi.spyOn(api, 'providerKeys').mockResolvedValueOnce([]).mockResolvedValue([
      { provider: 'groq', keyTail: '4f2a', updatedBy: null, updatedAt: '2026-09-05T08:00:00Z', settings: {}, managed: false },
    ])
    window.history.replaceState(null, '', '/settings/providers')
    const account = { id: 'operator', username: signedInUsername, isDefault: true, role: 'admin' as const }
    render(<AuthedApp identity={{ authMode: 'none', account, onboardingConversationId: null, onboardingStepsDone: null, onboardedAt: null }} />)
    await screen.findByRole('article', { name: 'Anthropic' })
    expect(screen.queryByRole('article', { name: 'Groq' })).toBeNull()

    fireEvent(window, new Event('visibilitychange'))

    expect(await screen.findByRole('article', { name: 'Groq' })).toBeTruthy()
  })

  it('keeps Instructions when a later read of the keys fails', async () => {
    stubFetch()
    const keys = vi.spyOn(api, 'providerKeys').mockResolvedValueOnce([]).mockRejectedValue(new Error('Offline'))
    renderSettings('/settings/instructions')
    await screen.findByText('Default execution')

    fireEvent(window, new Event('visibilitychange'))
    await waitFor(() => expect(keys).toHaveBeenCalledTimes(2))
    await act(async () => { await new Promise((resolve) => setTimeout(resolve)) })

    expect(screen.getByText('Default execution')).toBeTruthy()
  })

  it('gates app Instructions on failed model reads and retains its Options draft', async () => {
    stubFetch(false)
    vi.spyOn(api, 'providerCatalogs').mockRejectedValue(new Error('Offline'))
    renderSettings('/apps/software_factory/settings')
    fireEvent.change(await screen.findByLabelText('Trigger status'), {
      target: { value: 'Draft Queue' },
    })
    fireEvent.click(screen.getByRole('link', { name: 'Instructions' }))
    expect(await screen.findByRole('alert')).toHaveProperty(
      'textContent',
      'Could not load execution settings. Try again',
    )
    expect(screen.queryByText('coder')).toBeNull()
    fireEvent.click(screen.getByRole('link', { name: 'Options' }))
    expect((screen.getByLabelText('Trigger status') as HTMLInputElement).value).toBe(
      'Draft Queue',
    )
  })

  it.each([
    ['connections', 'services', 'connections'],
    ['skills', 'skillCollections', 'skill collections'],
    ['mcp', 'mcpServers', 'MCP'],
    ['api-tokens', 'pats', 'API tokens'],
  ] as const)(
    'retries a failed %s read from %s without claiming an empty result',
    async (section, method, label) => {
      stubFetch(false)
      vi.spyOn(api, 'mcpServerDirectory').mockResolvedValue([])
      const request = vi
        .spyOn(api, method)
        .mockRejectedValueOnce(new Error('Offline'))
        .mockResolvedValue([])
      renderSettings(`/settings/${section}`)
      const alert = await screen.findByRole('alert')
      expect(alert.textContent).toContain(`Could not load ${label}.`)
      if (method === 'services')
        expect(screen.queryByText('No services yet')).toBeNull()
      if (method === 'skillCollections')
        expect(screen.queryByText('No collections yet. Import one below.')).toBeNull()
      fireEvent.click(within(alert).getByRole('button', { name: 'Try again' }))
      await waitFor(() => expect(screen.queryByRole('alert')).toBeNull())
      expect(request).toHaveBeenCalledTimes(2)
    },
  )
})


function mockScroll() {
  const previousScroll = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView')
  const scroll = vi.fn()
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { value: scroll, configurable: true })
  onTestFinished(() => {
    if (previousScroll) Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', previousScroll)
    else delete (HTMLElement.prototype as Partial<HTMLElement>).scrollIntoView
  })
  return scroll
}

it('finds model defaults, agent and bot overrides, and timezone with working field focus', async () => {
  const settings = structuredClone(appSettings)
  const factory = settings.apps[0]!
  factory.bot = 'software_factory.bot'
  factory.botAccess = 'public'
  factory.instructions.push({ ...coder, name: factory.bot, label: 'bot' })
  stubFetch(false, undefined, settings)
  const scroll = mockScroll()
  renderSettings('/settings/personal')
  const search = await screen.findByLabelText('Search settings')
  fireEvent.change(search, { target: { value: 'model' } })
  const results = screen.getByLabelText('Settings search results')
  const defaultModel = within(results).getByRole('link', { name: 'Model Instructions · Field' })
  expect(within(results).getAllByRole('link').some((link) => link.getAttribute('href')?.includes('/settings/instructions?field=agent.'))).toBe(true)
  fireEvent.click(defaultModel)
  await waitFor(() => expect(document.activeElement?.getAttribute('aria-label')).toMatch(/^Model:/))
  fireEvent.change(screen.getByLabelText('Search settings'), { target: { value: 'timezone' } })
  fireEvent.click(screen.getByRole('link', { name: 'Timezone Preferences · Field' }))
  await waitFor(() => expect(document.activeElement?.id).toBe('personal-timezone'))
  expect(scroll).toHaveBeenCalled()
  fireEvent.change(screen.getByLabelText('Search settings'), { target: { value: 'model' } })
  const botModel = screen.getByRole('link', { name: 'Model · bot Software Factory · Field' })
  expect(botModel.getAttribute('href')).toBe('/apps/software_factory/settings/bots?field=agent.software_factory.bot.model')
  fireEvent.click(botModel)
  await waitFor(() => expect(document.activeElement?.closest('[data-setting]')?.getAttribute('data-setting')).toBe('agent.software_factory.bot.model'))
  expect(screen.queryByRole('region', { name: 'coder' })).toBeNull()
})


it.each(Object.values(SETTINGS_FIELDS))('opens the shared $label field from search', async (field) => {
  stubFetch(false)
  mockScroll()
  renderSettings('/settings/personal')
  fireEvent.change(await screen.findByLabelText('Search settings'), { target: { value: field.label } })
  const owner = field.section === 'personal' ? 'Preferences' : 'Instructions'
  fireEvent.click(await screen.findByRole('link', { name: `${field.label} ${owner} · Field` }))
  await waitFor(() => expect(document.activeElement?.closest('[data-setting]')?.getAttribute('data-setting')).toBe(field.field))
})

it('keeps focus on another field after saving defaults reached through search', async () => {
  stubFetch(false)
  const scroll = mockScroll()
  renderSettings('/settings/instructions?field=model')
  await waitFor(() => expect(document.activeElement?.getAttribute('aria-label')).toMatch(/^Model:/))
  const effort = screen.getByRole('combobox', { name: 'Effort' })
  fireEvent.change(effort, { target: { value: 'low' } })
  effort.focus()
  scroll.mockClear()
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([path, init]) => String(path) === '/api/settings' && init?.method === 'PATCH')).toBe(true))
  await waitFor(() => expect(screen.getByRole('status').textContent).toBe('Saved'))
  expect(document.activeElement).toBe(effort)
  expect(scroll).not.toHaveBeenCalled()
})

it('focuses the same search result on each click', async () => {
  stubFetch(false)
  const scroll = mockScroll()
  renderSettings('/settings/personal')
  fireEvent.click(screen.getByRole('button', { name: 'Show settings search' }))
  const search = await screen.findByLabelText('Search settings')
  for (let click = 0; click < 2; click++) {
    search.focus()
    fireEvent.change(search, { target: { value: 'timezone' } })
    expect(document.activeElement).toBe(search)
    scroll.mockClear()
    fireEvent.click(screen.getByRole('link', { name: 'Timezone Preferences · Field' }))
    await waitFor(() => expect(document.activeElement?.id).toBe('personal-timezone'))
    expect(scroll).toHaveBeenCalledTimes(1)
  }
})


it('closes a model menu on surrounding scroll or resize, but keeps internal scroll', async () => {
  stubFetch(false)
  renderSettings('/apps/software_factory/settings/instructions')
  const [model] = await screen.findAllByRole('button', { name: /^Model for / })
  fireEvent.click(model!)
  fireEvent.scroll(screen.getByRole('dialog', { name: /choices$/ }))
  expect(model!.getAttribute('aria-expanded')).toBe('true')
  fireEvent.scroll(screen.getByRole('main'))
  expect(model!.getAttribute('aria-expanded')).toBe('false')
  fireEvent.click(model!)
  expect(model!.getAttribute('aria-expanded')).toBe('true')
  fireEvent(window, new Event('resize'))
  expect(model!.getAttribute('aria-expanded')).toBe('false')
})

it('keeps focus on another agent field after saving an app reached through search', async () => {
  stubFetch(false)
  const scroll = mockScroll()
  renderSettings('/apps/software_factory/settings/instructions?field=agent.software_factory.coder.model')
  await waitFor(() => expect(document.activeElement?.closest('[data-setting]')?.getAttribute('data-setting')).toBe('agent.software_factory.coder.model'))
  fireEvent.change(screen.getByRole('combobox', { name: /^effort for / }), { target: { value: 'low' } })
  const harness = screen.getByRole('combobox', { name: /^harness for / })
  harness.focus()
  scroll.mockClear()
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([path, init]) => String(path) === '/api/settings/apps' && init?.method === 'PATCH')).toBe(true))
  await waitFor(() => expect(screen.getByRole('status').textContent).toBe('Saved'))
  expect(document.activeElement).toBe(harness)
  expect(scroll).not.toHaveBeenCalled()
})


it('shows the five preferences together even when the Slack bot has no channels', async () => {
  stubFetch()
  vi.spyOn(api, 'listNotificationChannels').mockResolvedValue([])
  renderSettings()

  const heading = await screen.findByRole('heading', { name: 'Preferences' })
  const header = heading.closest('header')!
  expect(header.querySelector('.lucide-sliders-horizontal')).toBeTruthy()
  expect(within(header).getByText('How Druks shows things to you, and where it sends your notifications.')).toBeTruthy()
  const notifications = await screen.findByRole('combobox', { name: 'Notifications' })
  expect(within(notifications).getByRole('option', { selected: true }).textContent).toBe('Slack direct message')
  const box = notifications.closest('.nv-prefs')!
  expect(Array.from(box.querySelectorAll('.nv-pref label'), (label) => label.textContent))
    .toEqual(['Timezone', 'Theme', 'Notifications', 'Chat model', 'Screen'])
})

it('omits Notifications from Preferences and search when Slack is disconnected', async () => {
  const { slack } = stubFetch()
  slack.connected = false
  const channels = vi.spyOn(api, 'listNotificationChannels')
  renderSettings()
  await screen.findByRole('combobox', { name: 'Timezone' })
  expect(screen.queryByRole('combobox', { name: 'Notifications' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Show settings search' }))
  fireEvent.change(screen.getByLabelText('Search settings'), { target: { value: 'notifications' } })
  expect(screen.getByText('No matching settings.')).toBeTruthy()
  expect(channels).not.toHaveBeenCalled()
})

it('saves a personal timezone and keeps execution controls in Instructions', async () => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-12-26T16:36:00Z'))
  onTestFinished(() => { vi.useRealTimers() })
  stubFetch()
  renderSettings('/settings/personal')
  const timezone = await screen.findByRole('combobox', { name: 'Timezone' })
  expect(screen.queryByRole('heading', { name: 'Default execution' })).toBeNull()
  expect(screen.queryByRole('combobox', { name: 'Effort' })).toBeNull()
  fireEvent.change(timezone, { target: { value: 'Europe/Madrid' } })
  expect(screen.getByText(/It is 17:36 there now\.$/)).toBeTruthy()
  expect(screen.queryByText(/now ·/)).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(personalPatched).toEqual([{ timezone: 'Europe/Madrid' }]))
  expect(patched).toEqual([])
  fireEvent.click(screen.getByRole('link', { name: 'Instructions' }))
  expect(await screen.findByRole('heading', { name: 'Default execution' })).toBeTruthy()
  expect((screen.getByRole('combobox', { name: 'Effort' }) as HTMLSelectElement).value).toBe('high')
  expect(screen.queryByRole('link', { name: 'General' })).toBeNull()
  fireEvent.change(screen.getByRole('combobox', { name: 'Effort' }), { target: { value: 'low' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(patched).toEqual([{ defaultEffort: 'low' }]))
  fireEvent.click(screen.getByRole('link', { name: 'Preferences' }))
  expect((await screen.findByRole('combobox', { name: 'Timezone' }) as HTMLSelectElement).value).toBe('Europe/Madrid')
})


it('saves a Slack channel as where the notifications go', async () => {
  stubFetch()
  renderSettings('/settings/personal')
  const notifications = await screen.findByRole('combobox', { name: 'Notifications' })
  expect((notifications as HTMLSelectElement).value).toBe('')
  await screen.findByRole('option', { name: '#alerts' })
  fireEvent.change(notifications, { target: { value: 'C1' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(personalPatched).toEqual([{ notificationChannelId: 'C1' }]))
})

it('lists the subscriptions that you connected, and saves a choice or a clear', async () => {
  stubFetch()
  vi.spyOn(api, 'getPersonalSettings').mockResolvedValue({
    timezone: 'UTC',
    theme: 'system',
    notificationChannelId: null,
    chatSubscription: 'openai',
    dockApps: null,
  })
  renderSettings('/settings/personal')
  const chatSubscription = await screen.findByRole('combobox', { name: 'Chat model' })
  // The stub connects only Claude. The ChatGPT subscription shows while your chats run on it.
  await screen.findByRole('option', { name: 'Your Claude plan' })
  expect((chatSubscription as HTMLSelectElement).value).toBe('openai')
  fireEvent.change(chatSubscription, { target: { value: 'anthropic' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() => expect(personalPatched).toEqual([{ chatSubscription: 'anthropic' }]))
  await waitFor(() => expect(screen.getByRole('status').textContent).toBe('Saved'))
  expect(screen.queryByRole('option', { name: 'Your ChatGPT plan' })).toBeNull()
  fireEvent.change(chatSubscription, { target: { value: '' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
  await waitFor(() =>
    expect(personalPatched).toEqual([{ chatSubscription: 'anthropic' }, { chatSubscription: null }]),
  )
  expect((chatSubscription as HTMLSelectElement).value).toBe('')
})

describe('Screen', () => {
  const request = vi.fn()
  const release = vi.fn()

  beforeEach(() => {
    stubFetch()
    release.mockReset().mockResolvedValue(undefined)
    request.mockReset().mockResolvedValue({ addEventListener: vi.fn(), release })
    vi.stubGlobal('navigator', { ...navigator, wakeLock: { request } })
  })

  it('keeps the screen on by default and resumes when the tab shows again', async () => {
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
    renderSettings()
    const choice = await screen.findByRole('combobox', { name: 'Screen' })
    expect(within(choice).getByRole('option', { selected: true }).textContent).toBe('Stays on')
    expect(request).toHaveBeenCalledWith('screen')
    await screen.findByText('Keep the screen on while Druks shows, in this browser. It is on now.')

    visibility.mockReturnValue('hidden')
    fireEvent(document, new Event('visibilitychange'))
    expect(screen.getByText(/It is off now\. The browser turns it off while the tab does not show\./)).toBeTruthy()
    visibility.mockReturnValue('visible')
    fireEvent(document, new Event('visibilitychange'))
    await screen.findByText(/It is on now\./)
    expect(request).toHaveBeenCalledTimes(2)
  })

  it('releases the screen at once and keeps the choice in this browser only', async () => {
    renderSettings()
    await screen.findByText(/It is on now\./)
    const choice = screen.getByRole('combobox', { name: 'Screen' })
    fireEvent.change(choice, { target: { value: 'off' } })
    expect(release).toHaveBeenCalledOnce()
    expect(screen.getByText(/It is off now\.$/)).toBeTruthy()
    expect(screen.getByRole('status').textContent).toBe('Saved')
    expect(personalPatched).toEqual([])

    cleanup()
    renderSettings()
    const saved = await screen.findByRole('combobox', { name: 'Screen' })
    expect(within(saved).getByRole('option', { selected: true }).textContent).toBe('Can turn off')
    expect(request).toHaveBeenCalledOnce()

    cleanup()
    vi.stubGlobal('localStorage', window.sessionStorage)
    renderSettings()
    await screen.findByText(/It is on now\./)
  })

  it('releases a lock granted after the person chose Can turn off', async () => {
    let grant!: () => void
    request.mockReturnValueOnce(new Promise((resolve) => {
      grant = () => resolve({ release })
    }))
    renderSettings()
    const choice = await screen.findByRole('combobox', { name: 'Screen' })
    fireEvent.change(choice, { target: { value: 'off' } })
    await act(async () => grant())
    expect(release).toHaveBeenCalledOnce()
    expect(screen.getByText(/It is off now\.$/)).toBeTruthy()
  })

  it('shows the cause of a refusal and tries again when the person selects Stays on', async () => {
    request.mockRejectedValueOnce(new Error('Low battery'))
    renderSettings()
    await screen.findByText(/The browser refused: Low battery/)
    const choice = screen.getByRole('combobox', { name: 'Screen' })
    fireEvent.change(choice, { target: { value: 'off' } })
    fireEvent.change(choice, { target: { value: 'on' } })
    await screen.findByText(/It is on now\./)
  })

  it('opens with storage refused and keeps the Theme and Screen choices until the page closes', async () => {
    const refuse = () => {
      throw new DOMException('The browser refuses storage.', 'SecurityError')
    }
    vi.stubGlobal('localStorage', { getItem: refuse, setItem: refuse, removeItem: refuse })
    renderSettings()

    const theme = await screen.findByRole('combobox', { name: 'Theme' })
    fireEvent.change(theme, { target: { value: 'dark' } })
    await waitFor(() => expect(document.documentElement.dataset.theme).toBe('dark'))
    expect((theme as HTMLSelectElement).value).toBe('dark')

    const choice = screen.getByRole('combobox', { name: 'Screen' })
    expect(within(choice).getByRole('option', { selected: true }).textContent).toBe('Stays on')
    fireEvent.change(choice, { target: { value: 'off' } })
    expect(within(choice).getByRole('option', { selected: true }).textContent).toBe('Can turn off')
  })

  it('disables the choice when the browser cannot keep the screen on', async () => {
    vi.stubGlobal('navigator', { wakeLock: undefined })
    renderSettings()
    const choice = await screen.findByRole('combobox', { name: 'Screen' })
    expect((choice as HTMLSelectElement).disabled).toBe(true)
    expect(within(choice).getByRole('option', { selected: true }).textContent).toBe('Can turn off')
    expect(screen.getByText(/This browser cannot keep the screen on\./)).toBeTruthy()
  })
})

it('focuses a personal field after preferences finish loading', async () => {
  stubFetch(false)
  mockScroll()
  let finish!: (settings: PersonalSettings) => void
  vi.spyOn(api, 'getPersonalSettings').mockReturnValue(new Promise((resolve) => { finish = resolve }))
  renderSettings('/settings/personal?field=timezone')
  await screen.findByRole('heading', { name: 'Preferences' })
  expect(screen.queryByRole('combobox', { name: 'Timezone' })).toBeNull()
  await act(async () => { finish(defaultPreferences) })
  await waitFor(() => expect(document.activeElement?.id).toBe('personal-timezone'))
})

it('redirects the removed General page to Preferences', async () => {
  stubFetch(false)
  renderSettings('/settings/general')
  await screen.findByRole('heading', { name: 'Preferences' })
  expect(window.location.pathname).toBe('/settings/personal')
  expect(await screen.findByRole('combobox', { name: 'Timezone' })).toBeTruthy()
})
