import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import type { Connection } from '../api/types'
import { MsteamsPane } from './MsteamsPane'

const ana = {
  id: 'grant-1',
  provider: 'microsoft_teams',
  identity: { subject: '8a1f3c7e', name: 'Ana Lima', email: 'ana@example.com' },
  revokedAt: null,
}
const bea = {
  id: 'grant-2',
  provider: 'microsoft_teams',
  identity: { subject: '9b2e4d8f', name: 'Bea Souza', email: 'bea@example.com' },
  revokedAt: null,
}

function renderPane(connections: Partial<Connection>[]) {
  const fetchMock = vi.fn(async (url: string, request?: RequestInit) => {
    if (url === '/api/oauth/connections') return new Response(JSON.stringify(connections))
    const index = connections.findIndex((connection) => url === `/api/oauth/connections/${connection.id}`)
    if (index !== -1 && request?.method === 'DELETE') {
      connections.splice(index, 1)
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

  expect(await screen.findByText('ana@example.com')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Disconnect ana@example.com' }))

  expect(await screen.findByRole('link', { name: 'Connect Microsoft Teams' })).toBeTruthy()
  expect(fetchMock.mock.calls.some(([url, request]) =>
    url === '/api/oauth/connections/grant-1' && request?.method === 'DELETE',
  )).toBe(true)
})

it('lists each live Microsoft account and disconnects only the one asked', async () => {
  const fetchMock = renderPane([
    ana,
    bea,
    { ...bea, id: 'grant-3', identity: { subject: '0c3f5e9a', name: 'Cleo Reis' }, revokedAt: '2026-12-01T00:00:00Z' },
  ])

  expect(await screen.findByText('ana@example.com')).toBeTruthy()
  expect(screen.getByText('bea@example.com')).toBeTruthy()
  expect(screen.queryByText('Cleo Reis')).toBeNull()
  expect(screen.getAllByRole('button', { name: /^Disconnect / })).toHaveLength(2)
  fireEvent.click(screen.getByRole('button', { name: 'Disconnect bea@example.com' }))

  await waitFor(() => expect(screen.queryByText('bea@example.com')).toBeNull())
  expect(screen.getByText('ana@example.com')).toBeTruthy()
  expect(screen.queryByRole('link', { name: 'Connect Microsoft Teams' })).toBeNull()
  const deletes = fetchMock.mock.calls.filter(([, request]) => request?.method === 'DELETE')
  expect(deletes.map(([url]) => url)).toEqual(['/api/oauth/connections/grant-2'])
})
