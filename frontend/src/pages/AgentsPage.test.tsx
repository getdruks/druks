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
  id: 'agent-1', version: 1, name: 'Security engineer', slug: 'security-engineer', description: 'Reviews pull requests and dependencies for vulnerabilities',
  instructions: '', skills: [], services: [], harness: 'claude', model: 'anthropic/opus', modelLabel: 'Claude Opus 4.5',
  ownerId: member.id, owner: member, channelId: 'C1', channelName: 'security', numberId: null, number: null, picture: null, isPrivate: false,
  activity: { runs: 14, costUsd: 6.1, people: 2, lastAskAt: '2026-11-17T10:00:00Z' }, billing: null, workflows: [],
}
const inbox: AgentListEntry = {
  ...reviewer, id: 'agent-2', name: 'Inbox helper', description: 'Drafts replies to my mail in my own voice',
  isPrivate: true, channelId: null, channelName: null, billing: { method: 'subscription', providerLabel: 'Anthropic', account: member },
  activity: { runs: 5, costUsd: 1.2, people: 1, lastAskAt: '2026-11-16T10:00:00Z' },
}
const writer: AgentListEntry = {
  ...reviewer, id: 'agent-3', name: 'Release notes', description: 'Writes security release notes', ownerId: coworker.id, owner: coworker,
  channelId: null, channelName: null, picture: { id: 'picture', name: 'agent.png', size: 12, contentType: 'image/png', url: '/api/core/files/picture' },
  activity: { runs: 1, costUsd: 0.4, people: 1, lastAskAt: '2026-11-17T11:00:00Z' },
}

function mount(account = member) {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><AgentsPage account={account} /></QueryClientProvider>)
}

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers() })

it('loads both groups and their row facts with one request', async () => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-11-17T12:00:00Z'))
  const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify([reviewer, inbox, writer])))
  vi.stubGlobal('fetch', fetch)
  mount()
  const yours = await screen.findByRole('region', { name: 'Yours 2' })
  const coworkers = screen.getByRole('region', { name: 'From coworkers 1' })
  expect(within(yours).getByText('Runs on')).toBeTruthy()
  expect(within(yours).getByText('Access')).toBeTruthy()
  expect(within(yours).getByText('Last 7 days')).toBeTruthy()
  expect(within(yours).queryByText('Owner')).toBeNull()
  expect(within(coworkers).getByText('Runs on')).toBeTruthy()
  expect(within(coworkers).getByText('Owner', { selector: '.agents-col-label' })).toBeTruthy()
  expect(within(coworkers).getByText('Last 7 days')).toBeTruthy()
  expect(within(coworkers).getByText('Ravi Patel')).toBeTruthy()
  expect(screen.getByText('Everyone')).toBeTruthy()
  expect(screen.getByText('Only you')).toBeTruthy()
  expect(screen.getByText('Answers in #security')).toBeTruthy()
  expect(screen.getByText('Runs on your Claude plan')).toBeTruthy()
  expect(screen.getByText('14 runs · $6.10')).toBeTruthy()
  expect(screen.getByText('Used 2h ago')).toBeTruthy()
  expect(screen.getByText('Used yesterday')).toBeTruthy()
  expect(screen.getByText('1 run · $0.40')).toBeTruthy()
  expect(screen.getByRole('link', { name: /Security engineer/ }).getAttribute('href')).toBe('/agents/agent-1')
  expect(screen.getByRole('link', { name: 'New agent' }).getAttribute('href')).toBe('/agents/new')
  expect(screen.getByText('SE').classList.contains('druks-avatar')).toBe(true)
  expect(within(coworkers).getByAltText('').getAttribute('src')).toBe(writer.picture!.url)
  expect(screen.getByRole('button', { name: /More for Release notes/ })).toBeTruthy()
  expect(screen.queryByRole('link', { name: 'Edit' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'More for Security engineer' }))
  expect(screen.getByRole('link', { name: 'Edit' }).getAttribute('href')).toBe('/agents/agent-1/edit')
  expect(screen.getByRole('button', { name: 'Delete' })).toBeTruthy()
  fireEvent.keyDown(document, { key: 'Escape' })
  expect(screen.queryByRole('link', { name: 'Edit' })).toBeNull()
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(fetch.mock.calls[0]![0]).toBe('/api/agents')
})

it('filters both groups by name and description as the person types', async () => {
  vi.spyOn(api, 'agents').mockResolvedValue([reviewer, inbox, writer])
  mount()
  const search = await screen.findByRole('searchbox', { name: 'Search agents' })
  fireEvent.change(search, { target: { value: 'SECURITY' } })
  expect(screen.getByRole('region', { name: 'Yours 1' })).toBeTruthy()
  expect(screen.getByRole('region', { name: 'From coworkers 1' })).toBeTruthy()
  expect(screen.queryByText('Inbox helper')).toBeNull()
  fireEvent.change(search, { target: { value: 'no match' } })
  expect(screen.queryByText('Security engineer')).toBeNull()
  expect(screen.queryByText('Release notes')).toBeNull()
  expect(screen.queryByText('No agents yet')).toBeNull()
  expect(screen.queryByRole('region')).toBeNull()
  expect(screen.getByRole('status').textContent).toBe('No agents match your search.')
  fireEvent.change(search, { target: { value: '' } })
  expect(screen.getByText('Inbox helper')).toBeTruthy()
  expect(screen.queryByText('No agents match your search.')).toBeNull()
  expect(api.agents).toHaveBeenCalledTimes(1)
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

it('hides an empty group and the Used line when an agent has no asks', async () => {
  vi.spyOn(api, 'agents').mockResolvedValue([{ ...reviewer, activity: { runs: 0, costUsd: 0, people: 0, lastAskAt: null } }])
  mount()
  expect(await screen.findByText('Security engineer')).toBeTruthy()
  expect(screen.queryByRole('region', { name: /From coworkers/ })).toBeNull()
  expect(screen.getByText('0 runs · $0.00')).toBeTruthy()
  expect(screen.queryByText(/^Used/)).toBeNull()
})

it('offers Duplicate on a coworker row without Edit or Delete', async () => {
  vi.spyOn(api, 'agents').mockResolvedValue([writer])
  mount()
  fireEvent.click(await screen.findByRole('button', { name: 'More for Release notes' }))
  expect(screen.getByRole('link', { name: 'Duplicate' }).getAttribute('href')).toBe('/agents/new?duplicate=agent-3')
  expect(screen.queryByRole('link', { name: 'Edit' })).toBeNull()
  expect(screen.queryByRole('button', { name: 'Delete' })).toBeNull()
})
