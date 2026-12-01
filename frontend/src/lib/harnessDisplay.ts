const HARNESS_LABELS: Record<string, string> = { claude: 'Claude Code', codex: 'Codex', opencode: 'OpenCode' }

export const harnessLabel = (name: string): string => HARNESS_LABELS[name] ?? name

export const subscriptionPlan = (providerLabel: string): string =>
  providerLabel === 'Anthropic' ? 'Claude' : providerLabel === 'OpenAI' ? 'ChatGPT' : providerLabel
