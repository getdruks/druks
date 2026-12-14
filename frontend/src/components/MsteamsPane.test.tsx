import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { MsteamsPane } from './MsteamsPane'

const ana = {
  id: 'grant-1',
  provider: 'microsoft_teams',
  identity: { subject: '8a1f3c7e', name: 'Ana Lima', email: 'ana@example.com' },
  revokedAt: null,
}

function renderPane(connections: object[]) {
  const fetchMock = vi.fn(async (url: string, request?: RequestInit) => {
    if (url === '/api/oauth/connections') return new Response(JSON.stringify(connections))
    if (url === '/api/oauth/connections/grant-1' && request?.method === 'DELETE') {
      connections.length = 0
      return new Response(null, { status: 204 })
    }
    return new Response('{}', { status: 404 })
  })
  vi.stubGlobal('fetch', fetchMock)
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <MsteamsPane />
    </QueryClientProvider>,
  )
  return fetchMock
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('shows a connect link that comes back to this page', async () => {
  window.history.replaceState(null, '', '/apps/chat/settings/channels')
  renderPane([{ ...ana, provider: 'outlook_mail' }])

  const link = await screen.findByRole('link', { name: 'Connect Microsoft Teams' })
  expect(link.getAttribute('href')).toBe(
    '/api/oauth/microsoft_teams/connect?next=%2Fapps%2Fchat%2Fsettings%2Fchannels',
  )
})

it('shows the connected Microsoft account and disconnects it', async () => {
  const fetchMock = renderPane([ana])

  expect(await screen.findByText('Ana Lima')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Disconnect' }))

  expect(await screen.findByRole('link', { name: 'Connect Microsoft Teams' })).toBeTruthy()
  expect(fetchMock.mock.calls.some(([url, request]) =>
    url === '/api/oauth/connections/grant-1' && request?.method === 'DELETE',
  )).toBe(true)
})
