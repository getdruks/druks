import { expect, it } from 'vitest'

import type { Connection, McpServer } from '../api/types'
import { serverState } from './mcpServers'

const live: Connection = {
  id: '1', provider: 'acme', audience: 'mcp:acme', scopes: null, apps: [], identity: { email: 'sam@acme.dev' }, identityStatus: 'resolved',
  identityError: null, connectedAt: '2026-12-01T10:00:00Z', revokedAt: null, revokedReason: '',
}
const ended = { ...live, revokedAt: '2026-12-02T10:00:00Z', revokedReason: 'invalid_grant' }
const shared: McpServer = {
  name: 'acme', url: 'https://acme.test/mcp', isEnabled: true, isOauth: true, identityMode: 'shared', hasToken: false,
  connection: null, builtin: false, credential: 'grant', service: null, scopes: null, clientId: null, redirectUri: null,
  keyHeader: null, usesServiceSignIn: false,
}
const own: McpServer = { ...shared, identityMode: 'per_user' }
const service: McpServer = { ...shared, credential: 'service_connection', usesServiceSignIn: true, identityMode: null }
const key: McpServer = { ...shared, isOauth: false, identityMode: null, credential: 'headers' }
const attention = 'Needs attention'

it.each<[string, McpServer, boolean, string, string, string | undefined, string | undefined]>([
  ['shared, signed out, admin', { ...shared, connection: ended }, true, attention, 'Signed out', 'Reconnect', 'Everyone uses this account. Workflows fail until you connect it again or turn it off.'],
  ['shared, signed out, member', { ...shared, connection: ended }, false, attention, 'Signed out', undefined, 'Everyone uses this account. Workflows fail until an admin connects it again.'],
  ['never connected', { ...shared, identityMode: null }, true, attention, 'Not connected', 'Connect', 'Workflows fail until you connect it or turn it off.'],
  ['own, signed out', { ...own, connection: ended }, false, attention, 'Signed out', 'Reconnect', 'Your account. Your agents work without it until you connect it again.'],
  ['own, disconnected by the person', { ...own, connection: { ...ended, revokedReason: 'user' } }, false, 'On', 'Not connected', 'Connect', undefined],
  ['service, signed out', { ...service, connection: ended }, false, attention, 'Signed out', 'Reconnect', 'Your account. Your workflows fail until you connect it again.'],
  ['service, not connected', service, true, attention, 'Not connected', 'Connect', 'Your account. Your workflows fail until you connect it.'],
  ['service login', { ...service, credential: 'service_login', hasToken: true }, true, 'On', "Druks's own account", undefined, undefined],
  ['no shared key, admin', key, true, attention, 'No key', 'Set the key', 'Workflows fail until you set the key or turn it off.'],
  ['no shared key, member', key, false, attention, 'No key', undefined, 'Workflows fail until an admin sets the key.'],
  ['no key of the person', { ...key, identityMode: 'per_user' }, false, 'On', 'No key', 'Set your key', undefined],
  ['connected', { ...shared, connection: live, hasToken: true }, true, 'On', 'sam@acme.dev', undefined, undefined],
  ['connected with no name', { ...own, connection: { ...live, identity: {} }, hasToken: true }, false, 'On', 'Connected', undefined, undefined],
  ['off', { ...shared, connection: live, hasToken: true, isEnabled: false }, true, 'Off', 'sam@acme.dev', undefined, undefined],
])('describes a server: %s', (_, server, isAdmin, group, status, action, warning) => {
  expect(serverState(server, isAdmin)).toMatchObject({ group, status, action, warning })
})
