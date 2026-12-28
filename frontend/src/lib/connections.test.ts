import { expect, it } from 'vitest'

import type { Service } from '../api/types'
import { acme, personal, sam } from '../test/connections'
import { serviceState, serviceSteps } from './connections'

const key = { ...acme, connected: true, isSetUp: true, connectedMethod: 'api_key' }
const account = { ...personal, connections: [sam] }
const ended = { ...sam, revokedAt: sam.connectedAt, revokedReason: 'invalid_grant' }
const both = { ...personal, hasInstall: true, sharedMethods: ['oauth'], installUrl: '/approve', connected: false }
const company = { ...both, isOauth: false }
const app = { ...both, sharedMethods: ['jwt'], returnsCredentials: true }
const installed = { ...app, connected: true, connectedMethod: 'jwt' }
const nowhere = { ...installed, facts: { client_id: 'old', installations: [] } }
const stop = { stoppedAt: sam.connectedAt, stoppedReason: 'Refused.' }

it.each<[Service, boolean, string, string | null, (string | undefined)[]]>([
  [acme, true, 'Not connected', 'Paste a key', []],
  [acme, false, 'Not connected', 'Ask an admin to connect it', []],
  [personal, false, 'Not connected', 'Sign in to your account', []],
  [{ ...personal, facts: {}, isSetUp: false }, true, 'Not connected', '3 steps, once for everyone', []],
  [both, true, 'Not connected', 'Approve it at Acme', []],
  [both, false, 'Not connected', 'Ask an admin to connect it', []],
  [key, false, 'Connected', 'Shared with everyone', []],
  [{ ...personal, usesCompanyLogin: true }, false, 'Connected', "The company's account", []],
  [account, true, 'Connected', 'sam@acme.dev', []],
  [{ ...account, connections: [ended, sam] }, false, 'Connected', 'sam@acme.dev', []],
  [{ ...personal, connections: [{ ...ended, revokedReason: 'user' }] }, false, 'Not connected', 'Sign in to your account', []],
  [{ ...personal, connections: [ended] }, false, 'Needs attention', null, ['personal']],
  [{ ...company, grant: ended }, true, 'Needs attention', null, ['approve']],
  [{ ...company, grant: ended }, false, 'Needs attention', null, [undefined]],
  [{ ...key, webhookRefusedAt: sam.connectedAt }, false, 'Connected', 'Shared with everyone', []],
  [{ ...key, stoppedAt: sam.connectedAt, stoppedReason: 'Refused.', webhookRefusedAt: sam.connectedAt }, true, 'Needs attention', null, ['key', 'change']],
  [{ ...key, webhookSecretStoredIn: 'api_key', webhookRefusedAt: sam.connectedAt }, true, 'Needs attention', null, ['webhook']],
  [{ ...account, scopes: ['write'] }, false, 'Needs attention', null, ['personal']],
  [installed, false, 'Not connected', 'Sign in to your account', []],
  [nowhere, true, 'Not connected', 'Approve it at Acme', []],
  [{ ...installed, ...stop }, true, 'Needs attention', null, ['key']],
  [{ ...nowhere, ...stop }, true, 'Needs attention', null, ['key', 'approve']],
  [{ ...both, connections: [ended] }, true, 'Needs attention', null, [undefined, 'approve']],
  [{ ...nowhere, peopleCount: 2 }, true, 'Needs attention', null, ['approve']],
  [{ ...nowhere, peopleCount: 2, connections: [sam] }, false, 'Needs attention', null, [undefined]],
  [{ ...company, grant: ended, connected: true, connectedMethod: 'api_key' }, true, 'Connected', 'Shared with everyone', []],
  [{ ...key, isOauth: true }, true, 'Connected', 'Shared with everyone', []],
])('groups service %# for the caller', (service, admin, group, cell, actions) => {
  const state = serviceState(service, admin, 'UTC')
  expect(state.group).toBe(group)
  if (cell) expect(group === 'Connected' ? state.account : state.left).toBe(cell)
  expect(state.problems.map(problem => problem.action)).toEqual(actions)
})

it.each<[Service, string[]]>([
  [acme, ['paste']],
  [personal, ['create', 'paste', 'personal']],
  [company, ['create', 'paste', 'approve']],
  [both, ['create', 'paste', 'approve']],
  [app, ['create', 'approve']],
  [{ ...app, managed: true }, ['approve']],
  [{ ...both, sharedMethods: ['api_key', 'oauth'], connectedMethod: 'api_key' }, ['paste']],
])('selects only the steps for service %#', (service, steps) => {
  expect(serviceSteps(service)).toEqual(steps)
})
