import { appLabel } from '../apps/registry'
import { absDay, calendarDaysSince, clockTime, zonedParts } from './format'
import { workflowLabel } from './workflows'
import { api } from '../api/client'
import type { Connection, Service } from '../api/types'

export function connectionIdentity(connection: Connection): string | null {
  const identity = connection.identity
  return (
    identity.email ??
    identity.username ??
    identity.login ??
    identity.subscription ??
    identity.name ??
    identity.subject ??
    null
  )
}

/** Turns an app or a Workflow file on for a sign-in, or off when it is on. */
export function toggleApp(service: Service, connection: Connection, app: string) {
  const isOn = connection.apps.includes(app)
  // A sign-in keeps the name of a removed app, which the server refuses.
  const apps = service.signInApps.filter((each) => (each === app ? !isOn : connection.apps.includes(each)))
  return api.setConnectionApps(connection.id, apps)
}

export function connectionDate(iso: string, timeZone: string) {
  const year = zonedParts(new Date(), timeZone).year
  return absDay(iso, timeZone).replace(` ${year}`, '')
}

export function signInDay(iso: string, timeZone: string) {
  const date = new Date(iso)
  const days = calendarDaysSince(date, timeZone)
  if (days === 0) return 'today'
  if (days === 1) return 'yesterday'
  if (days < 7) return `on ${date.toLocaleDateString('en-GB', { weekday: 'long', timeZone })}`
  return `on ${connectionDate(iso, timeZone)}`
}

export const connectionsPath = '/settings/connections'
export const servicePath = (slug: string) => `${connectionsPath}?service=${encodeURIComponent(slug)}`

export function signedOutOn(connection: Connection | null) {
  return connection?.revokedReason === 'user' ? null : connection?.revokedAt
}

export function declarerLabel(name: string) {
  return name.includes('-') ? workflowLabel(name) : appLabel(name)
}

export function accountName(connection: Connection) {
  const name = connectionIdentity(connection)
  if (name) return name
  if (connection.identityStatus === 'failed') return 'Could not read the account name'
  return 'Account name unavailable'
}

/** What a person's sign-in runs: Chat and the person's agents on the first one that is
 * signed in, and the apps that the person let use it. */
export function accountUsers(one: Connection, live: Connection[]) {
  const users = (live[0] ?? one) === one ? ['Chat', 'your agents'] : []
  return [...users, ...one.apps.map(declarerLabel)]
}

/** The secrets that a provider signs its events with: one that no method owns, or one that the service names. */
export function webhookFields(service: Service) {
  const owned = Object.values(service.methods).flat()
  return service.fields.filter(field => field.type === 'secret' && (!owned.includes(field.name) || field.name === service.webhookSecretStoredIn))
}

export function stops(users: string[]) {
  if (!users.length) return 'Workflows that use it stop'
  return `${names.format(users)} ${users.length === 1 ? 'stops' : 'stop'}`
}

const names = new Intl.ListFormat('en-GB')
type Step = 'create' | 'paste' | 'approve' | 'personal'

export function serviceMethod(service: Service) {
  return service.connectedMethod ?? service.sharedMethods.at(-1) ?? 'sign_in'
}

export function serviceSteps(service: Service, method = serviceMethod(service), manual = false) {
  const steps: Step[] = []
  const personal = method === 'sign_in' && Boolean(service.methods.sign_in)
  if (method === 'api_key' || (!service.hasInstall && !personal && method !== 'jwt')) return ['paste'] as Step[]
  if (!service.managed) {
    steps.push('create')
    if (!service.returnsCredentials || manual) steps.push('paste')
  }
  if (service.hasInstall) steps.push('approve')
  if (personal) steps.push('personal')
  return steps
}

export interface Problem {
  status: string
  text: string
  warning?: boolean
  action?: 'personal' | 'approve' | 'key' | 'webhook' | 'change'
  connection?: string
}

export function serviceState(service: Service, isAdmin: boolean, timezone: string, agents: string[] = []) {
  const { title, isOauth, grant, sharedMethods, installUrl, managed, facts, isSetUp } = service
  const hasKeyOrSignIn = Boolean(service.methods.api_key && service.methods.sign_in)
  const peopleOnly = isOauth && !sharedMethods.length
  const connections = isOauth ? service.connections : []
  const live = connections.filter(one => !one.revokedAt)
  const accounts = connections.filter(one => {
    if (!one.revokedAt) return true
    if (!['invalid_grant', 'card_changed', 'client_replaced'].includes(one.revokedReason)) return false
    const identity = one.identity.subject ?? connectionIdentity(one)
    return !identity || !live.some(other => (other.identity.subject ?? connectionIdentity(other)) === identity)
  })
  const users = [...new Set([...service.usedBy.map(declarerLabel), ...agents])]
  const impact = stops(users)
  const hasSignInApp = isOauth && Boolean(facts.client_id)
  // A card with no list of installations does not say whether the app is installed.
  const isOnNoAccount = service.connectedMethod === 'jwt' && facts.installations?.length === 0
  const needsApproval = Boolean(installUrl) && (!service.connected || isOnNoAccount)
  const canSignIn = hasSignInApp && !needsApproval && (service.connected || peopleOnly)
  const isIncomplete = !isSetUp || !service.connected || (peopleOnly && !hasSignInApp)
  const canSetup = isAdmin && (needsApproval || (!managed && isIncomplete))
  // With no app that a person signs in through, the key is all that the service has.
  const hasKeyOnly = !isOauth || (sharedMethods.length > 0 && !hasSignInApp)
  const shared = (service.connected && !needsApproval && hasKeyOnly) || service.usesCompanyLogin
  const problems: Problem[] = []
  for (const one of accounts) {
    if (one.revokedAt) {
      let reason = `${title} ended the sign-in.`
      if (one.revokedReason === 'client_replaced') reason = 'An admin changed the app.'
      if (one.revokedReason === 'card_changed') reason = 'An admin changed the connection.'
      const mine = accountUsers(one, live)
      let wait = `you connect ${accountName(one)} again`
      if (!canSignIn) wait = `${isAdmin ? 'you connect' : 'an admin connects'} ${title} first`
      problems.push({
        status: `Signed out ${signInDay(one.revokedAt, timezone)}`,
        text: mine.length ? `${reason} ${stops(mine)} for you until ${wait}.` : `${reason} Nothing uses it now.`,
        action: canSignIn ? 'personal' : undefined, connection: one.id,
      })
    } else {
      const missing = service.scopes.find(scope => !service.identityScopes.includes(scope) && !one.scopes?.includes(scope))
      if (missing) {
        const owner = service.scopeApps[missing]?.[0]
        const app = owner ? declarerLabel(owner) : users[0] ?? title
        problems.push({
          status: 'Needs one more permission', warning: true,
          text: `${app} also asks for ${missing}. The rest still works.`,
          action: canSignIn ? 'personal' : undefined, connection: one.id,
        })
      }
    }
  }
  const ended = signedOutOn(grant)
  // A pasted key or a disconnect replaces the approval that the provider ended.
  const lost = grant?.revokedReason === 'invalid_grant' && isSetUp && !service.connected ? ended : null
  if (lost) {
    problems.push({
      status: `Signed out ${signInDay(lost, timezone)}`,
      text: `${title} ended the approval. ${impact} for everyone until ${isAdmin ? 'you connect' : 'an admin connects'} it again.`,
      action: isAdmin && installUrl ? 'approve' : undefined,
    })
  }
  if (service.stoppedAt) {
    problems.push({
      status: `Stopped ${signInDay(service.stoppedAt, timezone)}`,
      text: `${service.stoppedReason} ${impact} for everyone until ${isAdmin ? 'you change' : 'an admin changes'} it.`,
      action: isAdmin && !managed ? 'key' : undefined,
    })
  }
  if (service.webhookRefusedAt && isAdmin) {
    const at = service.webhookRefusedAt
    // A service with no webhook secret checks an event against the app itself.
    const secret = webhookFields(service).length > 0
    const repair = secret ? 'webhook' : 'change'
    problems.push({
      status: `Druks refused an event ${signInDay(at, timezone)} at ${clockTime(at, timezone)}`, warning: true,
      text: `${names.format(users) || 'Workflows that use it'} missed it. Check that the ${secret ? 'webhook secret is' : 'details are'} the same at ${title}.`,
      action: managed ? undefined : repair,
    })
  }
  // People are signed in, so their work stops until the app has an account again. Beside
  // another problem, the approval is the step that the other one waits for.
  if (needsApproval && !lost && (problems.length || (service.connected && service.peopleCount))) {
    problems.push({
      status: 'Needs approval',
      text: `No account at ${title} has the app. ${impact} for everyone until ${isAdmin ? 'you approve' : 'an admin approves'} it.`,
      action: isAdmin ? 'approve' : undefined,
    })
  }
  let group = 'Not connected'
  if (problems.length) group = 'Needs attention'
  else if (live.length || shared) group = 'Connected'
  const steps = serviceSteps(service)
  let left = 'Ask an admin to connect it'
  let note: string | null = null
  if (canSignIn) {
    left = 'Sign in to your account'
    if (!peopleOnly) {
      const apps = service.usedBy.filter(name => !service.signInApps.includes(name)).map(declarerLabel)
      note = 'Chat needs it.'
      if (apps.length > 1) note += ' The apps do not.'
      else if (apps.length) note += ` ${apps[0]} does not.`
    }
  } else if (isAdmin) {
    if (needsApproval) left = `Approve it at ${title}`
    else if (steps.length === 1 && steps[0] === 'paste') left = 'Paste a key'
    else if (managed) left = 'Ask an admin to connect it'
    else left = `${steps.length} steps, once for everyone`
  }
  let account = service.usesCompanyLogin ? "The company's account" : 'Shared with everyone'
  if (live.length) {
    account = live.slice(0, 2).map(accountName).join(', ')
    if (live.length > 2) account += ` and ${live.length - 2} more`
  }
  let company = 'Key'
  if (peopleOnly) company = 'Sign-in app'
  else if (serviceMethod(service) === 'jwt') company = 'App'
  else if (serviceMethod(service) === 'oauth') company = 'Company account'
  const canChange = isAdmin && !managed && isSetUp
  const canContinue = canChange && ((peopleOnly && canSignIn) || (Boolean(installUrl) && service.connectedMethod === 'api_key'))
  return {
    ...service, group, users, accounts, live, problems, account, left, note, company, peopleOnly, hasKeyOrSignIn,
    needsApproval, canSignIn, canSetup, canContinue, canChange, canDisconnect: canChange || accounts.length > 0,
    showCompany: isAdmin || !peopleOnly,
    // With a key that acts, the install replaces the key, and the setup says so.
    canAccess: isAdmin && Boolean(installUrl) && service.connectedMethod !== 'api_key' && !problems.some(problem => problem.action === 'approve'),
  }
}

export type ListedService = ReturnType<typeof serviceState>
