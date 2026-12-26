import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { Connection, Service } from '../api/types'
import { ServicesPane } from './SettingsPanes'

const PEM = '-----BEGIN RSA PRIVATE KEY-----\nline-one\nline-two\n-----END RSA PRIVATE KEY-----'
const SECRET = 'hook-secret-value'

const githubFields = [
  { name: 'app_id', label: 'App ID', help: '', type: 'str', multiline: false, isRequired: true },
  {
    name: 'private_key',
    label: 'Private key (PEM)',
    help: '',
    type: 'secret',
    multiline: true,
    isRequired: true,
  },
  {
    name: 'webhook_secret',
    label: 'Webhook secret',
    help: '',
    type: 'secret',
    multiline: false,
    isRequired: true,
  },
]

const disconnected: Service = {
  slug: 'github',
  title: 'GitHub',
  description: 'The GitHub App druks acts as.',
  docs: 'https://docs.example/github',
  required: true,
  connected: false,
  managed: false,
  managedBy: '',
  facts: {},
  connectedAt: null,
  fields: githubFields,
  createUrl: '/api/core/services/github/manifest',
  installUrl: '',
  isOauth: false,
  scopes: [],
  identityScopes: [],
  multipleAccounts: true,
  usedBy: [],
  signInApps: [],
  sharedApps: [],
  connections: [],
  webhookRefusedAt: null,
}

const connected: Service = {
  ...disconnected,
  connected: true,
  facts: { app_id: '12345', slug: 'druks-operator' },
  connectedAt: '2026-08-09T00:00:00Z',
}

const pasteOnly: Service = {
  slug: 'gmail',
  title: 'Google OAuth client',
  description: 'The OAuth client every mailbox authenticates against.',
  docs: 'https://docs.example/gmail',
  required: true,
  connected: false,
  managed: false,
  managedBy: '',
  facts: {},
  connectedAt: null,
  fields: [
    {
      name: 'client_id',
      label: 'Client ID',
      help: '',
      type: 'str',
      multiline: false,
      isRequired: true,
    },
    {
      name: 'client_secret',
      label: 'Client secret',
      help: '',
      type: 'secret',
      multiline: false,
      isRequired: true,
    },
  ],
  createUrl: '',
  installUrl: '',
  isOauth: false,
  scopes: [],
  identityScopes: [],
  multipleAccounts: true,
  usedBy: [],
  signInApps: [],
  sharedApps: [],
  connections: [],
  webhookRefusedAt: null,
}

const signIn: Connection = {
  id: 'sign-in-1',
  provider: 'github',
  scopes: [],
  apps: [],
  identity: { login: 'octocat' },
  identityStatus: null,
  identityError: null,
  connectedAt: '2026-09-05T08:00:00Z',
  revokedAt: null,
  revokedReason: '',
}

function stubFetch(states: Service[][]) {
  const gets = [...states]
  const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(
    async (url, init) => {
      if (url === '/api/services/github' && init?.method === 'POST') {
        return new Response(JSON.stringify(connected), { status: 200 })
      }
      if (url === '/api/services/github' && init?.method === 'DELETE') {
        return new Response(null, { status: 204 })
      }
      if (url === '/api/services') {
        const state = gets.length > 1 ? gets.shift() : gets[0]
        return new Response(JSON.stringify(state), { status: 200 })
      }
      return new Response('{}', { status: 404 })
    },
  )
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function renderPane(isAdmin = true) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ServicesPane isAdmin={isAdmin} />
    </QueryClientProvider>,
  )
}
async function openGithubForm() {
  fireEvent.click(await screen.findByRole('button', { name: 'Configure GitHub' }))
  fireEvent.click(await screen.findByText('Connect an existing App'))
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

async function flush() {
  await act(async () => {
    await Promise.resolve()
  })
}

describe('ServicesPane', () => {
  it('keeps personal sign-in and hides shared controls from a member', async () => {
    stubFetch([[{ ...connected, isOauth: true, connections: [] }]])
    renderPane(false)

    fireEvent.click(await screen.findByRole('button', { name: 'View GitHub' }))

    expect(screen.getByRole('heading', { name: 'Your GitHub account' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Connect your GitHub account' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Replace connection' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Disconnect service' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Create App' })).toBeNull()
  })

  it('lets a person choose the apps that run on a sign-in', async () => {
    const service = {
      ...connected,
      isOauth: true,
      usedBy: ['reply-to-email.github'],
      signInApps: ['digest', 'reply-to-email'],
      sharedApps: ['digest'],
      connections: [{ ...signIn, apps: ['removed-long-ago'] }],
    }
    const fetchMock = stubFetch([[service]])
    renderPane(false)
    fireEvent.click(await screen.findByRole('button', { name: 'View GitHub' }))

    const label = 'Digest runs on this sign-in and shares its items with the people who use Digest'
    expect(screen.getByRole('checkbox', { name: 'Reply to email runs on this sign-in' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Connect another' })).toBeTruthy()
    expect(screen.getByText('Reply to email.github')).toBeTruthy()
    fireEvent.click(screen.getByRole('checkbox', { name: label }))
    await flush()

    const sent = fetchMock.mock.calls.find(([, init]) => init?.method === 'PUT')
    expect([sent?.[0], sent?.[1]?.body]).toEqual([
      '/api/oauth/connections/sign-in-1/apps',
      JSON.stringify({ apps: ['digest'] }),
    ])
  })

  it('offers to replace the account of a service that keeps one account for a person', async () => {
    const replaced = { ...signIn, id: 'sign-in-2', revokedAt: '2026-12-01T00:00:00Z', revokedReason: 'replaced' }
    stubFetch([[{ ...connected, isOauth: true, multipleAccounts: false, connections: [signIn, replaced] }]])
    renderPane(false)
    fireEvent.click(await screen.findByRole('button', { name: 'View GitHub' }))

    expect(screen.getByRole('button', { name: 'Replace account' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Connect another' })).toBeNull()
    expect(screen.getByText(/replaced by a new sign-in/)).toBeTruthy()
  })

  it('offers Reconnect on a live sign-in only when it lacks a permission of an app', async () => {
    const open = vi.fn()
    vi.stubGlobal('open', open)
    stubFetch([[{
      ...connected,
      isOauth: true,
      scopes: ['email', 'mail.read', 'offline_access'],
      identityScopes: ['email', 'offline_access'],
      connections: [
        { ...signIn, scopes: ['https://provider.example/email', 'mail.read'] },
        { ...signIn, id: 'sign-in-2', scopes: ['https://provider.example/email'] },
      ],
    }]])
    renderPane(false)
    fireEvent.click(await screen.findByRole('button', { name: 'View GitHub' }))

    fireEvent.click(screen.getByRole('button', { name: 'Reconnect' }))

    expect(open).toHaveBeenCalledWith('/api/oauth/github/connect?connection=sign-in-2')
  })

  it('confirms service removal and refreshes its connection state', async () => {
    const fetchMock = stubFetch([[connected], [disconnected]])
    const confirm = vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true)
    vi.stubGlobal('confirm', confirm)
    renderPane()
    fireEvent.click(await screen.findByRole('button', { name: 'Configure GitHub' }))

    fireEvent.click(screen.getByRole('button', { name: 'Disconnect service' }))
    expect(fetchMock.mock.calls.some(([, request]) => request?.method === 'DELETE')).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: 'Disconnect service' }))

    expect(await screen.findByText('Not connected')).toBeTruthy()
    expect(fetchMock).toHaveBeenCalledWith('/api/services/github', expect.objectContaining({ method: 'DELETE' }))
    expect(screen.getByRole('button', { name: 'Create App' })).toBeTruthy()
  })

  it('renders a link in a service description', async () => {
    stubFetch([[{ ...pasteOnly, description: 'Read [the setup guide](https://docs.example/setup).' }]])
    renderPane()

    fireEvent.click(await screen.findByRole('button', { name: 'Configure Google OAuth client' }))

    expect(screen.getByRole('link', { name: 'the setup guide' }).getAttribute('href')).toBe('https://docs.example/setup')
  })

  it('shows compact rows with no credential fields on the overview', async () => {
    stubFetch([[disconnected, pasteOnly]])
    renderPane()

    expect(await screen.findByText('GitHub')).toBeTruthy()
    expect(screen.getByText('Google OAuth client')).toBeTruthy()
    expect(screen.getAllByText('Not configured')).toHaveLength(2)
    expect(screen.queryByLabelText('App ID')).toBeNull()
    expect(screen.queryByLabelText('Client ID')).toBeNull()
    expect(document.body.textContent).not.toContain('service identity')
  })

  it('opens a focused detail view and reveals fields only after the connect action', async () => {
    stubFetch([[disconnected, pasteOnly]])
    renderPane()

    fireEvent.click(await screen.findByRole('button', { name: 'Configure Google OAuth client' }))
    expect(screen.getByText('← Services')).toBeTruthy()
    expect(screen.queryByLabelText('Client ID')).toBeNull()

    fireEvent.click(screen.getByText('Connect Google OAuth client'))
    expect(screen.getByLabelText('Client ID')).toBeTruthy()

    fireEvent.click(screen.getByText('← Services'))
    expect(screen.getByText('GitHub')).toBeTruthy()
    expect(screen.queryByLabelText('Client ID')).toBeNull()
  })

  it('keeps Create App primary and paste behind the existing-app disclosure', async () => {
    stubFetch([[disconnected]])
    renderPane()

    fireEvent.click(await screen.findByRole('button', { name: 'Configure GitHub' }))
    expect(screen.getByText('Create App')).toBeTruthy()
    expect(screen.queryByLabelText('App ID')).toBeNull()

    fireEvent.click(screen.getByText('Connect an existing App'))
    expect(screen.getByLabelText('App ID')).toBeTruthy()
    expect(screen.getByLabelText('Private key (PEM)')).toBeTruthy()
    expect(screen.getByLabelText('Webhook secret')).toBeTruthy()
    expect(screen.getAllByPlaceholderText('not set')).toHaveLength(2)
  })

  it('submits the spec-named values, keeps PEM newlines, and refreshes to the connected facts', async () => {
    const fetchMock = stubFetch([[disconnected], [connected]])
    renderPane()

    await openGithubForm()
    fireEvent.change(screen.getByLabelText('App ID'), {
      target: { value: '12345' },
    })
    fireEvent.change(screen.getByLabelText('Private key (PEM)'), {
      target: { value: PEM },
    })
    fireEvent.change(screen.getByLabelText('Webhook secret'), {
      target: { value: SECRET },
    })
    fireEvent.click(screen.getByText('Connect GitHub'))
    await flush()
    await flush()

    const post = fetchMock.mock.calls.find(
      ([url, init]) => url === '/api/services/github' && init?.method === 'POST',
    )
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({
      app_id: '12345',
      private_key: PEM,
      webhook_secret: SECRET,
    })
    expect(await screen.findByText('Connected')).toBeTruthy()
    expect(screen.getByText('druks-operator')).toBeTruthy()
    expect(screen.getByText('12345')).toBeTruthy()
    expect(document.body.textContent).not.toContain('line-one')
    expect(document.body.textContent).not.toContain(SECRET)
    expect(screen.queryByLabelText('Private key (PEM)')).toBeNull()
  })

  it('keeps a rejected paste out of the row and shows the error', async () => {
    const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(
      async (url, init) => {
        if (url === '/api/services/github' && init?.method === 'POST') {
          return new Response(
            JSON.stringify({
              detail:
                'GitHub did not accept these credentials — check the App ID and PEM private key.',
            }),
            { status: 422, statusText: 'Unprocessable Entity' },
          )
        }
        return new Response(JSON.stringify([disconnected]), { status: 200 })
      },
    )
    vi.stubGlobal('fetch', fetchMock)
    renderPane()

    await openGithubForm()
    fireEvent.change(screen.getByLabelText('App ID'), {
      target: { value: 'bad' },
    })
    fireEvent.change(screen.getByLabelText('Private key (PEM)'), {
      target: { value: 'bad-pem' },
    })
    fireEvent.change(screen.getByLabelText('Webhook secret'), {
      target: { value: 'bad-secret' },
    })
    fireEvent.click(screen.getByText('Connect GitHub'))

    expect(await screen.findByText(/did not accept these credentials/)).toBeTruthy()
    expect(screen.getByText('Not connected')).toBeTruthy()
  })

  it('shows connected facts with a Replace affordance and no secret fields', async () => {
    stubFetch([[connected]])
    renderPane()

    fireEvent.click(await screen.findByRole('button', { name: 'Configure GitHub' }))
    expect(screen.getByText('Connected')).toBeTruthy()
    expect(screen.getByText('12345')).toBeTruthy()
    expect(screen.queryByLabelText('Private key (PEM)')).toBeNull()

    fireEvent.click(screen.getByText('Replace connection'))
    expect(screen.getByLabelText('Private key (PEM)')).toBeTruthy()
    expect(screen.getAllByPlaceholderText('•••••••• (set)')).toHaveLength(2)
    expect(screen.queryByPlaceholderText('not set')).toBeNull()
  })

  it('lets a connected card keep the secrets it leaves blank', async () => {
    const fetchMock = stubFetch([[connected]])
    renderPane()

    fireEvent.click(await screen.findByRole('button', { name: 'Configure GitHub' }))
    fireEvent.click(screen.getByText('Replace connection'))
    expect(screen.getByText('Leave a secret blank to keep the one the card holds.')).toBeTruthy()
    const replace = screen.getByRole('button', { name: 'Replace connection' })
    expect((replace as HTMLButtonElement).disabled).toBe(true)
    fireEvent.change(screen.getByLabelText('App ID'), { target: { value: '777' } })
    expect((replace as HTMLButtonElement).disabled).toBe(false)
    fireEvent.click(replace)
    await flush()

    const post = fetchMock.mock.calls.find(
      ([url, init]) => url === '/api/services/github' && init?.method === 'POST',
    )
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({ app_id: '777' })
  })

  it('opens the manifest page and refreshes on the callback broadcast', async () => {
    stubFetch([[disconnected], [connected]])
    const open = vi.fn()
    vi.stubGlobal('open', open)
    renderPane()

    fireEvent.click(await screen.findByRole('button', { name: 'Configure GitHub' }))
    fireEvent.click(screen.getByText('Create App'))
    expect(open).toHaveBeenCalledWith('/api/core/services/github/manifest')

    act(() => {
      new BroadcastChannel('druks-service-connect').postMessage('github')
    })

    expect(await screen.findByText('druks-operator')).toBeTruthy()
  })

  it('links the install page the backend names', async () => {
    const installUrl = 'https://github.com/apps/druks-operator/installations/new'
    stubFetch([[{ ...connected, installUrl }]])
    renderPane()

    fireEvent.click(await screen.findByRole('button', { name: 'Configure GitHub' }))

    expect(screen.getByText('Install').getAttribute('href')).toBe(installUrl)
  })

  it('lists the accounts a managed GitHub App is installed on', async () => {
    const installed: Service = {
      ...connected,
      managed: true,
      managedBy: 'Manager',
      facts: { app_id: '12345', slug: 'druks', installations: ['acme', 'paulo'] },
    }
    stubFetch([[installed]])
    renderPane()

    fireEvent.click(await screen.findByRole('button', { name: 'Configure GitHub' }))

    expect(screen.getByText('acme, paulo')).toBeTruthy()
  })

  it('offers Install on a managed Slack service before its install, then shows its workspace', async () => {
    const waiting: Service = {
      ...pasteOnly,
      slug: 'slack',
      title: 'Slack',
      managed: true,
      managedBy: 'Manager',
      facts: { url: 'https://manager.test/slack', client_id: '1234.5678' },
      installUrl: '/api/oauth/slack/install',
    }
    const ready: Service = { ...waiting, connected: true, facts: { ...waiting.facts, team: 'Acme' } }
    stubFetch([[waiting], [ready]])
    renderPane()

    const install = await screen.findByRole('link', { name: 'Install Slack' })
    expect(install.getAttribute('href')).toBe(waiting.installUrl)
    expect(screen.getByText('Managed by Manager')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Configure Slack' })).toBeNull()

    act(() => {
      new BroadcastChannel('druks-service-connect').postMessage('slack')
    })

    fireEvent.click(await screen.findByRole('button', { name: 'Configure Slack' }))
    expect(screen.getByText('Acme')).toBeTruthy()
    expect(screen.queryByText('Create Slack App')).toBeNull()
  })

  it.each([true, false])('links to how to connect unless the service is managed: %j', async (managed) => {
    stubFetch([[{ ...pasteOnly, connected: true, managed }]])
    renderPane()

    fireEvent.click(await screen.findByRole('button', { name: `Configure ${pasteOnly.title}` }))
    const link = screen.queryByRole('link', { name: `How to connect ${pasteOnly.title}` })
    expect(link?.getAttribute('href')).toBe(managed ? undefined : pasteOnly.docs)
  })

  it('offers the Teams app package on a connected Microsoft Teams card', async () => {
    stubFetch([[{ ...pasteOnly, slug: 'microsoft_teams', title: 'Microsoft Teams', connected: true }]])
    renderPane()

    fireEvent.click(await screen.findByRole('button', { name: 'Configure Microsoft Teams' }))
    expect(screen.getByText('Download Teams app').getAttribute('href')).toBe(
      '/api/core/services/microsoft_teams/package',
    )
  })

  it('offers Install on a self-hosted Slack card with a client but no grant', async () => {
    const installUrl = '/api/oauth/slack/install'
    stubFetch([[{ ...pasteOnly, slug: 'slack', title: 'Slack', installUrl }]])
    renderPane()

    expect(await screen.findByText('Not installed')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Configure Slack' }))
    expect(screen.getByText('Install').getAttribute('href')).toBe(installUrl)
  })

  it('shows a refused delivery', async () => {
    const jira = {
      ...pasteOnly,
      slug: 'jira',
      title: 'Jira',
      connected: true,
      webhookRefusedAt: '2026-12-22T10:00:00Z',
    }
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify([jira]), { status: 200 })))
    renderPane()
    fireEvent.click(await screen.findByRole('button', { name: 'Configure Jira' }))
    expect(screen.getByRole('alert').textContent).toContain('refused a request to the Jira webhook')
  })

  it.each(['Manager', ''])('locks a managed service with manager %j', async (managedBy) => {
    stubFetch([[{ ...pasteOnly, connected: true, managed: true, managedBy }]])
    renderPane()

    expect(await screen.findByText(`Managed by ${managedBy || 'configuration'}`)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: `Configure ${pasteOnly.title}` }))
    expect(screen.getByRole('button', { name: 'Replace connection' })).toHaveProperty('disabled', true)
    expect(screen.getByRole('button', { name: 'Disconnect service' })).toHaveProperty('disabled', true)
  })
})
