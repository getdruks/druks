import type { Agent, McpServer, McpServerDirectoryEntry } from '../api/types'
import { connectionIdentity } from './connections'
import { absDay, calendarDaysSince, zonedParts } from './format'

export type IdentityMode = NonNullable<McpServer['identityMode']>

type State = { status: string; action?: string; impact?: string }

export const mcpPath = '/settings/mcp'

function keyState(hasKey: boolean, own: boolean, isAdmin: boolean): State {
  if (hasKey) return { status: own ? 'Your key' : 'A key' }
  if (own) return { status: 'No key', action: 'Set your key' }
  const fix = isAdmin ? 'you set the key or turn it off' : 'an admin sets the key'
  return { status: 'No key', action: 'Set the key', impact: `Workflows fail until ${fix}.` }
}

function signInState(server: McpServer, own: boolean, isSignedOut: boolean, isAdmin: boolean): State {
  if (server.hasToken) return { status: (server.connection && connectionIdentity(server.connection)) ?? 'Connected' }
  const state = isSignedOut ? { status: 'Signed out', action: 'Reconnect' } : { status: 'Not connected', action: 'Connect' }
  const again = isSignedOut ? ' again' : ''
  if (server.usesServiceSignIn) return { ...state, impact: `Your workflows fail until you connect it${again}.` }
  if (!own) {
    const fix = isAdmin ? `you connect it${again} or turn it off` : `an admin connects it${again}`
    return { ...state, impact: `Workflows fail until ${fix}.` }
  }
  if (isSignedOut) return { ...state, impact: 'Your agents work without it until you connect it again.' }
  return state
}

export function serverState(server: McpServer, isAdmin: boolean) {
  const { isEnabled, isOauth, hasToken, identityMode, credential, connection, usesServiceSignIn } = server
  const own = usesServiceSignIn || identityMode === 'per_user'
  const key = credential === 'headers'
  const serviceLogin = credential === 'service_login'
  // A person who disconnects is not signed out. They have no sign-in.
  const signedOutAt = connection?.revokedReason === 'user' ? null : connection?.revokedAt

  let state: State = { status: "Druks's own account" }
  if (key) state = keyState(hasToken, own, isAdmin)
  else if (!serviceLogin) state = signInState(server, own, Boolean(signedOutAt), isAdmin)

  let usage = `Everyone uses this ${key ? 'key' : 'account'}`
  if (own) usage = 'Each person uses their own'
  if (serviceLogin) usage = 'Workflows that no person starts use it'

  let group = state.impact ? 'Needs attention' : 'On'
  if (!isEnabled) group = 'Off'

  let whose = ''
  if (own) whose = 'Your account. '
  else if (signedOutAt) whose = 'Everyone uses this account. '

  const canChange = own || isAdmin
  return {
    ...state,
    own, key, serviceLogin, canChange, usage, group, signedOutAt,
    action: canChange ? state.action : undefined,
    warning: state.impact && whose + state.impact,
    accountName: connection && connectionIdentity(connection),
    connectedAt: hasToken ? connection?.connectedAt : undefined,
    asksWhoseAccount: isOauth && !identityMode && (!usesServiceSignIn || !isEnabled),
    managesOauth: isOauth && !usesServiceSignIn,
  }
}

export function productFor(server: McpServer, directory: McpServerDirectoryEntry[]) {
  const product = directory.find((entry) => entry.name === server.name && entry.url === server.url)
  return {
    title: product?.title ?? server.name,
    description: product?.description,
    address: server.url.split('://').at(-1),
  }
}

export type ListedServer = McpServer & ReturnType<typeof productFor> & ReturnType<typeof serverState> & {
  /** Null when Druks could not read them. */
  agents: Agent[] | null
}

export type Product = ListedServer | McpServerDirectoryEntry

export function accountUse(server: ListedServer, isAdmin: boolean, defaultUsername?: string) {
  const { usage, own, key, serviceLogin } = server
  if (serviceLogin) return `${usage}.${own ? ' Each other person uses their own.' : ''}`
  if (server.asksWhoseAccount && !own) {
    return isAdmin
      ? 'You choose whose account agents use when you connect it.'
      : 'An admin chooses whose account agents use.'
  }
  if (!own) return `${usage}, and so do workflows that no person starts.`
  if (!isAdmin) return `${usage}. Your agents use yours.`
  if (!defaultUsername) return `${usage}.`
  return `${usage}. A workflow that no person starts uses the ${key ? 'key' : 'account'} of ${defaultUsername}.`
}

export function signInDay(iso: string, timeZone: string) {
  const date = new Date(iso)
  const days = calendarDaysSince(date, timeZone)
  if (days === 0) return 'today'
  if (days === 1) return 'yesterday'
  if (days < 7) return `on ${date.toLocaleDateString('en-GB', { weekday: 'long', timeZone })}`
  return `on ${absDay(iso, timeZone).replace(` ${zonedParts(new Date(), timeZone).year}`, '')}`
}

export function disconnectEffect(server: ListedServer, people: number) {
  const { title, accountName, own, key } = server
  if (key && own) return `Your agents work without ${title} until you set your key again.`
  if (key) return `Workflows fail while ${title} is on without a key.`
  if (!own) return `${accountName ?? 'The account'} signs out for everyone. ${title} turns off until an admin connects it again.`
  if (people > 1) return `Only you sign out. Your agents work without ${title}.`
  return `You are the last person with a sign-in. ${title} turns off for everyone.`
}

export function removalSummary({ title, key, own, usesServiceSignIn }: ListedServer) {
  if (usesServiceSignIn) return `Takes ${title} from every agent. The sign-ins stay in Connections.`
  if (key) return `Takes ${title} from every agent and deletes its ${own ? 'keys' : 'key'}.`
  return `Takes ${title} from every agent and ends its sign-ins.`
}

export function removalEffects(server: ListedServer, people: number) {
  const { title, agents, key, own } = server
  let loss = 'No agent that you can see uses it.'
  if (!agents) loss = `Agents that use ${title} lose its tools.`
  else if (agents.length) {
    const names = new Intl.ListFormat('en-GB').format(agents.map((agent) => agent.name))
    loss = `${names} ${agents.length > 1 ? 'lose' : 'loses'} its tools.`
  }
  if (server.usesServiceSignIn) return [loss, `The ${title} sign-ins stay in Connections.`, 'You can add it again at any time.']
  if (key) return [loss, own ? 'Druks deletes the key of each person.' : 'Druks deletes the key.', 'If you add it again, set the key again.']
  if (!people) return [loss, 'If you add it again, sign in again.']
  let signOut = `${server.accountName ?? 'The account'} signs out for everyone.`
  if (own) signOut = people === 1 ? 'One person signs out.' : `${people} people sign out.`
  return [loss, signOut, 'If you add it again, sign in again.']
}
