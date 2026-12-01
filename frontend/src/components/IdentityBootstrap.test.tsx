import { useQueryClient, type QueryClient } from '@tanstack/react-query'
import { act, cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { Identity } from '../api/types'
import { AuthedApp } from './AuthedApp'
import { IdentityBootstrap } from './IdentityBootstrap'

// AuthedApp mounts the whole dashboard; a probe recording its query client is
// enough to observe the cache mount being replaced.
const queryClients: unknown[] = []
vi.mock('../App', () => ({
  App: () => {
    queryClients.push(useQueryClient())
    return <div data-testid="app" />
  },
}))

function stubRoutes(routes: Record<string, () => { status: number; body: unknown }>) {
  const fetchMock = vi.fn(async (url: string | URL | Request) => {
    const route = routes[String(url)]
    if (!route) return new Response('{}', { status: 404 })
    const { status, body } = route()
    return new Response(JSON.stringify(body), { status })
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function identity(overrides: Partial<Identity> = {}): Identity {
  return {
    authMode: 'none',
    account: { id: 'a1', username: 'me@example.com', isDefault: true, role: 'admin' },
    onboardingRequired: false,
    onboardingConversationId: null,
    onboardingStepsDone: null,
    ...overrides,
  }
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  queryClients.length = 0
})

async function flush() {
  await act(async () => {
    await Promise.resolve()
  })
}

function renderBootstrap() {
  return render(
    <IdentityBootstrap>
      {(identity) => <div data-testid="app" data-account={identity.account.username} />}
    </IdentityBootstrap>,
  )
}

describe('IdentityBootstrap', () => {
  it('mounts the app only once identity resolves', async () => {
    stubRoutes({ '/api/auth/me': () => ({ status: 200, body: identity() }) })
    renderBootstrap()
    // Loading: neither the app nor onboarding shows yet.
    expect(screen.queryByTestId('app')).toBeNull()
    await flush()
    expect(screen.getByTestId('app').dataset.account).toBe('me@example.com')
  })

  it('mounts the app for an account that has no provider yet', async () => {
    stubRoutes({
      '/api/auth/me': () => ({ status: 200, body: identity({ onboardingRequired: true }) }),
    })
    renderBootstrap()
    await flush()
    expect(screen.getByTestId('app').dataset.account).toBe('me@example.com')
    expect(screen.queryByText('Connect a provider to finish setup')).toBeNull()
  })

  it('a failed identity resolution shows the error panel, never onboarding', async () => {
    stubRoutes({
      '/api/auth/me': () => ({
        status: 401,
        body: { error: 'HTTP_401', detail: 'The edge asserted no identity.' },
      }),
    })
    renderBootstrap()
    await flush()
    expect(screen.queryByTestId('app')).toBeNull()
    expect(screen.queryByText('Connect a provider to finish setup')).toBeNull()
    expect(screen.getByText("Couldn't resolve your identity")).toBeTruthy()
    expect(screen.getByText('The edge asserted no identity.')).toBeTruthy()
  })

  it('an account-id change replaces the query-cache mount', async () => {
    stubRoutes({})
    const first = identity({ account: { id: 'a1', username: 'one@example.com', isDefault: true, role: 'admin' } })
    const second = identity({ account: { id: 'a2', username: 'two@example.com', isDefault: true, role: 'admin' } })
    const { rerender } = render(<AuthedApp identity={first} />)
    rerender(<AuthedApp identity={{ ...first, onboardingRequired: true }} />)
    // Same account: the mount (and its QueryClient) survives re-renders.
    expect(new Set(queryClients).size).toBe(1)
    // The app opens on the identity that the bootstrap read.
    expect((queryClients[0] as QueryClient).getQueryData(['identity'])).toEqual(first)
    rerender(<AuthedApp identity={second} />)
    expect(new Set(queryClients).size).toBe(2)
  })
})
