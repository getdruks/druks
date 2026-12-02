import type { Agent, AgentInput } from '../api/types'

export function agentDraftKey(accountId: string, agentId?: string, sourceId?: string) {
  return `druks:agent-draft:${accountId}:${agentId ?? (sourceId ? `copy:${sourceId}` : 'new')}`
}

export function copyAgent(agent: Agent): Omit<AgentInput, 'ownerId'> {
  return {
    name: `Copy of ${agent.name}`, description: agent.description, instructions: agent.instructions,
    skills: agent.skills, harness: agent.harness, model: agent.model,
    isPrivate: true, picture: null, channelId: null,
  }
}
