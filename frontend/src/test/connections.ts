import type { Connection, Service } from '../api/types'

export const sam: Connection = {
  id: '1', provider: 'acme', audience: 'service:acme', scopes: ['read'], apps: [], identity: { email: 'sam@acme.dev' },
  identityStatus: 'resolved', identityError: null, connectedAt: '2026-12-03T08:00:00Z', revokedAt: null, revokedReason: '',
}

export const acme: Service = {
  slug: 'acme', title: 'Acme', description: 'Reads documents.', docs: 'https://acme.test/guide', logo: null,
  connected: false, connectedAt: null, isSetUp: false, managed: false, managedBy: null, connectedMethod: null,
  sharedMethods: ['api_key'], methods: { api_key: ['api_key'] }, grant: null, peopleCount: 0,
  facts: {}, savedSecrets: [], webhookSecretStoredIn: null, hasInstall: false, createUrl: null, installUrl: null, callbackUrl: 'https://acme.test/api/oauth/callback',
  returnsCredentials: false, isOauth: false, usesCompanyLogin: false, identityScopes: [], scopeApps: {}, scopes: [],
  multipleAccounts: true, usedBy: [], signInApps: [], sharedApps: [], connections: [], webhookRefusedAt: null,
  stoppedAt: null, stoppedReason: null,
  fields: [{ name: 'api_key', label: 'API key', type: 'secret', isRequired: true, multiline: false, help: '' }],
}

export const personal: Service = {
  ...acme, connected: true, isSetUp: true, isOauth: true, sharedMethods: [], methods: { sign_in: ['client_id', 'client_secret'] },
  facts: { client_id: 'old' }, savedSecrets: ['client_secret'], scopes: ['read', 'identity'], identityScopes: ['identity'],
  fields: [
    { name: 'client_id', label: 'Client ID', type: 'str', isRequired: true, multiline: false, help: '' },
    { name: 'client_secret', label: 'Client secret', type: 'secret', isRequired: true, multiline: false, help: '' },
  ],
}
