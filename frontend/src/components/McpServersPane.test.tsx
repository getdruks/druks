import { onlineManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Route } from 'wouter'

import { api } from '../api/client'
import type { Account, Connection, McpServer } from '../api/types'
import { McpServersPane } from './McpServersPane'
import { ActionMessageProvider } from './MessageBar'
import { Page } from './Page'

const admin: Account = { id: '1', username: 'admin@acme.dev', role: 'admin', isDefault: true }
const product = {
  name: 'acme', title: 'Acme', url: 'https://acme.test/mcp', description: 'Shared documents.', usesServiceSignIn: false,
}
const server: McpServer = {
  name: product.name, url: product.url, isEnabled: true, isOauth: true, identityMode: 'shared',
  hasToken: true, builtin: false, credential: 'grant', service: null, scopes: null, clientId: null,
  redirectUri: 'https://druks.test/api/mcp-servers/oauth/callback', usesServiceSignIn: false,
  connection: null, keyHeader: null,
}
const sam: Connection = {
  id: '1', provider: 'acme', audience: 'mcp:acme', scopes: null, apps: [], identity: { email: 'sam@acme.dev' }, identityStatus: 'resolved',
  identityError: null, connectedAt: '2025-12-03T12:00:00Z', revokedAt: null, revokedReason: '',
}
const fresh = { ...server, isEnabled: false, hasToken: false, identityMode: null }
const service: McpServer = {
  ...server, credential: 'service_connection', identityMode: null, hasToken: false, service: 'docs', usesServiceSignIn: true,
}
const key: McpServer = { ...server, credential: 'headers', identityMode: null, isOauth: false, hasToken: false }
const consent = { authorizationUrl: 'https://acme.test/authorize' }
const detail = '?server=acme'

function show(rows: McpServer[], search = detail, isAdmin = true) {
  window.history.replaceState(null, '', '/settings/mcp' + search)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.spyOn(api, 'mcpServers').mockResolvedValue(rows)
  render(
    <QueryClientProvider client={client}>
      <ActionMessageProvider><Page inset><Route path="/settings/mcp"><McpServersPane isAdmin={isAdmin} /></Route></Page></ActionMessageProvider>
    </QueryClientProvider>,
  )
}

function tab() {
  const popup = {
    document: document.implementation.createHTMLDocument(),
    location: { assign: vi.fn() }, close: vi.fn(),
  }
  vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window)
  return popup
}

function type(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
}

function submit(name: string) {
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name }))
}

beforeEach(() => {
  vi.spyOn(api, 'mcpServerDirectory').mockResolvedValue([product])
  vi.spyOn(api, 'accounts').mockResolvedValue([admin])
  vi.spyOn(api, 'agents').mockResolvedValue([])
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  onlineManager.setOnline(true)
})

it('lists the servers for an unknown name and links the agents of a service', async () => {
  vi.mocked(api.agents).mockResolvedValue([{
    id: '93', slug: 'writer', name: 'Writer', services: ['docs'], description: 'Drafts', instructions: 'Write.',
    owner: admin, ownerId: admin.id, isPrivate: false, harness: 'claude', model: 'test', modelLabel: 'Test',
    skills: [], workflows: [], picture: null, numberId: null, parentId: null, fileName: null, channelId: null, billing: null, channelName: null,
    number: null, activity: { runs: 0, costUsd: 0, people: 0, lastAskAt: null },
  }])
  show([{ ...server, service: 'docs', identityMode: 'per_user' }], '?server=unknown')
  fireEvent.click(await screen.findByRole('link', { name: 'Acme' }))
  expect(location.search).toBe(detail)
  expect(await screen.findByRole('link', { name: 'Writer' })).toHaveProperty('pathname', '/agents/93')
  expect(screen.getByText('docs')).toBeTruthy()
  expect(await screen.findByText(/uses the account of admin@acme.dev/)).toBeTruthy()
})

it('takes nothing from a product with another address, and lists servers when the agents fail', async () => {
  vi.mocked(api.agents).mockRejectedValue(new Error('Offline'))
  show([{ ...server, url: 'https://custom.test/mcp' }], '')
  expect(await screen.findByText('custom.test/mcp')).toBeTruthy()
  expect(screen.queryByText('Shared documents.')).toBeNull()
  expect(screen.getByText('Unavailable')).toBeTruthy()
})

it.each(['success', 'failure'])('opens a tab in the click and handles %s while preparing consent', async outcome => {
  const popup = tab()
  let release: () => void = () => {}
  const pending = new Promise<void>(resolve => { release = resolve })
  vi.spyOn(api, 'connectMcpServer').mockImplementation(async () => {
    await pending
    if (outcome === 'failure') throw new Error('Registration timed out.')
    return consent
  })
  show([{ ...server, hasToken: false }], '')
  const connect = await screen.findByRole('button', { name: 'Connect Acme' })
  fireEvent.click(connect)
  expect(popup.document.title).toBe('Preparing sign-in for Acme…')
  expect(popup.document.body.textContent).toBe('Preparing sign-in for Acme…')
  expect((await screen.findByRole('status')).textContent).toBe('Preparing sign-in for Acme…')
  await waitFor(() => expect(connect).toHaveProperty('disabled', true))
  release()
  await waitFor(() => expect(connect).toHaveProperty('disabled', false))
  expect(screen.queryByRole('status')).toBeNull()
  if (outcome === 'success') {
    expect(popup.location.assign).toHaveBeenCalledWith(consent.authorizationUrl)
    expect(popup.close).not.toHaveBeenCalled()
  } else {
    expect(popup.close).toHaveBeenCalledOnce()
    expect(screen.getByRole('alert').textContent).toContain('Acme did not connect. Registration timed out.')
  }
})

it('opens the consent in the same tab when the browser blocks a new one', async () => {
  vi.spyOn(window, 'open').mockReturnValue(null)
  vi.spyOn(api, 'connectMcpServer').mockResolvedValue(consent)
  show([{ ...server, hasToken: false }], '')
  const connect = await screen.findByRole('button', { name: 'Connect Acme' })
  const assign = vi.fn()
  vi.stubGlobal('location', { ...window.location, assign })
  fireEvent.click(connect)
  await waitFor(() => expect(assign).toHaveBeenCalledWith(consent.authorizationUrl))
})

it('reports the outcome of the consent tab', async () => {
  show([fresh], '')
  await screen.findByRole('link', { name: 'Acme' })
  const callback = new BroadcastChannel('druks-mcp-connect')
  try {
    callback.postMessage({ name: 'acme', reason: 'it refused the sign-in (access_denied)' })
    expect((await screen.findByRole('alert')).textContent).toBe('Acme did not connect: it refused the sign-in (access_denied).')
    vi.mocked(api.mcpServers).mockResolvedValue([{ ...server, connection: sam }])
    callback.postMessage({ name: 'acme', reason: null })
    expect((await screen.findByRole('status')).textContent).toContain('Acme is connected as sam@acme.dev.')
  } finally {
    callback.close()
  }
})

it.each([true, false])('opens the service consent for admin=%s', async isAdmin => {
  tab()
  const connect = vi.spyOn(api, 'connectMcpServer').mockResolvedValue(consent)
  const personal = vi.spyOn(api, 'connectPersonalMcpServer').mockResolvedValue(consent)
  show([service], '', isAdmin)
  fireEvent.click(await screen.findByRole('button', { name: 'Connect Acme' }))
  if (isAdmin) {
    await waitFor(() => expect(connect).toHaveBeenCalledWith('acme', 'per_user'))
    expect(personal).not.toHaveBeenCalled()
  } else {
    await waitFor(() => expect(personal).toHaveBeenCalledWith('acme'))
    expect(connect).not.toHaveBeenCalled()
  }
})

it.each([true, false])('offers a different account for a service login only when Druks runs consent=%s', async manages => {
  show([{ ...service, credential: 'service_login', hasToken: true, usesServiceSignIn: !manages }])
  await screen.findByText("Druks's own account")
  expect(screen.getByText(/^Workflows that no person starts use it\./)).toBeTruthy()
  expect(screen.getByRole('link', { name: 'Change it in Connections' })).toHaveProperty('search', '?service=docs')
  expect(Boolean(screen.queryByRole('button', { name: 'Use another account' }))).toBe(manages)
  expect(Boolean(screen.queryByRole('button', { name: 'Change permissions' }))).toBe(manages)
  expect(screen.queryByRole('button', { name: 'Disconnect' })).toBeNull()
})

it.each([
  [['Sam'], /last person.*turns off for everyone/],
  [['Sam', 'Kim'], 'Only you sign out. Your agents work without Acme.'],
] as const)('changes and ends the sign-in of a member, and says who loses the server: %s', async (people, effect) => {
  tab()
  const connect = vi.spyOn(api, 'connectPersonalMcpServer').mockResolvedValue(consent)
  const disconnect = vi.spyOn(api, 'disconnectPersonalMcpServer').mockResolvedValue()
  vi.spyOn(api, 'mcpServerConnections').mockResolvedValue(people.map(accountUsername => ({ accountUsername })))
  show([{ ...server, identityMode: 'per_user' }], detail, false)
  fireEvent.click(await screen.findByRole('button', { name: 'Use another account' }))
  await waitFor(() => expect(connect).toHaveBeenCalledWith('acme'))
  await waitFor(() => expect(screen.getByText('Disconnect')).toHaveProperty('disabled', false))
  fireEvent.click(screen.getByText('Disconnect'))
  await screen.findByText(effect)
  submit('Disconnect')
  await waitFor(() => expect(disconnect).toHaveBeenCalledWith('acme'))
})

it('hides shared actions, off servers and the add page from a member', async () => {
  show([key, { ...key, name: 'mine', identityMode: 'per_user' }, { ...fresh, name: 'off' }, { ...service, name: 'service' }], '?view=add', false)
  expect(await screen.findByRole('button', { name: 'Set your key mine' })).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Connect service' })).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Set the key Acme' })).toBeNull()
  expect(screen.queryByText('off')).toBeNull()
  expect(screen.queryByText('Add server')).toBeNull()
  fireEvent.click(screen.getByRole('link', { name: 'Acme' }))
  await screen.findByText('Account')
  expect(screen.queryByRole('button')).toBeNull()
  expect(screen.queryByRole('combobox')).toBeNull()
  expect(screen.queryByText('Permissions')).toBeNull()
})

it.each([true, false])('sets a named header on the right route for personal=%s', async own => {
  const shared = vi.spyOn(api, 'setMcpServerHeaders').mockResolvedValue(key)
  const personal = vi.spyOn(api, 'setPersonalMcpServerHeaders').mockResolvedValue(key)
  show([{ ...key, identityMode: own ? 'per_user' : null }])
  fireEvent.click(await screen.findByRole('button', { name: own ? 'Set your key' : 'Set the key' }))
  expect(screen.queryByText('Remove the key')).toBeNull()
  type('Sign-in', 'header')
  type('Header', 'X-Api-Key')
  type(own ? 'Your key' : 'Key', 'k-1')
  submit('Save')
  await waitFor(() => expect(own ? personal : shared).toHaveBeenCalledWith('acme', { 'X-Api-Key': 'k-1' }))
  expect(own ? shared : personal).not.toHaveBeenCalled()
})

it('keeps the original header on replacement and retains the key after a failed save', async () => {
  const set = vi.spyOn(api, 'setPersonalMcpServerHeaders').mockRejectedValue(new Error('Invalid header name'))
  show([{ ...key, hasToken: true, keyHeader: 'X-Api-Key', identityMode: 'per_user' }])
  fireEvent.click(await screen.findByText('Change the key'))
  type('Your key', 'k-2')
  submit('Save')
  expect(await screen.findByText('Invalid header name')).toBeTruthy()
  expect(set).toHaveBeenCalledWith('acme', { 'X-Api-Key': 'k-2' })
  expect(screen.getByLabelText('Your key')).toHaveProperty('value', 'k-2')
})

it('asks again how to send an Authorization key, which can be another scheme', async () => {
  const set = vi.spyOn(api, 'setMcpServerHeaders').mockResolvedValue(key)
  show([{ ...key, hasToken: true, keyHeader: 'Authorization' }])
  fireEvent.click(await screen.findByText('Change the key'))
  type('Sign-in', 'header')
  type('Key', 'Basic c2Ft')
  submit('Save')
  await waitFor(() => expect(set).toHaveBeenCalledWith('acme', { Authorization: 'Basic c2Ft' }))
})

it('closes a dialog on Back and leaves its error behind', async () => {
  vi.spyOn(api, 'setMcpServerHeaders').mockRejectedValue(new Error('Acme refused it.'))
  show([{ ...key, name: 'wiki' }, key], '')
  fireEvent.click(await screen.findByRole('link', { name: 'Acme' }))
  fireEvent.click(await screen.findByRole('button', { name: 'Set the key' }))
  type('Key', 'k-1')
  submit('Save')
  await screen.findByText('Acme refused it.')
  window.history.back()
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  fireEvent.click(await screen.findByRole('button', { name: 'Set the key wiki' }))
  expect(within(screen.getByRole('dialog')).queryByRole('alert')).toBeNull()
})

it('says at once that a server did not turn off when the browser is offline', async () => {
  vi.spyOn(api, 'setMcpServerEnabled').mockRejectedValue(new Error('Failed to fetch'))
  show([server])
  await screen.findByLabelText('On or off')
  act(() => onlineManager.setOnline(false))
  type('On or off', 'off')
  expect((await screen.findByRole('alert')).textContent).toBe('Acme did not change. Failed to fetch')
})

it('saves a client with its trimmed ID', async () => {
  let finish: (saved: McpServer) => void = () => {}
  const set = vi.spyOn(api, 'setMcpServerClient').mockReturnValue(new Promise(resolve => { finish = resolve }))
  show([server])
  const change = await screen.findByRole('button', { name: 'Change OAuth client' })
  fireEvent.click(change)
  expect(screen.getByText('https://druks.test/api/mcp-servers/oauth/callback')).toBeTruthy()
  type('Client ID', ' new-id ')
  type('Client secret', 'acme-secret')
  submit('Save')
  await waitFor(() => expect(set).toHaveBeenCalledWith('acme', 'new-id', 'acme-secret'))
  const dialog = screen.getByRole('dialog')
  await waitFor(() => expect(within(dialog).getByText('Save')).toHaveProperty('disabled', true))
  fireEvent(dialog, new Event('cancel', { cancelable: true }))
  expect(within(dialog).getByText('Cancel')).toHaveProperty('disabled', true)
  // The dialog gives the focus back only to an enabled button.
  expect(change).toHaveProperty('disabled', false)
  finish(server)
  expect(await screen.findByText('Saved. Connect Acme to use the new client.')).toBeTruthy()
})

it('confirms the return to automatic registration', async () => {
  const remove = vi.spyOn(api, 'removeMcpServerClient').mockResolvedValue()
  show([{ ...server, clientId: 'old-id' }])
  fireEvent.click(await screen.findByText('Use automatic'))
  expect(remove).not.toHaveBeenCalled()
  submit('Use automatic')
  await waitFor(() => expect(remove).toHaveBeenCalledWith('acme'))
})

it('explains a missing redirect address and omits removal for a built-in server', async () => {
  show([{ ...server, redirectUri: null, builtin: true }])
  fireEvent.click(await screen.findByRole('button', { name: 'Change OAuth client' }))
  expect(screen.getByText('Set urls.endpoint to give the client a redirect address.')).toBeTruthy()
  fireEvent(screen.getByRole('dialog'), new Event('cancel', { cancelable: true }))
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(screen.queryByRole('button', { name: 'Remove' })).toBeNull()
})

it('requires a nonempty permission selection and saves a subset', async () => {
  vi.spyOn(api, 'mcpServerScopes').mockResolvedValue({ advertised: ['read', 'write'], requested: null })
  const set = vi.spyOn(api, 'setMcpServerScopes').mockResolvedValue(server)
  show([{ ...server, scopes: ['read', 'old'] }])
  await screen.findByText('2 of 3')
  fireEvent.click(screen.getByRole('button', { name: 'Change permissions' }))
  fireEvent.click(screen.getByLabelText('old'))
  fireEvent.click(screen.getByLabelText('read'))
  expect(screen.getByText('Save')).toHaveProperty('disabled', true)
  fireEvent.click(screen.getByLabelText('read'))
  submit('Save')
  await waitFor(() => expect(set).toHaveBeenCalledWith('acme', ['read']))
})

it('keeps a pinned permission when none are listed and can return to all', async () => {
  vi.spyOn(api, 'mcpServerScopes').mockResolvedValue({ advertised: [], requested: ['old'] })
  const remove = vi.spyOn(api, 'removeMcpServerScopes').mockResolvedValue()
  show([{ ...server, scopes: ['old'] }])
  fireEvent.click(await screen.findByRole('button', { name: 'Change permissions' }))
  expect(await screen.findByLabelText('old')).toHaveProperty('checked', true)
  expect(screen.queryByText('Save')).toBeNull()
  submit('Use all')
  await waitFor(() => expect(remove).toHaveBeenCalledWith('acme'))
})

it('counts the sign-ins that end before it removes a server', async () => {
  vi.spyOn(api, 'mcpServerConnections').mockResolvedValue(['a', 'b'].map(accountUsername => ({ accountUsername })))
  const remove = vi.spyOn(api, 'removeMcpServer').mockResolvedValue()
  show([{ ...server, identityMode: 'per_user', hasToken: false }])
  fireEvent.click(await screen.findByRole('button', { name: 'Remove' }))
  await screen.findByText('2 people sign out.')
  submit('Remove Acme')
  await waitFor(() => expect(remove).toHaveBeenCalledWith('acme'))
  expect(await screen.findByText('Acme is removed.')).toBeTruthy()
  expect(location.search).toBe('')
})

it('retries the directory, excludes installed names and searches descriptions', async () => {
  vi.mocked(api.mcpServerDirectory).mockRejectedValueOnce(new Error('Offline')).mockResolvedValue([
    product, { ...product, name: 'issues', title: 'Issues', description: 'Defects.' },
    { ...product, name: 'other', title: 'Other', description: 'Other.' },
  ])
  show([server], '?view=add')
  fireEvent.click(await screen.findByRole('button', { name: 'Try again' }))
  await screen.findByText('2 products')
  expect(screen.queryByRole('button', { name: 'Add Acme' })).toBeNull()
  type('Search products', 'defects')
  expect(screen.getByText('1 of 2')).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Add Issues' })).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Add Other' })).toBeNull()
})

it('adds once by name, keeps the choice on failure and retries consent alone', async () => {
  const popup = tab()
  const add = vi.spyOn(api, 'addDirectoryMcpServer').mockResolvedValue(fresh)
  const connect = vi.spyOn(api, 'connectMcpServer').mockRejectedValueOnce(new Error('Timed out.')).mockResolvedValue(consent)
  show([], '?view=add')
  fireEvent.click(await screen.findByRole('button', { name: 'Add Acme' }))
  fireEvent.click(screen.getByRole('radio', { name: /Each person’s own account/ }))
  submit('Continue to Acme')
  expect(await screen.findByText(/Acme is off.*Timed out/)).toBeTruthy()
  expect(add).toHaveBeenCalledWith('acme')
  expect(popup.close).toHaveBeenCalledOnce()
  submit('Continue to Acme')
  await waitFor(() => expect(popup.location.assign).toHaveBeenCalledWith(consent.authorizationUrl))
  expect(add).toHaveBeenCalledOnce()
  expect(connect).toHaveBeenNthCalledWith(2, 'acme', 'per_user')
})

it('adds custom OAuth without a key and asks whose account next', async () => {
  const create = vi.spyOn(api, 'createMcpServer').mockResolvedValue(fresh)
  show([], '?view=add')
  fireEvent.click(await screen.findByText('Custom server'))
  type('Name', '3-acme')
  type('Address', product.url)
  expect(screen.getByText('Continue')).toHaveProperty('disabled', true)
  type('Name', 'acme')
  submit('Continue')
  await screen.findByRole('radiogroup')
  expect(create).toHaveBeenCalledWith({ name: 'acme', url: product.url, is_oauth: true })
  submit('Cancel')
  expect(await screen.findByText('acme is added. It is off until you connect it.')).toBeTruthy()
})

it('shows a failed add in the custom form and keeps what the person typed', async () => {
  vi.spyOn(api, 'createMcpServer').mockRejectedValue(new Error("An MCP server named 'acme' already exists."))
  show([], '?view=add')
  fireEvent.click(await screen.findByText('Custom server'))
  type('Name', 'acme')
  type('Address', product.url)
  submit('Continue')
  const form = within(screen.getByRole('dialog'))
  expect((await form.findByRole('alert')).textContent).toContain('already exists')
  expect(form.getByLabelText('Name')).toHaveProperty('value', 'acme')
})

it('adds a personal bearer key without opening consent', async () => {
  const create = vi.spyOn(api, 'createMcpServer').mockResolvedValue(key)
  show([], '?view=add')
  fireEvent.click(await screen.findByText('Custom server'))
  type('Name', 'acme')
  type('Address', product.url)
  type('Sign-in', 'key')
  type('Whose key', 'own')
  type('Your key', 'example')
  submit('Add')
  await waitFor(() => expect(create).toHaveBeenCalledWith({
    name: 'acme', url: product.url, per_user: true, secret_headers: { Authorization: 'Bearer example' },
  }))
})

it('keeps the connected account when turned off', async () => {
  const account = { ...server, connection: sam }
  const toggle = vi.spyOn(api, 'setMcpServerEnabled').mockResolvedValue({ ...account, isEnabled: false })
  show([account])
  await screen.findByText('Connected on 3 December 2025')
  let reload: (rows: McpServer[]) => void = () => {}
  vi.mocked(api.mcpServers).mockClear().mockReturnValue(new Promise(resolve => { reload = resolve }))
  type('On or off', 'off')
  await waitFor(() => expect(api.mcpServers).toHaveBeenCalled())
  expect(toggle).toHaveBeenCalledWith('acme', false)
  expect(screen.queryByText(/Acme is off/)).toBeNull()
  reload([{ ...account, isEnabled: false }])
  await screen.findByText('Acme is off. New runs do not get its tools.')
  expect(screen.getByLabelText('On or off')).toHaveProperty('value', 'off')
  fireEvent.click(screen.getByRole('link', { name: 'MCP' }))
  expect(within(await screen.findByRole('region', { name: 'Off' })).getByText('sam@acme.dev')).toBeTruthy()
})

it('names the signed-out shared account and lets only the admin reconnect it', async () => {
  show([{ ...server, hasToken: false, connection: { ...sam, revokedAt: '2025-12-04T12:00:00Z', revokedReason: 'invalid_grant' } }], detail, false)
  const alert = await screen.findByRole('alert')
  expect(alert.textContent).toContain('Signed out on 4 December 2025. Workflows fail until an admin connects it again.')
  expect(screen.getByText('sam@acme.dev')).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Reconnect' })).toBeNull()
})

it('says that a server is signed out while it is off', async () => {
  show([{ ...server, isEnabled: false, hasToken: false, connection: { ...sam, revokedAt: '2025-12-04T12:00:00Z', revokedReason: 'invalid_grant' } }])
  expect(await screen.findByText('Signed out')).toBeTruthy()
})

it('ends a shared sign-in only after the admin confirms the account', async () => {
  const disconnect = vi.spyOn(api, 'disconnectMcpServer').mockResolvedValue()
  show([{ ...server, connection: sam }])
  fireEvent.click(await screen.findByText('Disconnect'))
  expect(screen.getByText(/sam@acme.dev signs out for everyone/)).toBeTruthy()
  expect(disconnect).not.toHaveBeenCalled()
  submit('Disconnect')
  await waitFor(() => expect(disconnect).toHaveBeenCalledWith('acme'))
})

it.each([true, false])('confirms key removal on the right route for personal=%s', async own => {
  const shared = vi.spyOn(api, 'removeMcpServerHeaders').mockResolvedValue()
  const personal = vi.spyOn(api, 'removePersonalMcpServerHeaders').mockResolvedValue()
  show([{ ...key, identityMode: own ? 'per_user' : null, hasToken: true, keyHeader: 'Authorization' }], detail, !own)
  fireEvent.click(await screen.findByText('Remove the key'))
  const dialog = screen.getByRole('dialog')
  expect(dialog.textContent).toContain(own ? 'Your agents work without Acme' : 'Workflows fail')
  submit('Remove the key')
  await waitFor(() => expect(own ? personal : shared).toHaveBeenCalledWith('acme'))
})

it('uses the directory sign-in rule before adding a service and omits the shared choice', async () => {
  vi.mocked(api.mcpServerDirectory).mockResolvedValue([{ ...product, usesServiceSignIn: true }])
  const add = vi.spyOn(api, 'addDirectoryMcpServer').mockResolvedValue(service)
  const connect = vi.spyOn(api, 'connectMcpServer').mockResolvedValue(consent)
  tab()
  show([], '')
  fireEvent.click(await screen.findByRole('link', { name: 'Add server' }))
  fireEvent.click(await screen.findByRole('button', { name: 'Add Acme' }))
  expect(screen.queryByRole('radio', { name: /One account/ })).toBeNull()
  expect(add).not.toHaveBeenCalled()
  submit('Continue to Acme')
  await waitFor(() => expect(connect).toHaveBeenCalledWith('acme', 'per_user'))
})

it('lets a member disconnect from a server that is off', async () => {
  show([{ ...server, isEnabled: false, identityMode: 'per_user', hasToken: true, connection: sam }], detail, false)
  expect(await screen.findByRole('button', { name: 'Disconnect' })).toBeTruthy()
  expect(screen.queryByLabelText('On or off')).toBeNull()
})
