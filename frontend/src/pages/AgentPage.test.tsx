import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Router } from 'wouter'

import { api, ApiError } from '../api/client'
import type { Account, AgentAsk, AgentListEntry, AgentRun, AgentSchedule } from '../api/types'
import { UserPreferencesProvider } from '../lib/preferences'
import { AgentPage } from './AgentPage'

const admin: Account = { id: 'admin', username: 'Sam Lee', role: 'admin', isDefault: true }
const member: Account = { id: 'member', username: 'Mei Chen', role: 'member', isDefault: false }
const agent: AgentListEntry = {
  id: 'agent-1', name: 'Security engineer', slug: 'security-engineer', description: 'Reviews pull requests and dependencies for vulnerabilities',
  instructions: 'Read the diff.\nName each risk.', skills: ['code-quality'], services: ['github', 'linear'], harness: 'claude', model: 'anthropic/opus',
  isPrivate: false, ownerId: admin.id, channelId: 'C1', numberId: null, picture: null, owner: admin, modelLabel: 'Claude Opus 4.5',
  activity: { runs: 14, costUsd: 6.1, people: 5, lastAskAt: '2026-11-20T10:00:00Z' }, channelName: 'security', number: null,
  billing: { method: 'api_key', providerLabel: 'Anthropic', account: null }, workflows: [],
}
const schedule: AgentSchedule = {
  id: 'sweep', accountId: admin.id, accountUsername: admin.username, tool: 'chat_run_task',
  task: 'Sweep the dependencies', cron: '0 9 * * 1', timezone: 'UTC',
  nextRunAt: '2026-11-23T09:00:00Z', isEnabled: true, room: '#security', source: 'slack',
}
function run(id: string): AgentRun {
  return {
    type: 'run', id, app: 'chat', kind: 'chat.run_task', label: 'Run task', task: `Review ${id}`,
    retryFrom: null, state: 'finished', gate: null, createdAt: '2026-11-20T10:00:00Z', updatedAt: '2026-11-20T10:05:00Z',
    accountUsername: member.username, source: 'web', scheduleId: null, room: null, agentCalls: [],
  }
}
function mount(account = admin, path = '/agents/agent-1', timezone?: string) {
  window.history.replaceState(null, '', path)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const page = <Router><AgentPage id="agent-1" account={account} /></Router>
  if (timezone) vi.spyOn(api, 'getPersonalSettings').mockResolvedValue({ timezone, theme: 'system', notificationChannelId: null, chatSubscription: null })
  render(<QueryClientProvider client={client}>{timezone ? <UserPreferencesProvider accountId={account.id}>{page}</UserPreferencesProvider> : page}</QueryClientProvider>)
  return client
}
beforeEach(() => {
  vi.spyOn(api, 'agent').mockResolvedValue(agent)
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  vi.spyOn(api, 'agentSchedules').mockResolvedValue([schedule])
  vi.spyOn(api, 'agentRuns').mockResolvedValue({ runs: [], nextCursor: null })
  vi.spyOn(api, 'agentWaiting').mockResolvedValue([])
  vi.spyOn(api, 'agentServices').mockResolvedValue([
    { name: 'github', title: 'GitHub', credential: 'service_connection', connected: true, profile: { login: 'samlee' } },
    { name: 'linear', title: 'Linear', credential: 'grant', connected: false, profile: {} },
  ])
  vi.spyOn(api, 'agentUsage').mockResolvedValue({ runs: { running: 0, waiting: 0, waitingForYou: 0 }, conversations: [], schedules: [], channelId: null, channelName: null })
})
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

describe('AgentPage', () => {
  it('removes a deleted agent from an already open page', async () => {
    const client = mount()
    await screen.findByRole('heading', { name: agent.name })
    vi.mocked(api.agent).mockRejectedValue(new ApiError('Agent not found.', 404, null))
    await client.invalidateQueries({ queryKey: ['agents', agent.id] })
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', 'Agent not found. Try again')
    expect(screen.queryByRole('heading', { name: agent.name })).toBeNull()
    expect(screen.queryByRole('link', { name: 'Chat' })).toBeNull()
  })

  it('keeps the page and says so when a refresh of the agent fails', async () => {
    const client = mount()
    await screen.findByRole('heading', { name: agent.name })
    vi.mocked(api.agent).mockRejectedValue(new Error('Server error'))
    await client.invalidateQueries({ queryKey: ['agents', agent.id] })
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', 'Could not refresh this agent. Server error Try again')
    expect(screen.getByRole('heading', { name: agent.name })).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Chat' })).toBeTruthy()
  })

  it('shows the owner header and setup, with Chat and a Delete menu', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    const remove = vi.spyOn(api, 'deleteAgent').mockResolvedValue()
    mount()
    expect((await screen.findByRole('link', { name: 'Chat' })).getAttribute('href')).toBe('/chat?agent=agent-1')
    expect(await screen.findByText('Claude Opus 4.5')).toBeTruthy()
    expect(screen.getByText('in Claude Code · paid with the shared Anthropic API key')).toBeTruthy()
    expect(screen.getByText('code-quality')).toBeTruthy()
    expect((await screen.findByText('Your sign-in: samlee')).closest('li')).toHaveProperty('textContent', 'GitHubYour sign-in: samlee')
    expect(screen.getByText('Connect yours in Settings → MCP servers').closest('li')).toHaveProperty('textContent', 'LinearConnect yours in Settings → MCP servers')
    expect(screen.getByText('Sam Lee (you)')).toBeTruthy()
    expect(screen.getByText('$6.10')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'More' }))
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    await screen.findByText(/Its 0 conversations are deleted/)
    fireEvent.click(screen.getByRole('button', { name: 'Delete agent' }))
    await waitFor(() => expect(remove).toHaveBeenCalledWith(agent.id))
    await waitFor(() => expect(window.location.pathname).toBe('/agents'))
    expect(api.agent).toHaveBeenCalledTimes(1)
  })

  it('shows the slug and the workflows whose file names the agent', async () => {
    vi.mocked(api.agent).mockResolvedValue({ ...agent, workflows: ['release.cut', 'osv-scan'] })
    mount()
    expect((await screen.findByText('Slug')).nextElementSibling).toHaveProperty('textContent', 'security-engineerThe file of a workflow names this agent with agent: security-engineer.')
    expect(screen.getByText('Workflows').nextElementSibling).toHaveProperty('textContent', 'release.cutosv-scan')
  })

  it('loads older runs in place and shows a waiting run beyond the first page', async () => {
    const old = { ...run('old'), state: 'parked' as const, inputRequest: { presentation: 'in_app' as const, label: 'Open a fix?' } }
    const first = Array.from({ length: 5 }, (_, index) => run(String(index)))
    first[0] = { ...first[0]!, source: 'slack', room: '#security' }
    first[1] = { ...first[1]!, scheduleId: 'sweep', scheduleCron: '0 9 * * 1', state: 'scheduled', createdAt: new Date(Date.now() - 2 * 86_400_000).toISOString() }
    first[2] = { ...first[2]!, scheduleId: 'sweep', scheduleCron: '0 9 * * 1' }
    vi.mocked(api.agentRuns).mockImplementation(async (_id, before) => before ? { runs: [old], nextCursor: null } : { runs: first, nextCursor: '4' })
    vi.mocked(api.agentWaiting).mockResolvedValue([old])
    mount(member)
    const answer = await screen.findByRole('link', { name: 'Answer' })
    expect(answer.getAttribute('href')).toBe('/runs/old')
    expect(screen.queryByRole('link', { name: 'Review old' })).toBeNull()
    expect(await screen.findByText(/asked by you in #security/)).toBeTruthy()
    expect(screen.getByText(/Queued · on its Monday schedule/)).toBeTruthy()
    expect(screen.getByText(/^\w+day \d\d:\d\d$/)).toBeTruthy()
    expect(screen.getByText(/^(Nov 20 \d\d:00|2026-11-20)$/)).toBeTruthy()
    expect(screen.queryByRole('main')).toBeNull()
    expect(screen.getByRole('region', { name: 'Recent runs' }).compareDocumentPosition(screen.getByRole('complementary')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Show more' }))
    expect(await screen.findByRole('link', { name: 'Review old' })).toBeTruthy()
    expect(api.agentRuns).toHaveBeenLastCalledWith(agent.id, '4')
    expect(screen.getByRole('link', { name: 'Review 0' })).toBeTruthy()
    expect(window.location.pathname).toBe('/agents/agent-1')
    expect(screen.queryByRole('button', { name: 'Show more' })).toBeNull()
  })

  it('shows what a person asked in Slack as a run with the cost of the answer', async () => {
    const ask: AgentAsk = {
      type: 'ask', id: 'ask', body: 'Which topic should we cover?', transcript: '', file: null, state: 'replied', createdAt: new Date().toISOString(),
      accountUsername: member.username, source: 'slack', room: null, costUsd: 1.65,
    }
    vi.mocked(api.agentRuns).mockResolvedValue({ runs: [ask, run('0')], nextCursor: null })
    mount(member)
    expect(await screen.findByText('Which topic should we cover?')).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'Which topic should we cover?' })).toBeNull()
    expect(screen.getByText(/^Finished · asked by you in Slack/)).toBeTruthy()
    expect(screen.getByText('$1.65')).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Review 0' })).toBeTruthy()
  })

  it('titles an ask that has no text with its voice note, or else with the name of its file', async () => {
    const file = { id: 'file-1', name: 'audio_message.m4a', contentType: 'audio/mp4', size: 1, url: '/api/files/file-1' }
    const spoken: AgentAsk = {
      type: 'ask', id: 'spoken', body: '', transcript: 'What is the weather like?', file, state: 'replied', createdAt: new Date().toISOString(),
      accountUsername: member.username, source: 'slack', room: null, costUsd: 0.35,
    }
    vi.mocked(api.agentRuns).mockResolvedValue({ runs: [spoken, { ...spoken, id: 'shared', transcript: '', file: { ...file, name: 'plan.pdf' } }], nextCursor: null })
    mount(member)
    expect(await screen.findByText('What is the weather like?')).toBeTruthy()
    expect(screen.getByText('plan.pdf')).toBeTruthy()
  })

  it('shows a coworker the owner and controls only on their own schedules', async () => {
    vi.mocked(api.agentSchedules).mockResolvedValue([schedule, { ...schedule, id: 'mine', accountId: member.id, accountUsername: member.username, task: 'Check the gate' }])
    mount(member)
    expect(await screen.findByText('Owned by Sam Lee')).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'Edit' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'More' })).toBeNull()
    expect(screen.getByRole('link', { name: 'Duplicate' }).getAttribute('href')).toBe('/agents/new?duplicate=agent-1')
    expect(await screen.findByRole('switch', { name: 'Run Check the gate on its schedule' })).toBeTruthy()
    expect(screen.getAllByRole('switch')).toHaveLength(1)
    expect(screen.queryByRole('button', { name: 'Delete the schedule Sweep the dependencies' })).toBeNull()
  })

  it('pauses, reloads, resumes, and deletes a schedule', async () => {
    let saved = { ...schedule }
    vi.mocked(api.agentSchedules).mockImplementation(async () => [saved])
    const change = vi.spyOn(api, 'setScheduleEnabled').mockImplementation(async (_id, enabled) => {
      saved = { ...saved, isEnabled: enabled, nextRunAt: enabled ? schedule.nextRunAt : null }
      return { isEnabled: enabled }
    })
    const stop = vi.spyOn(api, 'stopSchedule').mockResolvedValue()
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    mount()
    fireEvent.click(await screen.findByRole('switch'))
    await waitFor(() => expect(change).toHaveBeenCalledWith('sweep', false))
    await screen.findByText(/set by you · Paused/)
    cleanup()
    mount()
    expect(await screen.findByRole('switch')).toHaveProperty('checked', false)
    fireEvent.click(screen.getByRole('switch'))
    await waitFor(() => expect(change).toHaveBeenLastCalledWith('sweep', true))
    await waitFor(() => expect(screen.getByRole('switch')).toHaveProperty('checked', true))
    fireEvent.click(screen.getByRole('button', { name: 'Delete the schedule Sweep the dependencies' }))
    await waitFor(() => expect(stop).toHaveBeenCalledWith('sweep'))
  })

  it('keeps a schedule switch disabled until its new state loads', async () => {
    let finishRead!: (schedules: AgentSchedule[]) => void
    vi.spyOn(api, 'setScheduleEnabled').mockResolvedValue({ isEnabled: false })
    mount()
    const toggle = await screen.findByRole('switch')
    vi.mocked(api.agentSchedules).mockReturnValue(new Promise((resolve) => { finishRead = resolve }))
    fireEvent.click(toggle)
    await waitFor(() => expect(api.agentSchedules).toHaveBeenCalledTimes(2))
    expect(screen.getByRole('switch')).toHaveProperty('disabled', true)
    await act(async () => { finishRead([{ ...schedule, isEnabled: false, nextRunAt: null }]) })
    await waitFor(() => expect(screen.getByRole('switch')).toHaveProperty('disabled', false))
  })

  it('disables Chat with a reason when an admin opens another owner’s private agent', async () => {
    vi.mocked(api.agent).mockResolvedValue({ ...agent, isPrivate: true, ownerId: member.id, owner: member })
    mount()
    expect(await screen.findByRole('button', { name: 'Chat' })).toHaveProperty('disabled', true)
    expect(screen.getByText('Only the owner can talk to this private agent.')).toBeTruthy()
    expect(screen.getByText('Only Mei Chen')).toBeTruthy()
    expect(screen.getAllByRole('link', { name: 'Edit' })).toHaveLength(2)
  })

  it('keeps the page usable without Slack and after a secondary read fails', async () => {
    vi.mocked(api.agent).mockResolvedValue({ ...agent, channelName: null, billing: null })
    vi.mocked(api.agentSchedules).mockRejectedValueOnce(new Error('Server error'))
    mount()
    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toContain('Could not load the schedules.')
    expect(screen.getByRole('link', { name: 'Chat' })).toBeTruthy()
    expect(screen.getByRole('heading', { name: 'Instructions' })).toBeTruthy()
    expect(screen.queryByText('security', { exact: true })).toBeNull()
    fireEvent.click(within(alert).getByRole('button', { name: 'Try again' }))
    expect(await screen.findByRole('switch')).toBeTruthy()
  })

  it('shows the created state without a history flag and copies the Slack handle', async () => {
    const clipboard = { writeText: vi.fn().mockResolvedValue(undefined) }
    vi.stubGlobal('navigator', { ...navigator, clipboard })
    vi.mocked(api.agent).mockResolvedValue({ ...agent, activity: { runs: 0, costUsd: 0, people: 0, lastAskAt: null } })
    vi.mocked(api.agentSchedules).mockResolvedValue([])
    mount(admin, '/agents/agent-1?created=1')
    expect(await screen.findByText('Security engineer is ready')).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Chat now' }).getAttribute('href')).toBe('/chat?agent=agent-1')
    expect(await screen.findByText('No schedules yet. In a chat, ask it to do a task every day or every week.')).toBeTruthy()
    expect(screen.getByText('No runs yet. Ask it something in Chat, or tag it in Slack.')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Show all' })).toBeNull()
    expect(window.location.search).toBe('')
    fireEvent.click(screen.getByRole('button', { name: 'Copy @Druks Security engineer' }))
    await waitFor(() => expect(clipboard.writeText).toHaveBeenCalledWith('@Druks Security engineer'))
  })

  it('unfolds instructions only when text is clipped', async () => {
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(200)
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(100)
    vi.mocked(api.agent).mockResolvedValue({ ...agent, instructions: '## How you work\n\n- Read the **whole** diff.\n- Use `git diff`.\n\n[Guide](https://example.com)' })
    mount()
    const instructions = await screen.findByRole('region', { name: 'Instructions' })
    expect(await within(instructions).findByRole('heading', { name: 'How you work' })).toBeTruthy()
    expect(within(instructions).getAllByRole('listitem')).toHaveLength(2)
    expect(within(instructions).getByText('whole').tagName).toBe('STRONG')
    expect(within(instructions).getByText('git diff').tagName).toBe('CODE')
    expect(within(instructions).getByRole('link', { name: 'Guide' }).getAttribute('href')).toBe('https://example.com')
    fireEvent.click(await screen.findByRole('button', { name: 'Show all' }))
    expect(document.getElementById('agent-instruction-text')?.classList.contains('agents-clamp')).toBe(false)
    expect(screen.queryByRole('button', { name: 'Show all' })).toBeNull()
  })

  it('names a different schedule timezone and distinguishes a Slack DM from Chat', async () => {
    vi.mocked(api.agentSchedules).mockResolvedValue([{ ...schedule, room: null, timezone: 'Asia/Singapore' }])
    mount(admin, '/agents/agent-1', 'Europe/Athens')
    expect(await screen.findByText(/Every Monday at 09:00 \(Asia\/Singapore\) · reports to you in Slack/)).toBeTruthy()
  })
})
