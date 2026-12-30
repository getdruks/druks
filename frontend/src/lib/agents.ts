import type { Account, Agent, AgentInput, AgentService } from '../api/types'

export const agentExamples = [
  { label: 'Review pull requests for security', description: 'Review our pull requests and new dependencies for security problems. Post what you find in #security, with the file, the line and a fix.' },
  { label: 'Weekly release notes', description: 'Write weekly release notes from our merged pull requests. Group the changes by feature, fix and security update. Link to each pull request.' },
  { label: 'Research a company', description: 'Research a company before a sales call. Summarize its product, customers and recent news. Link to your sources and say what you could not verify.' },
]

export function agentDraftKey(accountId: string, agentId?: string, sourceId?: string) {
  return `druks:agent-draft:${accountId}:${agentId ?? (sourceId ? `copy:${sourceId}` : 'new')}`
}

export function canEditAgent(account: Account, agent: Pick<Agent, 'ownerId'>): boolean {
  return account.role === 'admin' || agent.ownerId === account.id
}

export function canTalkToAgent(account: Account, agent: Pick<Agent, 'isPrivate' | 'ownerId'>): boolean {
  return !agent.isPrivate || agent.ownerId === account.id
}

export function copyAgent(agent: Agent): Omit<AgentInput, 'ownerId'> {
  return {
    name: `Copy of ${agent.name}`, description: agent.description, instructions: agent.instructions,
    skills: agent.skills, services: agent.services, harness: agent.harness, model: agent.model,
    effort: agent.effort, isPrivate: true, picture: null, channels: [], parentId: null,
  }
}

// What the reader's own sign-in at a listed service is. An agent can list a service that
// the installation no longer has.
export function serviceSignIn(service: AgentService | undefined): string {
  if (!service) return 'Not available now'
  if (service.credential === 'service_login') return "Druks's own account"
  if (!service.connected) return `Connect yours in ${service.credential === 'service_connection' ? 'Settings → Connections' : 'Settings → MCP'}`
  const name = [service.profile.login, service.profile.email, service.profile.name].find((value) => typeof value === 'string')
  return name ? `Your sign-in: ${name}` : 'Your sign-in'
}
