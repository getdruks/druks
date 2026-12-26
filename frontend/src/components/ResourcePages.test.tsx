import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import type { Provider, UsageProviderSummary } from '../api/types'
import { McpServersPane } from './McpServersPane'
import { ActionMessageProvider } from './MessageBar'
import { ProvidersPane } from './SettingsPanes'

const provider: Provider = {
  id: 'anthropic',
  label: 'Anthropic',
  billingOptions: ['subscription', 'api_key'],
  signIn: 'login',
}

const usage: UsageProviderSummary = {
  id: 'anthropic',
  label: 'Anthropic',
  available: true,
  connected: true,
  providerEmail: 'seat@example.invalid',
  planTier: 'Subscription plan',
  fiveHour: { percentLeft: 82, resetsAt: null, model: null },
  weeks: [{ percentLeft: 41, resetsAt: '2099-09-05T12:00:00Z', model: null }],
  mainLimitReached: null,
  reserve: null,
  unlimited: false,
  scrapedAt: '2026-09-05T08:00:00Z',
  ageSeconds: 3600,
  stale: true,
  error: null,
  rawOutput: null,
}

function renderProviders(snapshot: UsageProviderSummary = usage) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.spyOn(api, 'usage').mockResolvedValue({ providers: [snapshot] })
  vi.spyOn(api, 'usageToday').mockResolvedValue({
    day: '2026-09-05',
    timezone: 'UTC',
    providers: [],
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ProvidersPane
        isAdmin
        adding={false}
        onAddingChange={() => {}}
        providers={[provider]}
        registeredProviders={[provider]}
        subscriptions={[
          {
            provider: provider.id,
            providerEmail: 'seat@example.invalid',
            connected: true,
            revokedAt: null,
            revokedReason: '',
            expiresAt: null,
            refreshTokenExpiresAt: null,
            updatedAt: '2026-09-05T08:00:00Z',
            lastRefreshedAt: null,
          },
        ]}
        keys={[]}
        catalogs={[
          {
            provider: provider.id,
            label: provider.label,
            billing: 'api_key',
            models: [
              { id: 'anthropic/long-model', label: 'A long model name for a specific capability' },
            ],
            fetchedAt: '2026-09-05T08:00:00Z',
          },
          {
            provider: provider.id,
            label: provider.label,
            billing: 'subscription',
            models: [
              { id: 'anthropic/plan-model', label: 'Plan model' },
              { id: 'anthropic/other-plan-model', label: 'Other plan model' },
            ],
            fetchedAt: '2026-09-05T08:00:00Z',
          },
        ]}
        loading={false}
        requestError={null}
        onRetry={() => {}}
      />
    </QueryClientProvider>,
  )
}

function renderMemberProviders() {
  const providers: Provider[] = [
    { ...provider, signIn: 'token' },
    { id: 'groq', label: 'Groq', billingOptions: ['api_key'], signIn: '' },
    { id: 'openai', label: 'OpenAI', billingOptions: ['api_key', 'subscription'], signIn: 'login' },
  ]
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.spyOn(api, 'usage').mockResolvedValue({ providers: [] })
  vi.spyOn(api, 'usageToday').mockResolvedValue({
    day: '2026-09-05',
    timezone: 'UTC',
    providers: [],
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ProvidersPane
        isAdmin={false}
        adding={false}
        onAddingChange={() => {}}
        providers={providers}
        registeredProviders={providers}
        subscriptions={[]}
        keys={[]}
        catalogs={[]}
        loading={false}
        requestError={null}
        onRetry={() => {}}
      />
    </QueryClientProvider>,
  )
}

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('Provider resource rows', () => {
  it('shows access, remaining quota, reset and freshness before Manage', async () => {
    renderProviders()
    expect(await screen.findByText(/Usage stale/)).toBeTruthy()
    expect(screen.getByText('Subscription connected')).toBeTruthy()
    expect(
      screen.getAllByLabelText('41% remaining').filter((element) => !element.closest('[hidden]')),
    ).toHaveLength(1)
    expect(screen.queryByRole('button', { name: 'Add API key' })).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()
    const summary = screen
      .getByRole('article', { name: 'Anthropic' })
      .querySelector('.provider-summary')!
    expect(summary.textContent).toContain('Resets in')
    expect(summary.textContent).not.toContain('Not configured')

    fireEvent.click(screen.getByRole('button', { name: 'Manage Anthropic' }))
    expect(screen.getAllByLabelText('41% remaining')).toHaveLength(1)
    expect(screen.getByLabelText('82% remaining')).toBeTruthy()
    expect(screen.getByRole('region', { name: 'Anthropic subscription login' })).toBeTruthy()
    expect(screen.getByRole('region', { name: 'Anthropic API key' })).toBeTruthy()
    expect(screen.getByText(/API key: 1 model · Catalog fetched/)).toBeTruthy()
    expect(screen.getByText(/Your plan: 2 models · Catalog fetched/)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Add API key' })).toBeTruthy()
  })

  it('keeps unsubmitted credentials when Manage is closed and reopened', async () => {
    renderProviders()
    fireEvent.click(screen.getByRole('button', { name: 'Manage Anthropic' }))
    fireEvent.click(screen.getByRole('button', { name: 'Add API key' }))
    fireEvent.change(screen.getByLabelText('API key'), {
      target: { value: 'local-unsubmitted-test' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Close Anthropic' }))
    expect(screen.queryByRole('form', { name: 'Anthropic API key' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Manage Anthropic' }))
    expect((screen.getByLabelText('API key') as HTMLInputElement).value).toBe(
      'local-unsubmitted-test',
    )
    await screen.findByText(/Usage stale/)
  })

  it('shows unmetered quota without percentage bars', async () => {
    renderProviders({ ...usage, unlimited: true })
    await screen.findAllByText('Quota: unmetered')
    expect(screen.queryByLabelText('41% remaining')).toBeNull()
    expect(screen.queryByLabelText('82% remaining')).toBeNull()
  })

  it('reports unavailable quota and a failed refresh without claiming no providers', async () => {
    renderProviders({ ...usage, weeks: [], fiveHour: null, error: 'timeout' })
    expect(await screen.findByText('Usage refresh failed.')).toBeTruthy()
    expect(screen.getByText('Weekly quota unavailable')).toBeTruthy()
    expect(screen.queryByText('No provider is configured.')).toBeNull()
  })
})

describe('Provider rows of a member', () => {
  it('lists each plan a member can connect, with no key or plan in place', () => {
    renderMemberProviders()
    for (const name of ['Anthropic', 'OpenAI']) {
      const card = screen.getByRole('article', { name }).querySelector('.provider-summary')
      expect(card?.textContent).toBe(`${name}Not connectedManage`)
    }
    expect(screen.queryByRole('article', { name: 'Groq' })).toBeNull()
    expect(screen.queryByText('No AI provider connected')).toBeNull()
  })

  it('offers sign-in from Manage and never the key form', () => {
    renderMemberProviders()
    fireEvent.click(screen.getByRole('button', { name: 'Manage OpenAI' }))
    expect(screen.getByRole('button', { name: 'Sign in with OpenAI' })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Manage Anthropic' }))
    expect(screen.getByRole('button', { name: 'Paste setup token' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Add API key' })).toBeNull()
    expect(screen.queryByLabelText('API key')).toBeNull()
  })
})

it('refreshes cached account facts after consent finishes on the MCP page', async () => {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  queryClient.setQueryData(['connections'], [])
  const servers = vi.spyOn(api, 'mcpServers').mockResolvedValue([])
  vi.spyOn(api, 'mcpServerDirectory').mockResolvedValue([])
  vi.spyOn(api, 'agents').mockResolvedValue([])
  vi.spyOn(api, 'services').mockResolvedValue([])
  render(
    <QueryClientProvider client={queryClient}>
      <ActionMessageProvider><McpServersPane isAdmin /></ActionMessageProvider>
    </QueryClientProvider>,
  )
  await screen.findByText('No servers yet')
  const callback = new BroadcastChannel('druks-mcp-connect')
  try {
    act(() => callback.postMessage({ name: 'acme', reason: null }))
    await waitFor(() => expect(servers).toHaveBeenCalledTimes(2))
    expect(queryClient.getQueryState(['connections'])?.isInvalidated).toBe(true)
  } finally {
    callback.close()
  }
})
