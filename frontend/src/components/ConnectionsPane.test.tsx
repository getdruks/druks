import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { Route } from 'wouter'

import { api } from '../api/client'
import type { Connection, Service } from '../api/types'
import { acme, personal, sam } from '../test/connections'
import { ConnectionsPane } from './ConnectionsPane'
import { ActionMessageProvider } from './MessageBar'
import { Page } from './Page'

const detail = '?service=acme'
const setup = detail + '&view=connect'
const account = { ...personal, connections: [sam] }
const choice = {
  methods: { ...acme.methods, ...personal.methods },
  fields: [...acme.fields, ...personal.fields].map(field => ({ ...field, isRequired: false })),
}
const sharedKey = { ...acme, ...choice, connected: true, isSetUp: true, connectedMethod: 'api_key', savedSecrets: ['api_key'] }
const signIn = { ...personal, ...choice, connectedMethod: 'sign_in' }
const app = {
  ...acme, hasInstall: true, returnsCredentials: true, sharedMethods: ['jwt'], methods: { jwt: ['private_key'] },
  createUrl: '/create', fields: [
    { name: 'app_id', label: 'App ID', type: 'str', multiline: false, help: '', isRequired: true },
    { name: 'private_key', label: 'Private key', type: 'secret', multiline: true, help: '', isRequired: true },
    { name: 'webhook_secret', label: 'Webhook secret', type: 'secret', multiline: false, help: '', isRequired: true },
  ],
}
const active = {
  ...app, connected: true, isSetUp: true, connectedMethod: 'jwt', installUrl: '/approve',
  savedSecrets: ['private_key', 'webhook_secret'], facts: { app_id: '123', client_id: 'client', installations: ['acme', 'acme-labs'] },
}

function show(service: Service, search = detail, isAdmin = true, signIns: Connection[] = []) {
  window.history.replaceState(null, '', '/settings/connections' + search)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.spyOn(api, 'services').mockResolvedValue([service])
  vi.spyOn(api, 'mcpServers').mockResolvedValue([])
  vi.spyOn(api, 'agents').mockResolvedValue([])
  vi.spyOn(api, 'listConnections').mockResolvedValue(signIns)
  render(<QueryClientProvider client={client}>
    <ActionMessageProvider><Page inset><Route path="/settings/connections"><ConnectionsPane isAdmin={isAdmin} /></Route></Page></ActionMessageProvider>
  </QueryClientProvider>)
}

function tab() {
  return vi.spyOn(window, 'open').mockReturnValue({} as Window)
}

function type(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
}

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

it('allows a member to sign in but hides the company controls even on a setup link', async () => {
  show(personal, setup, false)
  expect(await screen.findByRole('button', { name: 'Connect' })).toBeTruthy()
  expect(screen.queryByText('Change')).toBeNull()
  expect(screen.queryByText('Disconnect')).toBeNull()
  expect(screen.queryByText('Sign-in app')).toBeNull()
})

it('lets a person disconnect a sign-in to a service that is off, and leaves out an MCP sign-in', async () => {
  show(personal, '', true, [
    { ...sam, provider: 'old_crm', audience: 'service:old_crm' }, { ...sam, id: '2', provider: 'docs', audience: 'mcp:docs' },
  ])
  const disconnect = vi.spyOn(api, 'disconnectConnection').mockResolvedValue(undefined)
  const off = within(await screen.findByRole('table', { name: 'Services that are off' }))
  expect(off.getAllByRole('row')).toHaveLength(2)
  fireEvent.click(off.getByRole('button', { name: 'Disconnect' }))
  await waitFor(() => expect(disconnect).toHaveBeenCalledWith('1'))
})

it('changes only the chosen permission and omits removed apps', async () => {
  const update = vi.spyOn(api, 'setConnectionApps').mockResolvedValue(sam)
  show({ ...account, connections: [{ ...sam, apps: ['old', 'reader'] }], signInApps: ['reader', 'writer'], sharedApps: ['writer'] })
  fireEvent.click(await screen.findByRole('checkbox', { name: /Let Writer/ }))
  await waitFor(() => expect(update).toHaveBeenCalledWith(sam.id, ['reader', 'writer']))
})

it('offers a new account without showing a replaced sign-in', async () => {
  show({ ...account, multipleAccounts: false, connections: [sam, { ...sam, id: '2', revokedAt: sam.connectedAt, revokedReason: 'replaced' }] })
  expect(await screen.findByText('Use another account')).toBeTruthy()
  expect(screen.queryByText('Signed out')).toBeNull()
  expect(screen.queryByText('Reconnect')).toBeNull()
})

it('asks for a missing permission on the correct account', async () => {
  const open = tab()
  show({ ...account, scopes: ['write'], scopeApps: { write: ['writer'] } })
  fireEvent.click(await screen.findByRole('button', { name: 'Reconnect' }))
  expect(open).toHaveBeenCalledWith(`/api/oauth/acme/connect?connection=${sam.id}`, '_blank')
})

it('confirms the whole service separately and refreshes the page', async () => {
  const remove = vi.spyOn(api, 'disconnectService').mockResolvedValue(undefined)
  show(account)
  fireEvent.click(await screen.findByText('Disconnect'))
  expect(remove).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('radio', { name: /Acme for everyone/ }))
  vi.mocked(api.services).mockResolvedValue([acme])
  fireEvent.click(screen.getByText('Disconnect for everyone'))
  expect(await screen.findByText('Not connected')).toBeTruthy()
  expect(remove).toHaveBeenCalledWith('acme')
})

it('names the account, keeps a failed disconnect open and permits retry', async () => {
  const remove = vi.spyOn(api, 'disconnectConnection').mockRejectedValueOnce(new Error('Offline')).mockResolvedValue(undefined)
  show(account, detail, false)
  fireEvent.click(await screen.findByText('Disconnect'))
  const modal = within(screen.getByRole('dialog', { name: 'Disconnect sam@acme.dev?' }))
  fireEvent.click(modal.getByText('Disconnect'))
  expect(await modal.findByRole('alert')).toHaveProperty('textContent', 'Offline')
  vi.mocked(api.services).mockResolvedValue([personal])
  fireEvent.click(modal.getByText('Disconnect'))
  await screen.findByText('Not connected')
  expect(remove).toHaveBeenLastCalledWith(sam.id)
})

it('shows plain text on the list and the provider download link only on its page', async () => {
  show({ ...active, description: 'After you connect it, [download the app](/app.zip).' }, '?service=missing')
  expect(await screen.findByText(/download the app/)).toBeTruthy()
  expect(screen.queryByRole('link', { name: 'download the app' })).toBeNull()
  expect(screen.queryByText('App ID')).toBeNull()
  fireEvent.click(screen.getByRole('link', { name: 'Acme' }))
  expect(await screen.findByRole('link', { name: 'download the app' })).toHaveProperty('pathname', '/app.zip')
})

it('opens setup from the detail, discloses paste and preserves PEM lines on save', async () => {
  const save = vi.spyOn(api, 'connectService').mockResolvedValue(active)
  show(app)
  expect(await screen.findByText('Not connected')).toBeTruthy()
  expect(screen.queryByLabelText('App ID')).toBeNull()
  fireEvent.click(screen.getByText('Connect'))
  expect(await screen.findByText('Create it at Acme')).toHaveProperty('pathname', '/create')
  expect(screen.queryByLabelText('App ID')).toBeNull()
  fireEvent.click(screen.getByText('I already have an app'))
  type('App ID', '123')
  type('Private key', 'first\nsecond\n')
  type('Webhook secret', 'secret')
  vi.mocked(api.services).mockResolvedValue([active])
  fireEvent.click(screen.getByText('Save'))
  expect(await screen.findByText(/Installations: acme, acme-labs/)).toBeTruthy()
  expect(save).toHaveBeenCalledWith('acme', { app_id: '123', private_key: 'first\nsecond\n', webhook_secret: 'secret' })
})

it('keeps plain values after a rejected paste but discards the secret', async () => {
  vi.spyOn(api, 'connectService').mockRejectedValue(new Error('Refused'))
  show({ ...personal, connected: false, isSetUp: false, savedSecrets: [], facts: {} }, setup)
  await screen.findByText('Open the guide')
  type('Client ID', 'new')
  type('Client secret', 'secret')
  fireEvent.click(screen.getByText('Save'))
  expect(await screen.findByRole('alert')).toHaveProperty('textContent', 'Refused')
  expect(screen.getByLabelText('Client ID')).toHaveProperty('value', 'new')
  expect(screen.getByLabelText('Client secret')).toHaveProperty('value', '')
})

it('hides saved fields until Change and sends only the new secret', async () => {
  const save = vi.spyOn(api, 'connectService').mockResolvedValue(active)
  show(active)
  await screen.findByText(/Installations: acme/)
  expect(screen.queryByLabelText('Private key')).toBeNull()
  expect(screen.getByRole('link', { name: 'Open the guide' })).toHaveProperty('href', active.docs)
  fireEvent.click(screen.getByText('Change'))
  expect(screen.getByLabelText('App ID')).toHaveProperty('value', '123')
  expect(screen.getByLabelText('Private key')).toHaveProperty('placeholder', 'Saved')
  type('Webhook secret', 'new')
  fireEvent.click(screen.getByText('Save'))
  await waitFor(() => expect(save).toHaveBeenCalledWith('acme', { webhook_secret: 'new' }))
})

it('warns about the people affected and requires the secret for a new client', async () => {
  show({ ...personal, peopleCount: 6 })
  fireEvent.click(await screen.findByText('Change'))
  type('Client ID', 'new')
  expect(screen.getByText('This signs out 6 people.')).toBeTruthy()
  expect(screen.getByText('Save')).toHaveProperty('disabled', true)
  type('Client secret', 'new secret')
  expect(screen.getByText('Save')).toHaveProperty('disabled', false)
})

it('opens only the secret for a refused event', async () => {
  show({ ...active, webhookRefusedAt: sam.connectedAt }, '')
  fireEvent.click(await screen.findByText('Change the webhook secret'))
  expect(screen.getByLabelText('Webhook secret')).toBeTruthy()
  expect(screen.queryByLabelText('Private key')).toBeNull()
})

it('also asks for the secret of a method that the provider signs events with', async () => {
  show({ ...active, webhookSecretStoredIn: 'private_key', webhookRefusedAt: sam.connectedAt }, '')
  fireEvent.click(await screen.findByText('Change the webhook secret'))
  expect(screen.getByLabelText('Webhook secret')).toBeTruthy()
  expect(screen.getByLabelText('Private key')).toBeTruthy()
})

it.each([null, 'Manager'])('locks managed settings and shows proved accounts for %s', async managedBy => {
  show({ ...active, managed: true, managedBy })
  expect(await screen.findByText(/Installations: acme, acme-labs/)).toBeTruthy()
  expect(screen.getByText(`${managedBy ?? 'An admin'} set this up`)).toBeTruthy()
  expect(screen.queryByText('Change')).toBeNull()
  expect(screen.queryByText('Open the guide')).toBeNull()
  expect(screen.queryByText('Disconnect')).toBeNull()
})

it.each([true, false])('opens the install and refreshes the page after consent, managed %s', async managed => {
  const open = tab()
  const waiting = { ...acme, managed, isSetUp: true, hasInstall: true, installUrl: '/approve', sharedMethods: ['oauth'], facts: { client_id: 'id' } }
  show(waiting, setup)
  fireEvent.click(await screen.findByText('Continue to Acme'))
  expect(open).toHaveBeenCalledWith('/approve', '_blank')
  const callback = new BroadcastChannel('druks-service-connect')
  try {
    callback.postMessage({ slug: 'acme', reason: 'cancelled' })
    expect((await screen.findByRole('alert')).textContent).toContain('Acme did not connect: cancelled.')
    vi.mocked(api.services).mockResolvedValue([{ ...waiting, connected: true, facts: { team: 'Acme' } }])
    callback.postMessage({ slug: 'acme', reason: null })
    expect(await screen.findByText('Team: Acme')).toBeTruthy()
  } finally { callback.close() }
})

it('offers app access for the new sign-in only', async () => {
  tab()
  show({ ...personal, signInApps: ['reader'] }, '')
  fireEvent.click(await screen.findByText('Connect'))
  vi.mocked(api.services).mockResolvedValue([{ ...account, signInApps: ['reader'] }])
  const callback = new BroadcastChannel('druks-service-connect')
  try {
    callback.postMessage({ slug: 'acme', reason: null })
    expect(await screen.findByRole('dialog', { name: 'sam@acme.dev is connected' })).toBeTruthy()
    expect(screen.getByRole('checkbox', { name: /Let Reader use it too/ })).toHaveProperty('checked', false)
  } finally { callback.close() }
})

it('switches between a key and the app without sending hidden fields', async () => {
  const save = vi.spyOn(api, 'connectService').mockResolvedValue(acme)
  show({
    ...acme, sharedMethods: ['api_key', 'oauth'], hasInstall: true,
    methods: { ...acme.methods, oauth: ['client_id', 'client_secret'] },
    fields: [...acme.fields, ...personal.fields],
  }, setup)
  await screen.findByText('Approve it at Acme')
  type('Client ID', 'discard')
  fireEvent.click(screen.getByText('Use an API key instead'))
  expect(screen.queryByText('Approve it at Acme')).toBeNull()
  expect(screen.queryByLabelText('Client ID')).toBeNull()
  type('API key', 'secret')
  fireEvent.click(screen.getByRole('button', { name: 'Connect' }))
  await waitFor(() => expect(save).toHaveBeenCalledWith('acme', { api_key: 'secret' }))
})

it('continues setup with a personal sign-in when the admin chooses a client', async () => {
  const save = vi.spyOn(api, 'connectService').mockResolvedValue(signIn)
  const open = tab()
  show({ ...acme, ...choice }, setup)
  await screen.findByLabelText('API key')
  type('API key', 'discard')
  fireEvent.click(screen.getByText('Let each person sign in instead'))
  expect(screen.getByText('Create the app at Acme')).toBeTruthy()
  expect(screen.queryByLabelText('API key')).toBeNull()
  type('Client ID', 'old')
  expect(screen.getByText('Save')).toHaveProperty('disabled', true)
  type('Client secret', 'secret')
  vi.mocked(api.services).mockResolvedValue([signIn])
  fireEvent.click(screen.getByText('Save'))
  fireEvent.click(await screen.findByRole('button', { name: 'Connect' }))
  expect(save).toHaveBeenCalledWith('acme', { client_id: 'old', client_secret: 'secret' })
  expect(window.location.search).toBe(setup)
  expect(open).toHaveBeenCalledWith('/api/oauth/acme/connect', '_blank')
})

it('warns that saving the sign-in client deletes the key without an approval step', async () => {
  show(sharedKey)
  fireEvent.click(await screen.findByText('Change'))
  fireEvent.click(screen.getByText('Let each person sign in instead'))
  expect(screen.getByText('When you save the sign-in client, Druks deletes the key.')).toBeTruthy()
  expect(screen.getByLabelText('Client secret')).toBeTruthy()
})

it('warns before replacing the client and shows the shared key after everyone signs out', async () => {
  const save = vi.spyOn(api, 'connectService').mockResolvedValue(sharedKey)
  show({ ...signIn, peopleCount: 1, connections: [sam] })
  fireEvent.click(await screen.findByText('Change'))
  fireEvent.click(screen.getByText('Use an API key instead'))
  expect(screen.getByText('This signs out 1 person.')).toBeTruthy()
  expect(screen.queryByLabelText('Client ID')).toBeNull()
  type('API key', 'key')
  const signedOut = { ...sam, revokedAt: sam.connectedAt, revokedReason: 'client_replaced' }
  vi.mocked(api.services).mockResolvedValue([{ ...sharedKey, connections: [signedOut] }])
  fireEvent.click(screen.getByText('Save'))
  await screen.findByText('Key')
  expect(save).toHaveBeenCalledWith('acme', { api_key: 'key' })
  expect(screen.queryByText('Your account')).toBeNull()
  expect(screen.queryByText(/Signed out/)).toBeNull()
})

it('shows the accounts of a service by name', async () => {
  show({ ...active, facts: { accounts: { '101': 'North', '102': 'South' } } })
  expect(await screen.findByText('Accounts: North, South')).toBeTruthy()
})

it('moves to approval when the provider sends back the app', async () => {
  show(app, setup)
  await screen.findByText('Create it at Acme')
  vi.mocked(api.services).mockResolvedValue([{ ...active, facts: { client_id: 'client', installations: [] } }])
  const callback = new BroadcastChannel('druks-service-connect')
  try {
    callback.postMessage({ slug: 'acme', reason: null })
    expect(await screen.findByText('Continue to Acme')).toBeTruthy()
    expect(screen.queryByText('Create it at Acme')).toBeNull()
  } finally { callback.close() }
})

