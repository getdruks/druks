import { useState } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import type { Account, Agent, AgentBilling } from '../api/types'
import { chatApi } from '../chat/api'
import type { Conversation, ConversationAction, Message } from '../chat/state'
import { AgentPreview } from './AgentPreview'

class Socket {
  static instances: Socket[] = []
  onopen: (() => void) | null = null
  onclose: ((event: { code: number }) => void) | null = null
  onmessage: ((event: { data: string }) => void) | null = null
  close = vi.fn()
  constructor() { Socket.instances.push(this) }
  receive(action: ConversationAction) { act(() => this.onmessage?.({ data: JSON.stringify(action) })) }
}

const account: Account = { id: 'owner', username: 'owner@example.com', role: 'member', isDefault: false }
const agent: Agent = { id: 'saved-agent', version: 1, name: 'Reviewer', slug: 'reviewer', description: 'Reviews code', instructions: 'Draft instructions', skills: ['review'], services: ['github'], harness: 'claude', model: 'anthropic/sonnet', ownerId: account.id, isPrivate: false, picture: null, channelId: null, numberId: null }
const message: Message = { id: 'ask', role: 'user', body: 'Hello', blocks: [], shownPage: null, state: 'delivered', replyTo: null, toolCalls: [], question: null, isInternal: false, file: null, transcript: '', createdAt: '2026-12-01T10:00:00Z', deliveredAt: '2026-12-01T10:00:01Z' }
const conversation: Conversation = { id: 'preview-1', title: null, isPinned: false, kind: 'preview', source: 'web', userId: null, userName: '', createdAt: message.createdAt, lastMessageAt: message.createdAt, messageCount: 1, activeMessageId: message.id, agentId: 'draft-1', agentName: agent.name, deletedAt: null, costUsd: 0, messages: [message] }
const billing: AgentBilling = { method: 'api_key', providerLabel: 'Anthropic', account: null }

function mount(savedAgent?: Agent, editor = account, storedAgentId: string | null = savedAgent?.id ?? null, billingError = '') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  function Panel({ draft }: { draft: Agent }) {
    const [previewAgentId, setPreviewAgentId] = useState(storedAgentId)
    return <AgentPreview agent={savedAgent} draft={draft} account={editor} previewAgentId={previewAgentId} previewStored disabled={false} onPendingChange={() => {}} onPreviewAgentId={setPreviewAgentId} billing={billing} billingError={billingError} />
  }
  const view = (draft: Agent) => <QueryClientProvider client={client}><Panel draft={draft} /></QueryClientProvider>
  const rendered = render(view(savedAgent ?? agent))
  return { ...rendered, client, change: (draft: Agent) => rendered.rerender(view(draft)) }
}

beforeEach(() => {
  localStorage.clear()
  Socket.instances = []
  vi.stubGlobal('WebSocket', Socket)
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.spyOn(chatApi, 'getPreview').mockResolvedValue(null)
  vi.spyOn(chatApi, 'preview').mockResolvedValue(conversation)
  vi.spyOn(chatApi, 'get').mockResolvedValue(conversation)
  vi.spyOn(chatApi, 'listActiveRuns').mockResolvedValue([])
  vi.spyOn(chatApi, 'listStatuses').mockResolvedValue([])
})
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

it('sends the unsaved form, draws Chat replies and live cost, and keeps previews out of the Chat cache', async () => {
  const rendered = mount()
  expect(screen.getByLabelText('Message')).toHaveProperty('disabled', false)
  expect(chatApi.getPreview).not.toHaveBeenCalled()
  vi.mocked(chatApi.getPreview).mockResolvedValue(conversation)
  fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'Hello' } })
  fireEvent.click(screen.getByRole('button', { name: 'Send' }))
  await waitFor(() => expect(Socket.instances.length).toBe(1))
  expect(chatApi.preview).toHaveBeenCalledWith(null, {
    name: agent.name, description: agent.description, instructions: agent.instructions,
    skills: agent.skills, services: agent.services, harness: agent.harness, model: agent.model, ownerId: account.id, isPrivate: false,
  }, 'Hello')
  const socket = Socket.instances[0]!
  socket.receive({ type: 'cost', messageId: message.id, costUsd: 0.13 })
  expect(screen.getByLabelText('Preview cost').textContent).toBe('$0.13')
  expect(screen.getByRole('button', { name: 'Send' })).toHaveProperty('disabled', true)
  const replied: Conversation = { ...conversation, costUsd: 0.13, messages: [
    { ...message, state: 'replied' },
    { ...message, id: 'answer', role: 'assistant', replyTo: message.id, body: 'The draft answers.', state: null },
  ] }
  socket.receive({ type: 'snapshot', ...replied })
  expect(await screen.findByText('The draft answers.')).toBeTruthy()
  expect(screen.getByLabelText('Preview cost').textContent).toBe('$0.13')
  expect(rendered.client.getQueryData(['chat', 'conversations'])).toBeUndefined()
  rendered.change({ ...agent, instructions: 'Edited again', skills: [], isPrivate: true })
  await waitFor(() => expect(screen.getByLabelText('Message')).toHaveProperty('disabled', false))
  fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'Again' } })
  fireEvent.click(screen.getByRole('button', { name: 'Send' }))
  await waitFor(() => expect(chatApi.preview).toHaveBeenLastCalledWith('draft-1', expect.objectContaining({ instructions: 'Edited again', skills: [], isPrivate: true }), 'Again'))
})

it('restores a preview and Start over replaces it with an empty chat', async () => {
  vi.mocked(chatApi.getPreview).mockResolvedValue(conversation)
  mount(undefined, account, 'draft-1', 'Connect your Claude subscription.')
  await waitFor(() => expect(chatApi.getPreview).toHaveBeenLastCalledWith('draft-1'))
  await screen.findByText('Hello')
  expect(screen.getByLabelText('Message')).toHaveProperty('disabled', true)
  expect(screen.getByRole('button', { name: 'Start over' })).toHaveProperty('disabled', false)
  const empty = { ...conversation, id: 'preview-2', messages: [], costUsd: 0, messageCount: 0, activeMessageId: null }
  vi.mocked(chatApi.preview).mockResolvedValue(empty)
  vi.mocked(chatApi.get).mockResolvedValue(empty)
  fireEvent.click(screen.getByRole('button', { name: 'Start over' }))
  await waitFor(() => expect(chatApi.preview).toHaveBeenCalledWith('draft-1', expect.any(Object), '', true))
  await waitFor(() => expect(screen.queryByText('Hello')).toBeNull())
  expect(screen.getByLabelText('Preview cost').textContent).toBe('$0.00')
  expect(screen.getByText('This preview stays out of Chat.')).toBeTruthy()
})

it('turns Try it off for an admin editing another person’s private agent', async () => {
  mount({ ...agent, isPrivate: true }, { ...account, id: 'admin', role: 'admin' })
  await waitFor(() => expect(chatApi.getPreview).toHaveBeenCalled())
  expect(screen.getByText('Only the owner can talk to this private agent.')).toBeTruthy()
  expect(screen.queryByText(/Runs for real/)).toBeNull()
  expect(screen.getByLabelText('Message')).toHaveProperty('disabled', true)
  expect(screen.getByRole('button', { name: 'Start over' })).toHaveProperty('disabled', true)
  expect(chatApi.preview).not.toHaveBeenCalled()
})

it('gives the reason for a private draft of another owner before the preview read answers', async () => {
  vi.mocked(chatApi.getPreview).mockReturnValue(new Promise(() => {}))
  const rendered = mount(undefined, account, 'draft-1')
  rendered.change({ ...agent, isPrivate: true, ownerId: 'other' })
  expect(screen.getByText('Only the owner can talk to this private agent.')).toBeTruthy()
  expect(screen.getByLabelText('Message')).toHaveProperty('disabled', true)
})

it('shows why the preview read failed', async () => {
  vi.mocked(chatApi.getPreview).mockRejectedValue(new Error('You can no longer use this preview.'))
  mount(undefined, account, 'draft-1')
  expect(await screen.findByText('You can no longer use this preview.')).toBeTruthy()
  expect(screen.getByLabelText('Message')).toHaveProperty('disabled', true)
})

it('asks for a model before the draft can be tried', async () => {
  const rendered = mount()
  rendered.change({ ...agent, model: '' })
  expect(await screen.findByText('Choose a model to try it.')).toBeTruthy()
  expect(screen.getByLabelText('Message')).toHaveProperty('disabled', true)
})

it('starts an empty preview when another tab deleted its conversation', async () => {
  vi.mocked(chatApi.getPreview).mockResolvedValue(conversation)
  mount(undefined, account, 'draft-1')
  await screen.findByText('Hello')
  const empty = { ...conversation, id: 'preview-2', messages: [], costUsd: 0, messageCount: 0, activeMessageId: null }
  vi.mocked(chatApi.getPreview).mockResolvedValue(empty)
  vi.mocked(chatApi.get).mockResolvedValue(empty)
  Socket.instances[0]!.receive({ type: 'snapshot', ...conversation, deletedAt: '2026-12-02T10:00:00Z', messages: [] })
  await waitFor(() => expect(chatApi.get).toHaveBeenLastCalledWith('preview-2'))
  expect(screen.queryByText('Hello')).toBeNull()
  expect(screen.queryByText(/This agent was deleted/)).toBeNull()
  expect(screen.queryByText('Back to conversations')).toBeNull()
  expect(screen.getByLabelText('Message')).toHaveProperty('disabled', false)
  fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'Fresh' } })
  fireEvent.click(screen.getByRole('button', { name: 'Send' }))
  await waitFor(() => expect(chatApi.preview).toHaveBeenCalledWith('draft-1', expect.any(Object), 'Fresh'))
})
