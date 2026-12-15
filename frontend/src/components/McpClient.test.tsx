import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import { McpServersPane } from './SettingsPanes'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

function renderPane(clientId: string | null = null, identityMode: string | null = 'shared') {
  vi.spyOn(api, 'mcpServers').mockResolvedValue([{
    name: 'acme', url: 'https://acme.test/mcp', isEnabled: true,
    isOauth: true, identityMode, builtin: false, hasToken: true,
    credential: 'grant' as const, service: null, scopes: null,
    clientId, redirectUri: 'https://druks.test/api/mcp-servers/oauth/callback',
  }])
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><McpServersPane isAdmin /></QueryClientProvider>)
  return confirm
}

it('sets the typed client after the admin confirms that the connections end', async () => {
  const confirm = renderPane()
  const set = vi.spyOn(api, 'setMcpServerClient').mockResolvedValue({} as never)

  fireEvent.click(await screen.findByRole('button', { name: 'OAuth client' }))
  fireEvent.change(screen.getByLabelText(/Client ID/), { target: { value: ' acme-id ' } })
  fireEvent.change(screen.getByLabelText(/Client secret/), { target: { value: 'acme-secret' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save client' }))

  await waitFor(() => expect(set).toHaveBeenCalledWith('acme', 'acme-id', 'acme-secret'))
  expect(confirm.mock.calls[0]![0]).toContain('Every connection of acme ends, and the server is disabled')
})

it('keeps the typed client when the admin declines', async () => {
  renderPane().mockReturnValue(false)
  const set = vi.spyOn(api, 'setMcpServerClient').mockResolvedValue({} as never)

  fireEvent.click(await screen.findByRole('button', { name: 'OAuth client' }))
  fireEvent.change(screen.getByLabelText(/Client ID/), { target: { value: 'acme-id' } })
  fireEvent.change(screen.getByLabelText(/Client secret/), { target: { value: 'acme-secret' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save client' }))

  expect(set).not.toHaveBeenCalled()
  expect(screen.getByLabelText(/Client ID/)).toHaveProperty('value', 'acme-id')
})

it('shows the redirect URI and offers no removal while no client is set', async () => {
  renderPane()

  fireEvent.click(await screen.findByRole('button', { name: 'OAuth client' }))

  expect(screen.getByText('https://druks.test/api/mcp-servers/oauth/callback')).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Remove client' })).toBeNull()
})

it('sets a client on a server with no connection without the warning', async () => {
  const confirm = renderPane(null, null)
  const set = vi.spyOn(api, 'setMcpServerClient').mockResolvedValue({} as never)

  fireEvent.click(await screen.findByRole('button', { name: 'OAuth client' }))
  fireEvent.change(screen.getByLabelText(/Client ID/), { target: { value: 'acme-id' } })
  fireEvent.change(screen.getByLabelText(/Client secret/), { target: { value: 'acme-secret' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save client' }))

  await waitFor(() => expect(set).toHaveBeenCalledWith('acme', 'acme-id', 'acme-secret'))
  expect(confirm).not.toHaveBeenCalled()
})

it('saves a new secret of the set client without the warning that connections end', async () => {
  const confirm = renderPane('acme-id')
  const set = vi.spyOn(api, 'setMcpServerClient').mockResolvedValue({} as never)

  fireEvent.click(await screen.findByRole('button', { name: 'OAuth client (set)' }))
  expect(screen.getByLabelText(/Client ID/)).toHaveProperty('value', 'acme-id')
  fireEvent.change(screen.getByLabelText(/Client secret/), { target: { value: 'new-secret' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save client' }))

  await waitFor(() => expect(set).toHaveBeenCalledWith('acme', 'acme-id', 'new-secret'))
  expect(confirm).not.toHaveBeenCalled()
})

it('removes the set client after the admin confirms', async () => {
  renderPane('acme-id')
  const remove = vi.spyOn(api, 'removeMcpServerClient').mockResolvedValue()

  fireEvent.click(await screen.findByRole('button', { name: 'OAuth client (set)' }))
  fireEvent.click(screen.getByRole('button', { name: 'Remove client' }))

  await waitFor(() => expect(remove).toHaveBeenCalledWith('acme'))
})
