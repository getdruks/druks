import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { Router } from 'wouter'
import { memoryLocation } from 'wouter/memory-location'

import { api } from '../api/client'
import type { Account, AgentListEntry } from '../api/types'
import { agentExamples } from '../lib/agents'
import { AgentsPage } from './AgentsPage'

const member: Account = { id: 'member', username: 'Sam', isDefault: false, role: 'member' }
const coworker: Account = { id: 'other', username: 'Ravi Patel', isDefault: false, role: 'member' }
const reviewer: AgentListEntry = {
  id: 'agent-1', name: 'Security engineer', slug: 'security-engineer', description: 'Reviews pull requests and dependencies for vulnerabilities',
  instructions: '', skills: [], services: [], harness: 'claude', model: 'anthropic/opus', effort: null, modelLabel: 'Claude Opus 4.5',
  ownerId: member.id, owner: member, channelName: 'security', channels: [{ id: 'room', source: 'slack', roomId: 'C1', connectionId: null, instructions: '', guestApps: [], name: '#security' }], parentId: null, fileName: null, picture: null, isPrivate: false,
  activity: { runs: 14, costUsd: 6.1, people: 2, lastAskAt: '2026-11-17T10:00:00Z' }, billing: null, workflows: [],
}
const inbox: AgentListEntry = {
  ...reviewer, id: 'agent-2', name: 'Inbox helper', description: 'Drafts replies to my mail in my own voice',
  isPrivate: true, channels: [], channelName: null, billing: { method: 'subscription', providerLabel: 'Anthropic', account: member },
  activity: { runs: 5, costUsd: 1.2, people: 1, lastAskAt: '2026-11-16T10:00:00Z' },
}
const writer: AgentListEntry = {
  ...reviewer, id: 'agent-3', name: 'Release notes', description: 'Writes security release notes', ownerId: coworker.id, owner: coworker,
  channels: [], channelName: null, picture: { id: 'picture', name: 'agent.png', size: 12, contentType: 'image/png', url: '/api/apps/core/files/picture' },
  activity: { runs: 1, costUsd: 0.4, people: 1, lastAskAt: '2026-11-17T11:00:00Z' },
}
const parent = { ...writer, id: 'parent', name: 'Review coordinator', description: 'Checks the report', activity: inbox.activity }
const listed = [
  parent, { ...reviewer, parentId: parent.id }, { ...inbox, parentId: parent.id },
  { ...writer, activity: { ...writer.activity, lastAskAt: '2026-11-17T09:00:00Z' } },
]

function mount(account = member) {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><AgentsPage account={account} /></QueryClientProvider>)
}

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers() })

it('shows owners and weekly activity in one table, newest use first', async () => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-11-17T12:00:00Z'))
  const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify([reviewer, inbox, writer])))
  vi.stubGlobal('fetch', fetch)
  mount()
  const table = within(await screen.findByRole('table', { name: 'Agents' }))
  expect(table.getAllByRole('columnheader').map((header) => header.textContent)).toEqual(['Agent', 'Runs on', 'Owner', 'Last 7 days', 'More'])
  expect(table.getAllByRole('link').map((link) => link.textContent)).toEqual([writer.name, reviewer.name, inbox.name])
  expect(table.getByRole('cell', { name: 'Ravi Patel' })).toBeTruthy()
  expect(table.getByRole('cell', { name: 'You Answers in #security' })).toBeTruthy()
  expect(table.getByRole('cell', { name: 'You Only you · your Claude plan' })).toBeTruthy()
  expect(table.queryByText('Everyone')).toBeNull()
  expect(screen.getByText('14 runs · $6.10')).toBeTruthy()
  expect(screen.getByText('Used 2h ago')).toBeTruthy()
  expect(screen.getByText('Used yesterday')).toBeTruthy()
  expect(screen.getByText('1 run · $0.40')).toBeTruthy()
  expect(table.getByRole('link', { name: reviewer.name }).getAttribute('href')).toBe('/agents/agent-1')
  expect(screen.getByRole('link', { name: 'New agent' }).getAttribute('href')).toBe('/agents/new')
  expect(screen.getByText('SE').classList.contains('druks-avatar')).toBe(true)
  expect(table.getByAltText('').getAttribute('src')).toBe(writer.picture!.url)
  expect(screen.queryByRole('link', { name: 'Edit' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'More for Security engineer' }))
  expect(screen.getByRole('link', { name: 'Edit' }).getAttribute('href')).toBe('/agents/agent-1/edit')
  expect(screen.getByRole('button', { name: 'Delete' })).toBeTruthy()
  fireEvent.keyDown(document, { key: 'Escape' })
  expect(screen.queryByRole('link', { name: 'Edit' })).toBeNull()
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(fetch.mock.calls[0]![0]).toBe('/api/agents')
})

it('opens a row in place with its own activity and the agents under it in name order', async () => {
  vi.spyOn(api, 'agents').mockResolvedValue(listed)
  mount()
  const table = within(await screen.findByRole('table', { name: 'Agents' }))
  const toggle = table.getByRole('button', { name: 'Show the 2 agents under Review coordinator', expanded: false })
  expect(table.getAllByRole('link').map((link) => link.textContent)).toEqual([writer.name, parent.name])
  expect(table.getByText('5 runs · $1.20')).toBeTruthy()
  fireEvent.click(toggle)
  expect(table.getAllByRole('link').map((link) => link.textContent)).toEqual([writer.name, parent.name, inbox.name, reviewer.name])
  const row = within(table.getByRole('row', { name: /Security engineer/ }))
  expect(row.getByRole('link', { name: reviewer.name }).getAttribute('href')).toBe('/agents/agent-1')
  expect(row.getByText(reviewer.modelLabel)).toBeTruthy()
  expect(row.getByText('You')).toBeTruthy()
  expect(row.getByText('14 runs · $6.10')).toBeTruthy()
  fireEvent.click(row.getByRole('button', { name: 'More for Security engineer' }))
  expect(screen.getByRole('link', { name: 'Edit' }).getAttribute('href')).toBe('/agents/agent-1/edit')
  fireEvent.keyDown(document, { key: 'Escape' })
  fireEvent.click(table.getByRole('button', { name: 'Hide the agents under Review coordinator', expanded: true }))
  expect(table.queryByText(inbox.name)).toBeNull()
})

it('opens only the matching agents under an agent and marks matches in both fields', async () => {
  vi.spyOn(api, 'agents').mockResolvedValue(listed)
  mount()
  const search = await screen.findByRole('searchbox', { name: 'Search agents' })
  fireEvent.change(search, { target: { value: 'security' } })
  expect(screen.getByRole('button', { name: 'All 2' })).toBeTruthy()
  expect(screen.getByText('1 of 2 agents')).toBeTruthy()
  expect(screen.queryByText(inbox.name)).toBeNull()
  expect(screen.getByText('Security', { selector: 'a mark' })).toBeTruthy()
  expect(screen.getByText('security', { selector: '.wf-does mark' }).parentElement?.textContent).toBe(writer.description)
  expect(screen.getByRole('status').textContent).toBe('2 agents match “security”. One of them is shown under Review coordinator.')
  fireEvent.click(screen.getByRole('button', { name: 'Hide the agents under Review coordinator' }))
  expect(screen.getByRole('button', { name: 'Show 1 of the 2 agents under Review coordinator', expanded: false })).toBeTruthy()
  fireEvent.change(search, { target: { value: 'engineer' } })
  expect(screen.getByRole('status').textContent).toBe('1 agent matches “engineer”. It is shown under Review coordinator.')
  fireEvent.change(search, { target: { value: 'coordinator' } })
  fireEvent.click(screen.getByRole('button', { name: 'Show the 2 agents under Review coordinator', expanded: false }))
  expect(screen.getByText(inbox.name)).toBeTruthy()
  expect(screen.getByText(reviewer.name)).toBeTruthy()
  fireEvent.change(search, { target: { value: 'in' } })
  expect(screen.getByRole('status').textContent).toContain('2 of them are shown under other agents.')
})

it('counts and opens my agents under the agent of a coworker without counting that agent as mine', async () => {
  vi.spyOn(api, 'agents').mockResolvedValue(listed)
  mount()
  expect(await screen.findByRole('button', { name: 'All 4' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Yours 2' }))
  expect(screen.getByText('2 agents')).toBeTruthy()
  expect(screen.getByText(parent.name)).toBeTruthy()
  expect(screen.getByText(inbox.name)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'From coworkers 2' }))
  expect(screen.getByText('2 agents')).toBeTruthy()
  expect(screen.queryByText(inbox.name)).toBeNull()
})

it('lists an agent with no owner only under All', async () => {
  vi.spyOn(api, 'agents').mockResolvedValue([{ ...writer, owner: null, ownerId: null }])
  mount()
  expect(await screen.findByRole('cell', { name: 'No owner' })).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Yours 0' })).toBeTruthy()
  expect(screen.getByRole('button', { name: 'From coworkers 0' })).toBeTruthy()
})

it('filters the search results by owner and counts matches by name and description', async () => {
  vi.spyOn(api, 'agents').mockResolvedValue([reviewer, inbox, writer])
  mount()
  expect(await screen.findByRole('button', { name: 'All 3', pressed: true })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Yours 2' }))
  expect(screen.queryByText(writer.name)).toBeNull()
  const search = screen.getByRole('searchbox', { name: 'Search agents' })
  fireEvent.change(search, { target: { value: 'SECURITY' } })
  expect(screen.getByRole('button', { name: 'Yours 1', pressed: true })).toBeTruthy()
  expect(screen.getByRole('link', { name: reviewer.name })).toBeTruthy()
  expect(screen.queryByText(inbox.name)).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'From coworkers 1' }))
  expect(screen.getByText(writer.name)).toBeTruthy()
  expect(screen.queryByRole('link', { name: reviewer.name })).toBeNull()
  fireEvent.change(search, { target: { value: 'inbox' } })
  expect(screen.getByRole('button', { name: 'From coworkers 0', pressed: true })).toBeTruthy()
  expect(screen.getByRole('status').textContent).toBe('No agents match your search.')
  fireEvent.click(screen.getByRole('button', { name: 'All 1' }))
  expect(screen.getByRole('link', { name: inbox.name })).toBeTruthy()
  expect(api.agents).toHaveBeenCalledTimes(1)
})

it.each([
  ['Yours 0', writer, 'You have no agents yet.'],
  ['From coworkers 0', reviewer, 'No coworker has an agent for Everyone yet.'],
] as const)('explains the empty filter %s', async (filter, agent, message) => {
  vi.spyOn(api, 'agents').mockResolvedValue([agent])
  mount()
  fireEvent.click(await screen.findByRole('button', { name: filter }))
  expect(screen.getByRole('status').textContent).toBe(message)
})

it('explains an empty list and opens New agent', async () => {
  vi.spyOn(api, 'agents').mockResolvedValue([])
  mount()
  expect(await screen.findByRole('heading', { name: 'No agents yet' })).toBeTruthy()
  expect(screen.getByText('An agent is a teammate with its own instructions, skills and model. Make one, then talk to it in Chat or in Slack.')).toBeTruthy()
  expect(screen.getByRole('link', { name: 'New agent' }).getAttribute('href')).toBe('/agents/new')
})

it('links examples to New with the description in the URL', async () => {
  vi.spyOn(api, 'agents').mockResolvedValue([])
  const location = memoryLocation({ path: '/agents', record: true })
  render(<QueryClientProvider client={new QueryClient()}><Router hook={location.hook}><AgentsPage account={member} /></Router></QueryClientProvider>)
  await screen.findByRole('heading', { name: 'No agents yet' })
  for (const example of agentExamples) {
    expect(screen.getByRole('link', { name: example.label }).getAttribute('href')).toBe(`/agents/new?description=${encodeURIComponent(example.description)}`)
  }
})

it('lets an admin delete a coworker agent from its menu', async () => {
  vi.spyOn(api, 'agents').mockResolvedValueOnce([writer]).mockResolvedValue([])
  vi.spyOn(api, 'deleteAgent').mockResolvedValue(undefined)
  vi.spyOn(api, 'agentUsage').mockResolvedValue({ runs: { running: 0, waiting: 0, waitingForYou: 0 }, conversations: [], schedules: [], channelId: null, channelName: null })
  mount({ ...member, role: 'admin' })
  fireEvent.click(await screen.findByRole('button', { name: 'More for Release notes' }))
  fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
  await screen.findByText(/Its 0 conversations are deleted/)
  fireEvent.click(screen.getByRole('button', { name: 'Delete agent' }))
  await waitFor(() => expect(api.deleteAgent).toHaveBeenCalledExactlyOnceWith(writer.id))
  expect(await screen.findByRole('heading', { name: 'No agents yet' })).toBeTruthy()
})

it('puts unused agents last in name order and keeps a cost without runs', async () => {
  const activity = { runs: 0, costUsd: 0, people: 0, lastAskAt: null }
  vi.spyOn(api, 'agents').mockResolvedValue([
    { ...reviewer, activity }, writer, { ...inbox, activity: { ...activity, costUsd: 0.5 } },
  ])
  mount()
  const table = within(await screen.findByRole('table', { name: 'Agents' }))
  expect(table.getAllByRole('link').map((link) => link.textContent)).toEqual([writer.name, inbox.name, reviewer.name])
  expect(table.getByRole('cell', { name: 'No runs' })).toBeTruthy()
  expect(table.getByRole('cell', { name: '0 runs · $0.50' })).toBeTruthy()
})

it('offers Duplicate on a coworker row without Edit or Delete', async () => {
  vi.spyOn(api, 'agents').mockResolvedValue([writer])
  mount()
  fireEvent.click(await screen.findByRole('button', { name: 'More for Release notes' }))
  expect(screen.getByRole('link', { name: 'Duplicate' }).getAttribute('href')).toBe('/agents/new?duplicate=agent-3')
  expect(screen.queryByRole('link', { name: 'Edit' })).toBeNull()
  expect(screen.queryByRole('button', { name: 'Delete' })).toBeNull()
})
