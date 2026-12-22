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
