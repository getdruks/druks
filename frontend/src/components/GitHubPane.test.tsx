import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import type { Connection } from '../api/types'
import { GitHubPane } from './GitHubPane'

const github = { slug: 'github', title: 'Github', connected: true, facts: { slug: 'druks-acme' } }
const ana = { id: 'grant-1', provider: 'github', identity: { subject: '100', login: 'ana' }, revokedAt: null }
const bea = { id: 'grant-2', provider: 'github', identity: { subject: '200', login: 'bea' }, revokedAt: null }

function renderPane(connections: Partial<Connection>[]) {
  const fetchMock = vi.fn(async (url: string, request?: RequestInit) => {
    if (url === '/api/services') return new Response(JSON.stringify([github]))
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
      <GitHubPane />
    </QueryClientProvider>,
  )
  return fetchMock
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('shows the tag and a connect link that comes back to this page', async () => {
  window.history.replaceState(null, '', '/apps/chat/settings/channels')
  renderPane([])

  expect(await screen.findByText('@druks-acme')).toBeTruthy()
  expect(screen.getByRole('link', { name: 'Connect GitHub' }).getAttribute('href')).toBe(
    '/api/oauth/github/connect?next=%2Fapps%2Fchat%2Fsettings%2Fchannels',
  )
})

it('shows the connected GitHub login and disconnects it', async () => {
  const fetchMock = renderPane([ana])

  expect(await screen.findByText('ana')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Disconnect ana' }))

  expect(await screen.findByRole('link', { name: 'Connect GitHub' })).toBeTruthy()
  expect(fetchMock.mock.calls.some(([url, request]) =>
    url === '/api/oauth/connections/grant-1' && request?.method === 'DELETE',
  )).toBe(true)
})

it('lists each live GitHub login and disconnects only the one asked', async () => {
  const fetchMock = renderPane([
    ana,
    bea,
    { ...bea, id: 'grant-3', identity: { subject: '300', login: 'cleo' }, revokedAt: '2026-12-01T00:00:00Z' },
  ])

  expect(await screen.findByText('ana')).toBeTruthy()
  expect(screen.getByText('bea')).toBeTruthy()
  expect(screen.queryByText('cleo')).toBeNull()
  expect(screen.getAllByRole('button', { name: /^Disconnect / })).toHaveLength(2)
  fireEvent.click(screen.getByRole('button', { name: 'Disconnect bea' }))

  await waitFor(() => expect(screen.queryByText('bea')).toBeNull())
  expect(screen.getByText('ana')).toBeTruthy()
  expect(screen.queryByRole('link', { name: 'Connect GitHub' })).toBeNull()
  const deletes = fetchMock.mock.calls.filter(([, request]) => request?.method === 'DELETE')
  expect(deletes.map(([url]) => url)).toEqual(['/api/oauth/connections/grant-2'])
})
