import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import type { Account, Agent } from '../api/types'
import { AgentDeleteDialog } from './AgentDeleteDialog'

const owner: Account = { id: 'owner', username: 'Sam Lee', role: 'member', isDefault: false }
const coworker: Account = { ...owner, id: 'other', username: 'Ana Ruiz' }
const agent: Agent = { id: 'review', name: 'Security engineer', description: '', instructions: '', skills: [], harness: 'claude', model: 'anthropic/opus', isPrivate: false, ownerId: owner.id, picture: null, channelId: 'C1' }
const usage = {
  runs: { running: 1, waiting: 1, waitingForYou: 0 },
  conversations: Array.from({ length: 18 }, () => ({ account: coworker })),
  schedules: [owner, coworker].map((account) => ({ id: account.id, account, tool: 'chat_run_instruction', cron: '0 9 * * *' })),
  channelId: 'C1', channelName: 'security',
}
function mount() {
  const onClose = vi.fn()
  const onDeleted = vi.fn()
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <AgentDeleteDialog agent={agent} account={owner} onClose={onClose} onDeleted={onDeleted} />
  </QueryClientProvider>)
  return { onClose, onDeleted }
}
afterEach(() => { cleanup(); vi.restoreAllMocks() })

it('shows all consequences, offers a copy first, and waits for confirmation', async () => {
  vi.spyOn(api, 'agentUsage').mockResolvedValue({ ...usage, runs: { ...usage.runs, waitingForYou: 1 } })
  const remove = vi.spyOn(api, 'deleteAgent').mockResolvedValue()
  const { onDeleted } = mount()
  expect(await screen.findByText('1 running run and 1 run that waits for your answer stop now.')).toBeTruthy()
  expect(screen.getByText("2 schedules stop: yours and Ana Ruiz's.")).toBeTruthy()
  expect(screen.getByText('In #security, @Druks answers as plain Druks again.')).toBeTruthy()
  expect(screen.getByText('Its 18 conversations are deleted, for everyone who had one.')).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Duplicate first' })).toBeTruthy()
  expect(remove).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Delete agent' }))
  await waitFor(() => expect(onDeleted).toHaveBeenCalledOnce())
  expect(remove).toHaveBeenCalledExactlyOnceWith(agent.id)
})

it('blocks deletion on a failed usage read and keeps the dialog after a failed delete', async () => {
  vi.spyOn(api, 'agentUsage').mockRejectedValueOnce(new Error('Read failed')).mockResolvedValue(usage)
  vi.spyOn(api, 'deleteAgent').mockRejectedValue(new Error('Delete failed'))
  const { onDeleted } = mount()
  expect(await screen.findByRole('alert')).toHaveProperty('textContent', 'Could not load what this delete affects. Try again')
  expect(screen.getByRole('button', { name: 'Delete agent' })).toHaveProperty('disabled', true)
  fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
  await screen.findByText('Its 18 conversations are deleted, for everyone who had one.')
  expect(screen.getByText('1 running run and 1 run that waits for an answer stop now.')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Delete agent' }))
  expect(await screen.findByText('Delete failed')).toBeTruthy()
  expect(onDeleted).not.toHaveBeenCalled()
})

it('creates a private copy before deleting the original and keeps a copy after a failed delete', async () => {
  vi.spyOn(api, 'agentUsage').mockResolvedValue(usage)
  const create = vi.spyOn(api, 'createAgent').mockResolvedValue({ ...agent, id: 'copy', name: 'Copy of Security engineer' })
  const remove = vi.spyOn(api, 'deleteAgent').mockRejectedValueOnce(new Error('Delete failed')).mockResolvedValue()
  mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Duplicate first' }))
  expect(await screen.findByText('Copy of Security engineer was created for Only you.')).toBeTruthy()
  expect(create).toHaveBeenCalledExactlyOnceWith({
    name: 'Copy of Security engineer', description: '', instructions: '', skills: [],
    harness: 'claude', model: 'anthropic/opus', isPrivate: true, picture: null, channelId: null,
  })
  expect(remove).not.toHaveBeenCalled()
  expect(screen.getByRole('button', { name: 'Duplicate first' })).toHaveProperty('disabled', true)
  fireEvent.click(screen.getByRole('button', { name: 'Delete agent' }))
  expect(await screen.findByText('Delete failed')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Delete agent' }))
  await waitFor(() => expect(remove).toHaveBeenCalledTimes(2))
  expect(create).toHaveBeenCalledOnce()
})

it('keeps the original when the copy cannot use its model', async () => {
  vi.spyOn(api, 'agentUsage').mockResolvedValue(usage)
  vi.spyOn(api, 'createAgent').mockRejectedValue(new Error('Pick another harness for Only you.'))
  const remove = vi.spyOn(api, 'deleteAgent').mockResolvedValue()
  mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Duplicate first' }))
  expect(await screen.findByText('Pick another harness for Only you.')).toBeTruthy()
  expect(remove).not.toHaveBeenCalled()
})
