import type { AgentBilling } from '../api/types'

const HARNESS_LABELS: Record<string, string> = { claude: 'Claude Code', codex: 'Codex', opencode: 'OpenCode' }

export const harnessLabel = (name: string): string => HARNESS_LABELS[name] ?? name

export const subscriptionPlan = (providerLabel: string): string =>
  providerLabel === 'Anthropic' ? 'Claude' : providerLabel === 'OpenAI' ? 'ChatGPT' : providerLabel

export const payerLabel = (billing: AgentBilling, viewerId: string): string =>
  billing.method === 'api_key'
    ? `the shared ${billing.providerLabel} API key`
    : `${billing.account!.id === viewerId ? 'your' : `${billing.account!.username}'s`} ${subscriptionPlan(billing.providerLabel)} plan`
