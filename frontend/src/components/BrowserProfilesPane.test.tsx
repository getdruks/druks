import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { BrowserSession } from '../api/types'
import { api } from '../api/client'
import { BrowserProfilesPane } from './BrowserProfilesPane'

function profile(overrides: Partial<BrowserSession> = {}): BrowserSession {
  return {
    id: 'profile-1',
    site: 'acme.example',
    status: 'ready',
    owner: 'op@example.com',
    isOwn: true,
    isShared: false,
    isReadOnly: true,
    apps: [],
    agents: [],
    payloadFormat: 'storage_state',
    createdAt: new Date().toISOString(),
    lastRefreshedAt: new Date(Date.now() - 5 * 60 * 1000).toISOString(),
    lastUsedAt: null,
    ...overrides,
  }
}

function neededSite(overrides: Partial<BrowserSession> = {}): BrowserSession {
  return profile({
    id: null,
    status: 'needs_login',
    owner: null,
    isOwn: false,
    apps: ['night_watch'],
    payloadFormat: null,
    createdAt: null,
    lastRefreshedAt: null,
    ...overrides,
  })
}

function stubFetch(initial: BrowserSession[]) {
  let entries = [...initial]
  const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(
    async (url, init) => {
      const method = init?.method ?? 'GET'
      if (url === '/api/browser-sessions' && method === 'GET') {
        return new Response(JSON.stringify(entries), { status: 200 })
      }
      if (url === '/api/browser-sessions' && method === 'POST') {
        const body = JSON.parse(String(init?.body))
        return new Response(JSON.stringify(profile({ id: 'profile-new', ...body })), { status: 201 })
      }
      if (url === '/api/browser-sessions/profile-1' && method === 'PATCH') {
        const body = JSON.parse(String(init?.body))
        return new Response(JSON.stringify(profile(body)), { status: 200 })
      }
      if (url === '/api/browser-sessions/profile-1' && method === 'DELETE') {
        entries = entries.filter((entry) => entry.id !== 'profile-1')
        return new Response(null, { status: 204 })
      }
      return new Response('{}', { status: 404 })
    },
  )
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function sentBody(fetchMock: ReturnType<typeof stubFetch>, url: string, method: string) {
  const call = fetchMock.mock.calls.find(([called, init]) => called === url && init?.method === method)
  return JSON.parse(String(call![1]!.body))
}

function openRequest(query: string) {
  window.history.replaceState(null, '', `/settings/connections?tab=browser&${query}`)
}

function stubRequest(found: BrowserSession | null) {
  vi.spyOn(api, 'agent').mockResolvedValue({ id: 'agent-1', name: 'Scout' } as Awaited<
    ReturnType<typeof api.agent>
  >)
  vi.spyOn(api, 'lookupBrowserSession').mockResolvedValue(found)
  return vi.spyOn(api, 'allowBrowserAgent').mockResolvedValue(undefined)
}

function renderPane() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <BrowserProfilesPane />
    </QueryClientProvider>,
  )
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
  vi.restoreAllMocks()
  window.history.replaceState(null, '', '/')
})

describe('BrowserProfilesPane', () => {
  it('shows a failed read without a false empty state and retries', async () => {
    vi.spyOn(api, 'browserSessions').mockRejectedValueOnce(new Error('unavailable')).mockResolvedValueOnce([])
    renderPane()
    expect(screen.getByRole('status').textContent).toBe('Loading browser profiles…')
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', 'Could not load browser profiles. Try again')
    expect(screen.queryByRole('heading', { name: 'No browser profiles' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByRole('heading', { name: 'No browser profiles' })).toBeTruthy()
  })

  it('lists your profiles with their state, base-aware login actions and times', async () => {
    vi.stubEnv('BASE_URL', '/druks/')
    stubFetch([
      profile(),
      profile({
        id: 'profile-2',
        site: 'atlas.example',
        status: 'stale',
        lastUsedAt: new Date(Date.now() - 60 * 60 * 1000).toISOString(),
      }),
    ])
    renderPane()

    expect(await screen.findByRole('heading', { name: /Your profiles/ })).toBeTruthy()
    expect(screen.getByText('Ready')).toBeTruthy()
    expect(screen.getByText('Stale')).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Reconnect' }).getAttribute('href')).toBe(
      '/druks/browser-sessions/profile-2/login',
    )
    expect(screen.getByRole('link', { name: 'Open window' }).getAttribute('href')).toBe(
      '/druks/browser-sessions/profile-1/login',
    )
    expect(screen.getAllByText(/5m ago/)).toHaveLength(2)
    expect(screen.getByText(/1h ago/)).toBeTruthy()
  })

  it('turns a switch of your profile', async () => {
    const fetchMock = stubFetch([profile()])
    renderPane()
    await screen.findByText('acme.example')

    fireEvent.click(screen.getByRole('button', { name: 'Everyone' }))

    await waitFor(() =>
      expect(sentBody(fetchMock, '/api/browser-sessions/profile-1', 'PATCH')).toEqual({
        isShared: true,
        isReadOnly: true,
      }),
    )
  })

  it('shows a profile that another person shares with no controls', async () => {
    stubFetch([profile({ isOwn: false, isShared: true, owner: 'member@example.com' })])
    renderPane()

    expect(await screen.findByRole('heading', { name: /Shared by others/ })).toBeTruthy()
    expect(screen.getByText('Shared by member@example.com')).toBeTruthy()
    expect(screen.queryByRole('link')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Delete' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Everyone' })).toBeNull()
  })

  it('makes a profile for a site that an app needs and opens its sign-in window', async () => {
    const fetchMock = stubFetch([
      neededSite(),
      neededSite({ site: 'weather.example', status: 'anonymous' }),
    ])
    renderPane()
    expect(await screen.findByRole('heading', { name: /Needed by apps/ })).toBeTruthy()
    expect(screen.getByText('Anonymous — no login needed')).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: 'Log in' }))

    await waitFor(() => expect(window.location.pathname).toBe('/browser-sessions/profile-new/login'))
    expect(sentBody(fetchMock, '/api/browser-sessions', 'POST')).toEqual({
      site: 'acme.example',
      isShared: false,
      isReadOnly: true,
    })
  })

  it('makes a new profile with the switches you choose', async () => {
    const fetchMock = stubFetch([])
    renderPane()
    await screen.findByRole('heading', { name: 'No browser profiles' })

    fireEvent.click(screen.getByRole('button', { name: 'New profile' }))
    fireEvent.change(screen.getByRole('textbox', { name: 'Site' }), {
      target: { value: 'atlas.example' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Read only' }))
    fireEvent.click(screen.getByRole('button', { name: 'Create and log in' }))

    await waitFor(() => expect(window.location.pathname).toBe('/browser-sessions/profile-new/login'))
    expect(sentBody(fetchMock, '/api/browser-sessions', 'POST')).toEqual({
      site: 'atlas.example',
      isShared: false,
      isReadOnly: false,
    })
  })

  it('deletes your profile by its id', async () => {
    const fetchMock = stubFetch([profile()])
    const confirm = vi.fn(() => true)
    vi.stubGlobal('confirm', confirm)
    renderPane()
    await screen.findByText('acme.example')

    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))

    expect(confirm).toHaveBeenCalledWith(
      'Delete your profile for acme.example? Its saved login will be destroyed.',
    )
    await waitFor(() => expect(screen.queryByText('acme.example')).toBeNull())
    expect(
      fetchMock.mock.calls.some(
        ([url, init]) => url === '/api/browser-sessions/profile-1' && init?.method === 'DELETE',
      ),
    ).toBe(true)
  })

  it('lists the agents you allowed on each profile and removes one', async () => {
    const permission = { id: 'permission-1', agentId: 'agent-1', agentName: 'Scout' }
    stubFetch([
      profile({ agents: [permission] }),
      profile({
        id: 'profile-2',
        site: 'atlas.example',
        isOwn: false,
        isShared: true,
        owner: 'member@example.com',
        agents: [{ id: 'permission-2', agentId: null, agentName: null }],
      }),
    ])
    const remove = vi.spyOn(api, 'removeBrowserAgent').mockResolvedValue(undefined)
    renderPane()

    const own = await screen.findByRole('list', { name: 'Agents allowed on acme.example' })
    expect(own.textContent).toContain('Scout')
    expect(screen.getByRole('list', { name: 'Agents allowed on atlas.example' }).textContent).toContain(
      'Druks',
    )
    fireEvent.click(screen.getAllByRole('button', { name: 'Remove' })[0]!)

    await waitFor(() => expect(remove).toHaveBeenCalledWith('profile-1', 'permission-1'))
  })

  it('allows the agent of a link on a ready login', async () => {
    stubFetch([])
    const allow = stubRequest(profile({ isOwn: false, isShared: true, owner: 'member@example.com' }))
    openRequest('site=acme.example&agent=agent-1')
    renderPane()

    const request = await screen.findByRole('region', { name: 'Login request' })
    expect(request.textContent).toContain('Scout wants to use your login for acme.example.')
    fireEvent.click(await screen.findByRole('button', { name: 'Allow' }))

    expect(await screen.findByText('Allowed. Ask again in the chat.')).toBeTruthy()
    expect(allow).toHaveBeenCalledWith('profile-1', 'agent-1')
  })

  it('signs in to your own login that is not ready, then lets the agent use it', async () => {
    stubFetch([])
    // The agent found this login signed out, so it holds the permission already.
    const allow = stubRequest(
      profile({
        status: 'stale',
        agents: [{ id: 'permission-1', agentId: 'agent-1', agentName: 'Scout' }],
      }),
    )
    openRequest('site=acme.example&agent=agent-1')
    renderPane()

    fireEvent.click(await screen.findByRole('button', { name: 'Sign in' }))

    await waitFor(() => expect(window.location.pathname).toBe('/browser-sessions/profile-1/login'))
    expect(allow).toHaveBeenCalledWith('profile-1', 'agent-1')
  })

  it('makes a login of your own when the site has none ready for you', async () => {
    const fetchMock = stubFetch([])
    const allow = stubRequest(
      profile({ status: 'stale', isOwn: false, isShared: true, owner: 'member@example.com' }),
    )
    openRequest('site=acme.example')
    renderPane()

    const request = await screen.findByRole('region', { name: 'Login request' })
    expect(request.textContent).toContain('Druks wants to use your login for acme.example.')
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))

    await waitFor(() => expect(window.location.pathname).toBe('/browser-sessions/profile-new/login'))
    expect(sentBody(fetchMock, '/api/browser-sessions', 'POST')).toEqual({
      site: 'acme.example',
      isShared: false,
      isReadOnly: true,
    })
    expect(allow).toHaveBeenCalledWith('profile-new', null)
  })

  it('shows no button when the agent may use the login already', async () => {
    stubFetch([])
    stubRequest(profile({ agents: [{ id: 'permission-1', agentId: 'agent-1', agentName: 'Scout' }] }))
    openRequest('site=acme.example&agent=agent-1')
    renderPane()

    expect(await screen.findByText('Scout can use this login already.')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Allow' })).toBeNull()
  })

  it('refuses a link that names an agent you cannot use', async () => {
    stubFetch([])
    stubRequest(profile())
    vi.spyOn(api, 'agent').mockRejectedValue(new Error('Not found'))
    openRequest('site=acme.example&agent=agent-9')
    renderPane()

    expect((await screen.findByRole('alert')).textContent).toBe(
      'This link names an agent that you cannot use.',
    )
    expect(screen.queryByRole('button', { name: 'Allow' })).toBeNull()
  })
})
