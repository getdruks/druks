import { deleteRequest, getJSON, patchJSON, postJSON, postNoContent } from '../api/client'
import type { Agent } from '../api/types'
import type { ActiveRun, Conversation, ConversationSummary, Message, RunStatus } from './state'

const conversations = '/api/chat/conversations'

export const chatApi = {
  getTest: (key: string, draft: Pick<Agent, 'ownerId' | 'isPrivate'>, agentId?: string) =>
    getJSON<Conversation | null>(`/api/agents/tests/${encodeURIComponent(key)}?${new URLSearchParams({ ownerId: draft.ownerId, isPrivate: String(draft.isPrivate), ...(agentId ? { agentId } : {}) })}`),
  deleteTest: (key: string) => deleteRequest(`/api/agents/tests/${encodeURIComponent(key)}`),
  test: (key: string, draft: Omit<Agent, 'id' | 'picture' | 'channelId'>, agentId?: string, body = '', startOver = false) =>
    postJSON<Conversation>(`/api/agents/tests/${encodeURIComponent(key)}`, { draft, agentId, body, startOver }, 'PUT'),
  list: () => getJSON<ConversationSummary[]>(conversations),
  get: (id: string) => getJSON<Conversation>(`${conversations}/${id}`),
  listActiveRuns: (id: string) => getJSON<ActiveRun[]>(`${conversations}/${id}/active-runs`),
  listStatuses: (id: string) => getJSON<RunStatus[]>(`${conversations}/${id}/statuses`),
  setPinned: (id: string, isPinned: boolean) => patchJSON<ConversationSummary>(`${conversations}/${id}`, { is_pinned: isPinned }),
  create: (body: string, agentId?: string) => postJSON<Conversation>(conversations, { body, agentId }),
  send: (id: string, body: string) => postJSON<Message>(`${conversations}/${id}/messages`, { body }),
  retry: (id: string, messageId: string) => postJSON<Message>(`${conversations}/${id}/messages/${messageId}/retry`, undefined),
  stop: (id: string, messageId: string) => postNoContent(`${conversations}/${id}/cancel`, { messageId }),
}
