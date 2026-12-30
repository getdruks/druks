import { expect, test } from 'vitest'

import type { Harness, Provider, ProviderCatalog, ProviderKey, ProviderSubscription } from '../api/types'
import { buildCatalog } from './settings'

const codex: Harness = { name: 'codex', provider: 'openai', billingOptions: ['api_key', 'subscription'], hasDirectoryProviders: false, hasChat: true }
const openai: Provider = { id: 'openai', label: 'OpenAI', billingOptions: ['api_key', 'subscription'], signIn: 'login' }
const keyList: ProviderCatalog = { provider: 'openai', label: 'OpenAI', billing: 'api_key', models: [{ id: 'openai/gpt-5.5', label: 'gpt-5.5' }, { id: 'openai/gpt-5.4', label: 'gpt-5.4' }], fetchedAt: '' }
const planList: ProviderCatalog = { provider: 'openai', label: 'OpenAI', billing: 'subscription', models: [{ id: 'openai/gpt-6', label: 'GPT-6' }], fetchedAt: '' }
const subscription: ProviderSubscription = { provider: 'openai', providerEmail: null, expiresAt: null, refreshTokenExpiresAt: null, updatedAt: '', lastRefreshedAt: null, revokedAt: null, revokedReason: '', connected: true }
const key: ProviderKey = { provider: 'openai', keyTail: '4f2a', updatedBy: { id: 'admin', username: 'admin@example.com', isDefault: true, role: 'admin' }, updatedAt: '', settings: {}, managed: false }

const choices = (catalogs: ProviderCatalog[], billing: 'api_key' | 'subscription', subscriptions = [subscription]) =>
  buildCatalog([codex], [openai], catalogs, subscriptions, [key])
    .modelsOf('codex', billing)
    .map(({ id, enabled, unavailableReason }) => ({ id, enabled, unavailableReason }))

test('the key offers the models of its own list and a plan the models of the plan', () => {
  expect(choices([keyList, planList], 'api_key')).toEqual([
    { id: 'openai/gpt-5.5', enabled: true, unavailableReason: undefined },
    { id: 'openai/gpt-5.4', enabled: true, unavailableReason: undefined },
  ])
  expect(choices([keyList, planList], 'subscription')).toEqual([
    { id: 'openai/gpt-6', enabled: true, unavailableReason: undefined },
  ])
})

test('a plan with no list of its own shows the shared models, disabled until the person connects it', () => {
  expect(choices([keyList], 'subscription', [])).toEqual([
    { id: 'openai/gpt-5.5', enabled: false, unavailableReason: 'Connect OpenAI subscription' },
    { id: 'openai/gpt-5.4', enabled: false, unavailableReason: 'Connect OpenAI subscription' },
  ])
  expect(choices([keyList], 'subscription')).toEqual([
    { id: 'openai/gpt-5.5', enabled: true, unavailableReason: undefined },
    { id: 'openai/gpt-5.4', enabled: true, unavailableReason: undefined },
  ])
})
