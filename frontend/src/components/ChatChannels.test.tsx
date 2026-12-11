import { createRef } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Router } from 'wouter'

import { UserPreferencesProvider } from '../lib/preferences'
import { SettingsPages } from './SettingsPages'

const account = {
  id: 'operator',
  username: 'ana@example.com',
  isDefault: true,
  role: 'admin' as const,
}
let channels = ['whatsapp']
let botAccess: 'public' | 'private' | null = 'private'

function mount(path: string, appName?: string) {
  window.history.replaceState(null, '', path)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><UserPreferencesProvider accountId="operator"><Router>
    <SettingsPages account={account} returnTo="/chat" unsavedFormRef={createRef()} appName={appName} />
  </Router></UserPreferencesProvider></QueryClientProvider>)
}

beforeEach(() => {
  channels = ['whatsapp']
  botAccess = 'private'
  vi.stubGlobal('matchMedia', vi.fn(() => ({
    matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn(),
  })))
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    let response: unknown = []
    if (url === '/api/settings') response = {
      defaultHarness: 'claude', defaultModel: '', defaultBilling: 'subscription',
      defaultEffort: '', defaultTimeout: 1800, agentMachine: '', chatMachine: '', agentMachineManaged: false, chatMachineManaged: false, machines: [], fastMode: false,
    }
    if (url === '/api/settings/personal') response = { timezone: 'UTC', theme: 'system', notificationChannelId: null }
    if (url === '/api/settings/apps') response = {
      allowedEfforts: [], channels, apps: [{
        name: 'chat', description: 'Live agent conversations.', icon: 'messages-square',
        builtin: true, bot: 'chat.bot', botAccess: 'private', instructions: [], workflows: [], settings: [],
      }, {
        name: 'helpdesk', description: 'Helpdesk.', icon: 'messages-square',
        builtin: false, bot: botAccess ? 'helpdesk.bot' : null, botAccess, instructions: [], workflows: [], settings: [],
      }],
    }
    if (url === '/api/settings/apps/choices?app=chat') response = {}
    return new Response(JSON.stringify(response))
  }))
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it.each(['chat', 'helpdesk'])('uses private access for the number options in %s Channels', async (app) => {
  mount(`/apps/${app}/settings/channels`, app)

  expect(await screen.findByRole('button', { name: 'Add number' })).toBeTruthy()
  expect(screen.getAllByRole('heading', { level: 2 }).map((heading) => heading.textContent))
    .toEqual(['WhatsApp numbers'])
  expect(screen.getByText(/^Only paired phones get an answer\./)).toBeTruthy()
  expect(screen.getByRole('link', { name: 'Bots' }).getAttribute('href'))
    .toBe(`/apps/${app}/settings/bots`)
  expect(screen.queryByRole('link', { name: 'Instructions' })).toBeNull()
})

it('shows no Channels tab on a private Bot when calls are the only channel', async () => {
  channels = ['call']
  mount('/apps/chat/settings/bots', 'chat')

  expect(await screen.findByRole('link', { name: 'Bots' })).toBeTruthy()
  expect(screen.queryByRole('link', { name: 'Channels' })).toBeNull()
})

it('keeps WhatsApp setup out of Connections Accounts', async () => {
  mount('/settings/connections?tab=accounts')

  expect(await screen.findByRole('link', { name: 'Accounts' })).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Add number' })).toBeNull()
  expect(screen.queryByRole('heading', { name: 'WhatsApp numbers' })).toBeNull()
  expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes('/waha/'))).toBe(false)
})

it('shows MCP only for a public Bot', async () => {
  channels = ['mcp']
  botAccess = 'public'
  mount('/apps/helpdesk/settings/channels', 'helpdesk')
  expect(await screen.findByRole('button', { name: 'Open to people' })).toBeTruthy()

  for (const access of ['private', null] as const) {
    cleanup()
    botAccess = access
    mount('/apps/helpdesk/settings', 'helpdesk')
    await screen.findByRole('heading', { name: 'Helpdesk', level: 1 })
    await waitFor(() => expect(screen.queryByText('Loading app settings…')).toBeNull())
    expect(screen.queryByRole('link', { name: 'Channels' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Open to people' })).toBeNull()
  }
})
