import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { BrowserProfile } from '../api/types'
import { api } from '../api/client'
import { BrowsersPage } from '../pages/BrowsersPage'

function profile(overrides: Partial<BrowserProfile> = {}): BrowserProfile {
  return {
    id: 'profile-1',
    site: 'acme.example',
    status: 'ready',
    isOwn: true,
    isShared: false,
    isReadOnly: true,
    apps: [],
    permissions: [],
    payloadFormat: 'storage_state',
    createdAt: new Date().toISOString(),
    lastRefreshedAt: new Date(Date.now() - 5 * 60 * 1000).toISOString(),
    lastUsedAt: null,
    ...overrides,
  }
}

function neededSite(overrides: Partial<BrowserProfile> = {}): BrowserProfile {
  return profile({
    id: null,
    status: 'needs_login',
    isOwn: false,
    apps: ['night_watch'],
    payloadFormat: null,
    createdAt: null,
    lastRefreshedAt: null,
    ...overrides,
  })
}

function stubFetch(initial: BrowserProfile[]) {
  let entries = [...initial]
  const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(
    async (url, init) => {
      if (url === '/api/browsers/recordings') return new Response('[]')
      const method = init?.method ?? 'GET'
      if (url === '/api/browsers/profiles' && method === 'GET') {
        return new Response(JSON.stringify(entries), { status: 200 })
      }
      if (url === '/api/browsers/profiles' && method === 'POST') {
        const body = JSON.parse(String(init?.body))
        return new Response(JSON.stringify(profile({ id: 'profile-new', ...body })), { status: 201 })
      }
      if (url === '/api/browsers/profiles/profile-1' && method === 'PATCH') {
        const body = JSON.parse(String(init?.body))
        return new Response(JSON.stringify(profile(body)), { status: 200 })
      }
      if (url === '/api/browsers/profiles/profile-1' && method === 'DELETE') {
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

function renderPane(isAdmin = false) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <BrowsersPage isAdmin={isAdmin} />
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
    stubFetch([])
    vi.spyOn(api, 'browserProfiles').mockRejectedValueOnce(new Error('unavailable')).mockResolvedValueOnce([])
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

    const groups = await screen.findAllByRole('heading', { name: /Needs attention|Ready/ })
    expect(groups.map(row => row.textContent)).toEqual(['Needs attention 1', 'Ready 1'])
    expect(screen.getByText('Signed out')).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Log in' }).getAttribute('href')).toBe(
      '/druks/browsers/profiles/profile-2/login',
    )
    fireEvent.click(screen.getByText('acme.example'))
    const ready = within(screen.getByRole('dialog', { name: 'acme.example' }))
    expect(ready.getByText('Private. Only you can use it.')).toBeTruthy()
    expect(ready.queryByRole('link', { name: 'Log in' })).toBeNull()
    expect(screen.getByRole('link', { name: 'See what agents did here' }).getAttribute('href')).toBe(
      '/browsers/recordings?site=acme.example',
    )
    fireEvent.click(screen.getByText('atlas.example'))
    const signedOut = within(screen.getByRole('dialog', { name: 'atlas.example' }))
    expect(signedOut.getByRole('link', { name: 'Log in' }).getAttribute('href')).toBe(
      '/druks/browsers/profiles/profile-2/login',
    )
  })

  it('does not offer login on a shared site to a member', async () => {
    stubFetch([profile({ isOwn: false, isShared: true, status: 'stale' })])
    renderPane()
    expect(await screen.findByText('Signed out')).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'Log in' })).toBeNull()
  })

  it('turns Read only of your profile, and not by a click on its help', async () => {
    const fetchMock = stubFetch([profile()])
    renderPane()
    fireEvent.click(await screen.findByText('acme.example'))

    fireEvent.click(screen.getByText(/Agents and apps can only read pages/))
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'PATCH')).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: 'Read only' }))

    await waitFor(() =>
      expect(sentBody(fetchMock, '/api/browsers/profiles/profile-1', 'PATCH')).toEqual({
        isReadOnly: false,
      }),
    )
  })

  it('shows a shared profile with no controls to a person who is no admin', async () => {
    stubFetch([profile({ isOwn: false, isShared: true })])
    renderPane()

    expect(await screen.findByText('Shared with everyone')).toBeTruthy()
    fireEvent.click(screen.getByText('acme.example'))
    expect(screen.queryByRole('button', { name: 'Delete' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Read only' })).toBeNull()
  })

  it('lets an admin keep a shared profile', async () => {
    const fetchMock = stubFetch([profile({ isOwn: false, isShared: true })])
    const confirm = vi.fn(() => true)
    vi.stubGlobal('confirm', confirm)
    renderPane(true)

    fireEvent.click(await screen.findByText('acme.example'))
    expect(screen.getByRole('button', { name: 'Read only' })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))

    expect(confirm).toHaveBeenCalledWith(
      'Delete the shared profile for acme.example? Druks will delete the saved login for everyone.',
    )
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([url, init]) => url === '/api/browsers/profiles/profile-1' && init?.method === 'DELETE',
        ),
      ).toBe(true),
    )
  })

  it('makes a profile for a site that an app needs and opens its sign-in window', async () => {
    const fetchMock = stubFetch([
      neededSite(),
      neededSite({ site: 'weather.example', status: 'anonymous' }),
    ])
    renderPane()
    expect(await screen.findByRole('heading', { name: /Needs attention/ })).toBeTruthy()
    expect(screen.getByText(/Needs no login/)).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: 'Log in' }))

    await waitFor(() => expect(window.location.pathname).toBe('/browsers/profiles/profile-new/login'))
    expect(sentBody(fetchMock, '/api/browsers/profiles', 'POST')).toEqual({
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
    expect(screen.queryByRole('button', { name: 'Shared' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Read only' }))
    fireEvent.click(screen.getByRole('button', { name: 'Create and log in' }))

    await waitFor(() => expect(window.location.pathname).toBe('/browsers/profiles/profile-new/login'))
    expect(sentBody(fetchMock, '/api/browsers/profiles', 'POST')).toEqual({
      site: 'atlas.example',
      isShared: false,
      isReadOnly: false,
    })
  })

  it('lets an admin make the shared profile of a site', async () => {
    const fetchMock = stubFetch([])
    renderPane(true)
    await screen.findByRole('heading', { name: 'No browser profiles' })

    fireEvent.click(screen.getByRole('button', { name: 'New profile' }))
    fireEvent.change(screen.getByRole('textbox', { name: 'Site' }), {
      target: { value: 'atlas.example' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Shared' }))
    fireEvent.click(screen.getByRole('button', { name: 'Create and log in' }))

    await waitFor(() => expect(window.location.pathname).toBe('/browsers/profiles/profile-new/login'))
    expect(sentBody(fetchMock, '/api/browsers/profiles', 'POST')).toEqual({
      site: 'atlas.example',
      isShared: true,
      isReadOnly: true,
    })
  })

  it('deletes your profile by its id', async () => {
    const fetchMock = stubFetch([profile()])
    const confirm = vi.fn(() => true)
    vi.stubGlobal('confirm', confirm)
    renderPane()
    fireEvent.click(await screen.findByText('acme.example'))

    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))

    expect(confirm).toHaveBeenCalledWith(
      'Delete your profile for acme.example? Druks will delete your saved login.',
    )
    await waitFor(() => expect(screen.queryByText('acme.example')).toBeNull())
    expect(
      fetchMock.mock.calls.some(
        ([url, init]) => url === '/api/browsers/profiles/profile-1' && init?.method === 'DELETE',
      ),
    ).toBe(true)
  })

  it('lists the chats you allowed on each profile and takes one back', async () => {
    const expiresAt = '2027-01-11T09:00:00Z'
    stubFetch([
      profile({
        permissions: [
          { id: 'permission-1', conversationId: 'chat-1', title: 'Read my feed', expiresAt },
        ],
      }),
      profile({
        id: 'profile-2',
        site: 'atlas.example',
        isOwn: false,
        isShared: true,
        permissions: [{ id: 'permission-2', conversationId: 'chat-2', title: null, expiresAt }],
      }),
    ])
    const remove = vi.spyOn(api, 'removeBrowserPermission').mockResolvedValue(undefined)
    renderPane()

    fireEvent.click(await screen.findByText('acme.example'))
    const own = await screen.findByRole('list', { name: 'Chats allowed on acme.example' })
    expect(own.textContent).toContain('Read my feed')
    expect(own.textContent).toContain('until 11 January 2027')
    expect(screen.getByRole('link', { name: 'Read my feed' }).getAttribute('href')).toBe(
      '/chat/chat-1',
    )
    fireEvent.click(screen.getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(remove).toHaveBeenCalledWith('profile-1', 'permission-1'))
    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    fireEvent.click(screen.getByText('atlas.example'))
    expect(screen.getByRole('list', { name: 'Chats allowed on atlas.example' }).textContent).toContain(
      'New conversation',
    )
  })
})
