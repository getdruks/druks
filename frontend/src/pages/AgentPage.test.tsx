import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { Router } from 'wouter'

import { api, ApiError } from '../api/client'
import type { Account, AgentLesson, AgentListEntry, AgentSchedule, RunSummary } from '../api/types'
import { UserPreferencesProvider } from '../lib/preferences'
import { AgentPage } from './AgentPage'

const admin: Account = { id: 'admin', username: 'Sam Lee', role: 'admin', isDefault: true }
const member: Account = { id: 'member', username: 'Mei Chen', role: 'member', isDefault: false }
const agent: AgentListEntry = {
  id: 'agent-1', name: 'Security engineer', slug: 'security-engineer', description: 'Reviews pull requests and dependencies for vulnerabilities',
  instructions: 'Read the diff.\nName each risk.', skills: ['code-quality'], services: ['github', 'linear'], harness: 'claude', model: 'anthropic/opus', effort: null,
  isPrivate: false, ownerId: admin.id, channels: [{ id: 'room', source: 'slack', roomId: 'C1', connectionId: null, instructions: '', guestApps: [], name: '#security' }], parentId: null, fileName: null, picture: null, owner: admin, modelLabel: 'Claude Opus 4.5',
  activity: { runs: 14, costUsd: 6.1, people: 5, lastAskAt: '2026-11-20T10:00:00Z' }, channelName: 'security',
  billing: { method: 'api_key', providerLabel: 'Anthropic', account: null }, workflows: [],
}
const schedule: AgentSchedule = {
  id: 'sweep', accountId: admin.id, accountUsername: admin.username, tool: 'chat_run_task',
  arguments: { task: 'Sweep the dependencies' }, forEach: [{ item: 'acme/api' }], results: [null], fields: [], conversationId: 'c1',
  task: 'Sweep the dependencies', cron: '0 9 * * 1', timezone: 'UTC',
  nextRunAt: '2026-11-23T09:00:00Z', isEnabled: true, room: '#security', channel: 'Slack',
}
const tagLesson: AgentLesson = {
  id: 'tag', text: 'Tag the release, because CI reads the tag.', state: 'accepted', replaces: ['old'], conversationId: 'c9',
  correctedBy: member, decidedBy: admin, decidedAt: '2026-11-20T10:00:00Z', retiredBy: null, retiredAt: null, isEdited: false, isFlagged: false, outsideRead: null,
}
const notesProposal: AgentLesson = {
  id: 'notes', text: 'Tag the release and write its notes.', state: 'proposed', replaces: ['tag'], conversationId: null,
  correctedBy: member, decidedBy: null, decidedAt: null, retiredBy: null, retiredAt: null, isEdited: false, isFlagged: true,
  outsideRead: { server: 'linear', tool: 'get_issue', title: 'mcp__linear__get_issue', input: { id: 'DRU-12' } },
}
function run(id: string): RunSummary {
  return {
    id, app: 'chat', kind: 'chat.run_task', label: 'Run task', task: `Review ${id}`,
    retryFrom: null, state: 'finished', gate: null, createdAt: '2026-11-20T10:00:00Z', updatedAt: '2026-11-20T10:05:00Z',
    accountUsername: member.username, channel: null, scheduleId: null, room: null, agentCalls: [],
  }
}
function mount(account = admin, path = '/agents/agent-1', timezone?: string) {
  window.history.replaceState(null, '', path)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const page = <Router><AgentPage id="agent-1" account={account} /></Router>
  if (timezone) vi.spyOn(api, 'getPersonalSettings').mockResolvedValue({ timezone, theme: 'system', notificationChannelId: null, chatSubscription: null, dockApps: null })
  render(<QueryClientProvider client={client}>{timezone ? <UserPreferencesProvider accountId={account.id}>{page}</UserPreferencesProvider> : page}</QueryClientProvider>)
  return client
}
beforeEach(() => {
  vi.spyOn(api, 'agent').mockResolvedValue(agent)
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  vi.spyOn(api, 'agentSchedules').mockResolvedValue([schedule])
  vi.spyOn(api, 'agentConversations').mockResolvedValue([])
  vi.spyOn(api, 'agentWaiting').mockResolvedValue([])
  vi.spyOn(api, 'agentLessons').mockResolvedValue([])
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
    expect(screen.getByText('Connect yours in Settings → MCP').closest('li')).toHaveProperty('textContent', 'LinearConnect yours in Settings → MCP')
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

  it('lets the owner decide a proposal and act on an accepted lesson', async () => {
    const retired = { ...tagLesson, id: 'old', text: 'Tag it.', state: 'retired' as const, retiredBy: member, retiredAt: '2026-11-21T10:00:00Z' }
    const moved = { ...tagLesson, id: 'moved', text: 'Write notes.', state: 'moved' as const, retiredBy: admin, retiredAt: '2026-11-22T10:00:00Z' }
    vi.mocked(api.agentLessons).mockResolvedValue([retired, moved, tagLesson, notesProposal])
    const change = vi.spyOn(api, 'changeLesson').mockResolvedValue()
    mount()
    fireEvent.click(await screen.findByRole('button', { name: 'Declined, retired and moved' }))
    expect(screen.getByText('Tag it.').closest('li')!.textContent).toMatch(/^Tag it\.Retired by Mei Chen/)
    expect(screen.getByText('Write notes.').closest('li')!.textContent).toMatch(/^Write notes\.Corrected by Mei Chen · accepted by you · moved to the instructions by you/)
    const proposal = within((await screen.findByText(notesProposal.text)).closest('li')!)
    expect(proposal.getByText('The conversation read outside content')).toBeTruthy()
    expect(proposal.getByText('mcp__linear__get_issue')).toBeTruthy()
    expect(proposal.getByText(/"id": "DRU-12"/)).toBeTruthy()
    expect(proposal.getByText(tagLesson.text)).toBeTruthy()
    expect(proposal.queryByRole('link')).toBeNull()
    fireEvent.click(proposal.getByRole('button', { name: 'Edit' }))
    fireEvent.change(proposal.getByRole('textbox', { name: 'Lesson' }), { target: { value: 'Tag it and write notes.' } })
    fireEvent.click(proposal.getByRole('button', { name: 'Accept' }))
    await waitFor(() => expect(change).toHaveBeenCalledWith(agent.id, 'notes', 'accept', 'Tag it and write notes.'))
    fireEvent.click(proposal.getByRole('button', { name: 'Decline' }))
    await waitFor(() => expect(change).toHaveBeenLastCalledWith(agent.id, 'notes', 'decline', undefined))
    const lesson = within(screen.getAllByText(tagLesson.text).at(-1)!.closest('li')!)
    expect(lesson.getByText(/Corrected by Mei Chen · accepted by you/)).toBeTruthy()
    expect(lesson.getByRole('link', { name: 'Open the conversation' }).getAttribute('href')).toBe('/chat/c9')
    fireEvent.click(lesson.getByRole('button', { name: 'Move to instructions' }))
    await waitFor(() => expect(change).toHaveBeenLastCalledWith(agent.id, 'tag', 'move', undefined))
    fireEvent.click(lesson.getByRole('button', { name: 'Roll back' }))
    await waitFor(() => expect(change).toHaveBeenLastCalledWith(agent.id, 'tag', 'roll-back', undefined))
    fireEvent.click(lesson.getByRole('button', { name: 'Retire' }))
    await waitFor(() => expect(change).toHaveBeenLastCalledWith(agent.id, 'tag', 'retire', undefined))
  })

  it('scrolls to the lesson that a notice in a chat links to', async () => {
    const scroll = vi.fn()
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { value: scroll, configurable: true })
    onTestFinished(() => { delete (HTMLElement.prototype as Partial<HTMLElement>).scrollIntoView })
    vi.mocked(api.agentLessons).mockResolvedValue([tagLesson, { ...notesProposal, outsideRead: { server: null, tool: 'Fetch https://example.com/post', title: 'Fetch https://example.com/post', input: { url: 'https://example.com/post' } } }])
    mount(admin, '/agents/agent-1?lesson=notes')
    const proposal = (await screen.findByText(notesProposal.text)).closest('li')!
    expect(within(proposal).getByText('Fetch https://example.com/post')).toBeTruthy()
    // The lesson keeps the call's input only, so the row claims no status and no output.
    expect(within(proposal).queryByText('Complete')).toBeNull()
    expect(within(proposal).queryByText('No output.')).toBeNull()
    await waitFor(() => expect(scroll).toHaveBeenCalledTimes(1))
    expect(scroll.mock.contexts[0]).toBe(proposal)
    expect(proposal.getAttribute('aria-current')).toBe('true')
  })

  it('offers only Decline for a proposal whose lesson changed since', async () => {
    vi.mocked(api.agentLessons).mockResolvedValue([{ ...notesProposal, replaces: ['gone'] }])
    mount()
    const proposal = within((await screen.findByText(notesProposal.text)).closest('li')!)
    expect(proposal.getByText('It replaces a lesson that changed after it was proposed. Decline it, and a later review can propose its rule again.')).toBeTruthy()
    expect(proposal.getAllByRole('button').map((button) => button.textContent)).toEqual(['Decline'])
  })

  it('shows another user the accepted lessons with no actions', async () => {
    vi.mocked(api.agentLessons).mockResolvedValue([tagLesson])
    mount(member)
    const lesson = within((await screen.findByText(tagLesson.text)).closest('li')!)
    expect(lesson.getByText(/Corrected by you · accepted by Sam Lee/)).toBeTruthy()
    expect(lesson.queryByRole('button')).toBeNull()
  })

  it('shows the slug and the workflows that work as the agent', async () => {
    vi.mocked(api.agent).mockResolvedValue({ ...agent, workflows: [{ kind: 'release.cut', agent: 'security-engineer' }, { kind: 'osv-scan', agent: '{{ workflow.reviewer }}' }] })
    mount()
    expect((await screen.findByText('Slug')).nextElementSibling).toHaveProperty('textContent', 'security-engineerThe file of a workflow names this agent with agent: security-engineer.')
    expect(screen.getByText('Workflows').nextElementSibling).toHaveProperty('textContent', "release.cutosv-scan from input 'reviewer'")
  })

  it('keeps waiting work separate and loads results only when the row opens', async () => {
    const old = { ...run('old'), state: 'parked' as const, inputRequest: { presentation: 'in_app' as const, label: 'Open a fix?' } }
    vi.mocked(api.agentWaiting).mockResolvedValue([old])
    const result = { runId: 'latest', conversationId: null, threadUrl: null, state: 'finished' as const, text: 'No changes', createdAt: old.createdAt }
    vi.mocked(api.agentSchedules).mockResolvedValue([{ ...schedule, results: [result] }])
    const history = vi.spyOn(api, 'scheduleRuns').mockResolvedValueOnce({ runs: [result], nextCursor: 'before' })
      .mockResolvedValue({ runs: [{ ...result, runId: 'earlier', text: 'One change' }], nextCursor: null })
    mount(member)
    expect((await screen.findByRole('link', { name: 'Answer' })).getAttribute('href')).toBe('/runs/old')
    expect(history).not.toHaveBeenCalled()
    fireEvent.click(await screen.findByRole('button', { name: /acme\/api/ }))
    fireEvent.click(await screen.findByRole('button', { name: 'Older runs' }))
    expect((await screen.findByText('One change')).closest('li')!.querySelector('a')?.getAttribute('href')).toBe('/runs/earlier')
    expect(history).toHaveBeenLastCalledWith('sweep', 0, 'before')
    expect(screen.queryByRole('button', { name: 'Add another' })).toBeNull()
  })

  it('links the latest result and each earlier run to their own chat and Slack thread', async () => {
    const latest = {
      runId: 'latest', state: 'finished' as const, text: 'No changes', createdAt: '2026-07-02T08:00:00Z',
      conversationId: 'new-chat', threadUrl: 'https://slack.com/archives/C1/p17125?cid=C1&thread_ts=1712.5',
    }
    const earlier = {
      ...latest, runId: 'earlier', text: 'One change', createdAt: '2026-07-01T08:00:00Z',
      conversationId: 'old-chat', threadUrl: 'https://slack.com/archives/C1/p15125?cid=C1&thread_ts=1512.5',
    }
    vi.mocked(api.agentSchedules).mockResolvedValue([{ ...schedule, conversationId: null, results: [latest] }])
    vi.spyOn(api, 'scheduleRuns').mockResolvedValue({ runs: [latest, earlier], nextCursor: null })
    mount()
    expect((await screen.findByRole('link', { name: 'Open chat' })).getAttribute('href')).toBe('/chat/new-chat')
    const slack = screen.getByRole('link', { name: 'Open in Slack' })
    expect(slack.getAttribute('href')).toBe(latest.threadUrl)
    expect(slack.getAttribute('target')).toBe('_blank')
    fireEvent.click(screen.getByRole('button', { name: /No changes/ }))
    const row = within((await screen.findByText('One change')).closest('li')!)
    expect(row.getByRole('link', { name: 'Open chat' }).getAttribute('href')).toBe('/chat/old-chat')
    expect(row.getByRole('link', { name: 'Open in Slack' }).getAttribute('href')).toBe(earlier.threadUrl)
  })

  it('says that a call with a result and no run started no run', async () => {
    const result = { runId: null, conversationId: null, threadUrl: null, state: 'finished' as const, text: null, createdAt: '2026-07-01T08:00:00Z' }
    vi.mocked(api.agentSchedules).mockResolvedValue([{ ...schedule, results: [result] }])
    vi.spyOn(api, 'scheduleRuns').mockResolvedValue({ runs: [], nextCursor: null })
    mount(member)
    fireEvent.click(await screen.findByRole('button', { name: /Finished/ }))
    expect(await screen.findByText('This call started no run.')).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'Open chat' })).toBeNull()
    expect(screen.queryByRole('link', { name: 'Open in Slack' })).toBeNull()
  })

  it('adds an item in place and keeps the other items', async () => {
    const change = vi.spyOn(api, 'changeSchedule').mockResolvedValue({})
    mount()
    fireEvent.click(await screen.findByRole('button', { name: 'Add another' }))
    const input = screen.getByRole('textbox', { name: 'Add another' })
    fireEvent.change(input, { target: { value: 'acme/web' } })
    fireEvent.submit(input.closest('form')!)
    await waitFor(() => expect(change).toHaveBeenCalledWith('sweep', {
      tool: schedule.tool, arguments: schedule.arguments, cron: schedule.cron, for_each: [{ item: 'acme/api' }, { item: 'acme/web' }],
    }))
    await waitFor(() => expect(api.agentSchedules).toHaveBeenCalledTimes(2))
  })

  it('creates one schedule for a list and a Slack channel', async () => {
    vi.spyOn(api, 'scheduleRooms').mockResolvedValue([{ id: 'C1', name: 'releases' }])
    const create = vi.spyOn(api, 'createAgentSchedule').mockResolvedValue({ id: 'new-id' })
    mount()
    fireEvent.click(await screen.findByRole('button', { name: 'New schedule' }))
    expect(screen.getByText('First run Friday at 15:00')).toBeTruthy()
    fireEvent.change(screen.getByLabelText('What should it do?'), { target: { value: 'Check releases' } })
    const input = screen.getByLabelText('Run it once for each (optional)')
    fireEvent.paste(input, { clipboardData: { getData: () => 'acme/api\nacme/web' } })
    fireEvent.change(await screen.findByRole('combobox', { name: 'Report in' }), { target: { value: 'C1' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(create).toHaveBeenCalledWith(agent.id, {
      task: 'Check releases', for_each: ['acme/api', 'acme/web'], cron: '0 15 * * 5', room: 'C1',
    }))
  })

  it('shows the current chat and expands the older chats in place', async () => {
    const chat = { id: 'c1', isCurrent: true, channel: null, lastMessageAt: '2026-11-20T10:00:00Z', title: 'Releases', reply: 'One change' }
    vi.mocked(api.agentConversations).mockResolvedValue([chat, { ...chat, id: 'c2', title: 'Notes', channel: 'WhatsApp', isCurrent: false }])
    mount()
    expect((await screen.findByRole('link', { name: 'Releases' })).getAttribute('href')).toBe('/chat/c1')
    expect(screen.getByRole('link', { name: 'New chat' }).getAttribute('href')).toBe('/chat/new?agent=agent-1')
    expect(screen.queryByText('Notes')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Older chats' }))
    expect(screen.getByText('In WhatsApp · One change')).toBeTruthy()
  })

  it('shows a member an agent with no owner without edit controls', async () => {
    vi.mocked(api.agent).mockResolvedValue({ ...agent, ownerId: null, owner: null })
    mount(member)
    expect(await screen.findByText('No owner')).toBeTruthy()
    expect(screen.getByText(/Only admins can change it/)).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'Edit' })).toBeNull()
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
    await screen.findByText(/reports in #security.* · Paused/)
    cleanup()
    mount()
    expect(await screen.findByRole('switch')).toHaveProperty('checked', false)
    fireEvent.click(screen.getByRole('switch'))
    await waitFor(() => expect(change).toHaveBeenLastCalledWith('sweep', true))
    await waitFor(() => expect(screen.getByRole('switch')).toHaveProperty('checked', true))
    fireEvent.click(screen.getByRole('button', { name: 'Sweep the dependencies' }))
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }))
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
    expect(await screen.findByText('No schedules yet.')).toBeTruthy()
    expect(screen.getByText('You have no chat with this agent in Druks yet.')).toBeTruthy()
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
    expect(await screen.findByText(/Every Monday at 09:00 · reports in Slack · Asia\/Singapore/)).toBeTruthy()
  })
})
