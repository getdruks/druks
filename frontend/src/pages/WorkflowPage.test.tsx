import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Router } from 'wouter'

import { api } from '../api/client'
import type { Connection, Service, WorkflowDetail, WorkflowRun } from '../api/types'
import { ActionMessageProvider } from '../components/MessageBar'
import { UserPreferencesProvider } from '../lib/preferences'
import { WorkflowPage } from './WorkflowPage'

const account = { id: 'a1', username: 'ana', isDefault: true, role: 'member' as const }

function run(index: number): WorkflowRun {
  const at = new Date(Date.UTC(2026, 11, 18, 12, 0) - index * 60_000).toISOString()
  return { id: `r${index}`, state: 'finished', createdAt: at, updatedAt: at, failure: null, requestLabel: null, username: 'ana', conversationId: null, startedBy: null }
}

const workflow: WorkflowDetail = {
  file: 'daily-tip-note.yaml', state: 'loaded', problems: [], manifest: { name: 'daily-tip-note', steps: [] } as unknown as WorkflowDetail['manifest'],
  schedule: null, isPaused: false, agent: null, reconnect: null, question: null,
  runs: Array.from({ length: 10 }, (_, index) => run(index)),
  start: null, operations: [], signIns: {}, lastInputs: null, currentSteps: {}, stepFiles: [], results: {},
  changedAt: null, nextRuns: [], timezone: 'UTC', inputs: {}, costs: {}, nextCursor: 'r9', weekRuns: 13, weekCost: 0, weekPeople: 1,
}

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('WorkflowPage', () => {
  it('describes what each part gives and keeps code in technical details', async () => {
    vi.spyOn(api, 'services').mockResolvedValue([{ slug: 'github', title: 'GitHub', usedBy: [] }] as unknown as Service[])
    vi.spyOn(api, 'readWorkflow').mockResolvedValue({
      ...workflow,
      manifest: { name: 's01-plain-inputs', steps: [
        { name: 'done', outputs: [{ name: 'result' }] },
        { name: 'find_contact', call: 'github.issue', outputs: [{ name: 'url', label: 'URL' }] },
        { name: 'look', ask: ['lead.stage', 'lead.note'], approves: 'signoff' },
        { name: 'count', run: 'wc -c', outputs: [{ name: 'byte_count' }] },
      ] },
    })
    render(<QueryClientProvider client={new QueryClient()}><Router>
      <WorkflowPage name="s01-plain-inputs" account={account} />
    </Router></QueryClientProvider>)
    expect(await screen.findByText('Fills in the Result.')).toBeTruthy()
    expect(screen.getByText('Find contact')).toBeTruthy()
    expect(await screen.findByText('Gets the URL from GitHub.')).toBeTruthy()
    expect(screen.getByText('Asks you to approve the Stage and Note.')).toBeTruthy()
    expect(screen.getByText('A script works out the Byte count.')).toBeTruthy()
    expect(screen.getByText('wc -c').closest('details')?.open).toBe(false)
  })

  it('shows the start message', async () => {
    const operation = 'start_daily_tip_note'
    vi.spyOn(api, 'readWorkflow').mockResolvedValue({
      ...workflow,
      operations: [{ id: operation, method: 'POST', path: '/api/workflows/daily-tip-note/start' }],
      start: {
        title: 'Start it', description: '', controls: [], follows: null,
        blocks: [{
          block: 'form', title: '', description: '', fields: [], extraActions: [], submit: 'button', layout: 'stack',
          action: {
            block: 'action', label: 'Daily tip note', operation, arguments: {}, fields: [],
            tone: 'default', confirm: '', refresh: 'page', link: null,
          },
        }],
      },
    })
    vi.spyOn(api, 'callOperation').mockResolvedValue({ id: 'r11', message: '**Daily tip note** started.' })
    render(
      <QueryClientProvider client={new QueryClient()}>
        <Router>
          <ActionMessageProvider>
            <WorkflowPage name="daily-tip-note" account={account} />
          </ActionMessageProvider>
        </Router>
      </QueryClientProvider>,
    )
    fireEvent.click(await screen.findByRole('button', { name: 'Start now' }))

    expect((await screen.findByRole('status')).textContent).toBe('Daily tip note started.')
  })

  it('asks for inputs in a dialog and keeps the draft on a refusal', async () => {
    const operation = 'start_daily_tip_note'
    vi.spyOn(api, 'readWorkflow').mockResolvedValue({
      ...workflow, runs: [], weekRuns: 0,
      operations: [{ id: operation, method: 'POST', path: '/api/workflows/daily-tip-note/start' }],
      start: { title: '', description: '', controls: [], follows: null, blocks: [{
        block: 'form', title: '', description: '', extraActions: [], submit: 'button', layout: 'stack',
        fields: ['Topic', 'Notes'].map(label => ({ field: 'text', name: label.toLowerCase(), label,
          value: '', isRequired: true, helpText: '', placeholder: '' })),
        action: { block: 'action', label: 'Daily tip note', operation, arguments: {}, fields: [],
          tone: 'default', confirm: '', refresh: 'page', link: null },
      }] },
    })
    const call = vi.spyOn(api, 'callOperation').mockResolvedValue({ id: 'r11', message: '**Daily tip note** started.' })
    render(<QueryClientProvider client={new QueryClient()}><Router><ActionMessageProvider>
      <WorkflowPage name="daily-tip-note" account={account} />
    </ActionMessageProvider></Router></QueryClientProvider>)
    expect(await screen.findByText('Nothing yet. Each start shows here.')).toBeTruthy()
    expect(screen.queryByRole('dialog')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Start now' }))
    const form = within(screen.getByRole('dialog'))
    fireEvent.change(form.getByLabelText(/Topic/), { target: { value: 'Design' } })
    fireEvent.click(form.getByRole('button', { name: 'Daily tip note' }))
    expect(form.getByText('Fill this in.')).toBeTruthy()
    expect(call).not.toHaveBeenCalled()
    fireEvent.change(form.getByLabelText(/Notes/), { target: { value: 'Keep it short' } })
    fireEvent.click(form.getByRole('button', { name: 'Daily tip note' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(call).toHaveBeenCalledWith('POST', '/api/workflows/daily-tip-note/start', { topic: 'Design', notes: 'Keep it short' })
  })

  it('fills in the last inputs and asks about the draft only after a change', async () => {
    vi.spyOn(api, 'readWorkflow').mockResolvedValue({
      ...workflow, runs: [], weekRuns: 0, lastInputs: { topic: 'Design' },
      operations: [{ id: 'start_daily_tip_note', method: 'POST', path: '/api/workflows/daily-tip-note/start' }],
      start: { title: '', description: '', controls: [], follows: null, blocks: [{
        block: 'form', title: '', description: '', extraActions: [], submit: 'button', layout: 'stack',
        fields: [{ field: 'text', name: 'topic', label: 'Topic', value: '', isRequired: true, helpText: '', placeholder: '' }],
        action: { block: 'action', label: 'Daily tip note', operation: 'start_daily_tip_note', arguments: {}, fields: [],
          tone: 'default', confirm: '', refresh: 'page', link: null },
      }] },
    })
    render(<QueryClientProvider client={new QueryClient()}><Router><ActionMessageProvider>
      <WorkflowPage name="daily-tip-note" account={account} />
    </ActionMessageProvider></Router></QueryClientProvider>)
    fireEvent.click(await screen.findByRole('button', { name: 'Start now' }))
    fireEvent.click(screen.getByRole('button', { name: 'Use my last inputs' }))
    expect(screen.getByLabelText(/Topic/)).toHaveProperty('value', 'Design')
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByText('Discard what you typed?')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Start now' }))
    fireEvent.click(screen.getByRole('button', { name: 'Use my last inputs' }))
    fireEvent.change(screen.getByLabelText(/Topic/), { target: { value: 'Colour' } })
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.getByText('Discard what you typed?')).toBeTruthy()
  })

  it('shows more runs, then the older ones page by page, until the oldest', async () => {
    vi.spyOn(api, 'readWorkflow').mockResolvedValue(workflow)
    const older = vi.spyOn(api, 'readWorkflowRuns').mockResolvedValue({
      runs: [run(10), run(11), { ...run(12), startedBy: 'watcher' }], inputs: {}, results: { r12: 'The oldest tip' }, currentSteps: {}, costs: {}, nextCursor: null,
    })
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Router><WorkflowPage name="daily-tip-note" account={account} /></Router>
      </QueryClientProvider>,
    )
    const list = () => within(screen.getByRole('region', { name: 'History' })).getAllByRole('listitem')

    await screen.findByRole('heading', { name: 'History' })
    expect(list()).toHaveLength(5)
    fireEvent.click(screen.getByRole('button', { name: 'Show more' }))
    expect(list()).toHaveLength(10)
    expect(older).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Show more' }))

    expect(await screen.findByText('The oldest tip')).toBeTruthy()
    expect(list()).toHaveLength(13)
    expect(within(list()[11]!).getByText('By you')).toBeTruthy()
    expect(within(list()[12]!).getByText('By a watcher')).toBeTruthy()
    expect(older).toHaveBeenCalledWith('daily-tip-note', 'r9')
    expect(screen.queryByRole('button', { name: 'Show more' })).toBeNull()
  })

  it('shows why a run stopped below the newer run that replaced it, and gives no retry of it', async () => {
    const replaced: WorkflowRun = { ...run(1), state: 'cancelled', failure: 'A newer run replaced this run.' }
    vi.spyOn(api, 'readWorkflow').mockResolvedValue({ ...workflow, runs: [{ ...run(0), state: 'running' }, replaced] })
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Router><WorkflowPage name="daily-tip-note" account={account} /></Router>
      </QueryClientProvider>,
    )

    const runs = within(await screen.findByRole('region', { name: 'History' })).getAllByRole('listitem')
    expect(within(runs[0]!).getByText('Working')).toBeTruthy()
    expect(within(runs[1]!).getByText('A newer run replaced this run.')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
  })

  it('names the timezone that its schedule runs in', async () => {
    vi.spyOn(api, 'readWorkflow').mockResolvedValue({ ...workflow, schedule: '45 11 * * *' })
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Router><WorkflowPage name="daily-tip-note" account={account} /></Router>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Every day at 11:45 (UTC)')).toBeTruthy()
  })

  it('lists the next runs in the timezone of the person and names it', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-12-26T12:00:00Z'))
    vi.spyOn(api, 'readWorkflow').mockResolvedValue({ ...workflow, schedule: '15 20 * * *', nextRuns: ['2026-12-26T20:15:00Z'] })
    vi.spyOn(api, 'getPersonalSettings').mockResolvedValue({ timezone: 'Asia/Tokyo', theme: 'system', notificationChannelId: null, chatSubscription: null, dockApps: null })
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <UserPreferencesProvider accountId={account.id}>
          <Router><WorkflowPage name="daily-tip-note" account={account} /></Router>
        </UserPreferencesProvider>
      </QueryClientProvider>,
    )

    const next = await screen.findByRole('list', { name: 'Next, your time' })
    expect(within(next).getByText('Tomorrow, 05:15')).toBeTruthy()
    expect(screen.getByText('Every day at 20:15 (UTC)')).toBeTruthy()
  })

  it('gives the problems of a file that is not valid, and no promise that the change runs', async () => {
    const problem = "steps.0.uses: 'send-report' names no Step file and no Workflow file."
    vi.spyOn(api, 'readWorkflow').mockResolvedValue({ ...workflow, state: 'changed', problems: [problem] })
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Router><WorkflowPage name="daily-tip-note" account={account} /></Router>
      </QueryClientProvider>,
    )

    const alert = within(await screen.findByRole('alert'))
    expect(alert.getByText(problem)).toBeTruthy()
    expect(screen.queryByText(/Druks runs the change/)).toBeNull()
  })

  it('asks for a sign-in, then turns an event workflow on for it', async () => {
    const signIn = { id: 's1', apps: [], identity: { email: 'ana@example.com' }, revokedAt: null } as unknown as Connection
    const gmail = { slug: 'gmail', signInApps: ['daily-tip-note'], connections: [signIn] } as unknown as Service
    vi.spyOn(api, 'readWorkflow').mockResolvedValue({ ...workflow, signIns: { gmail: 'Gmail' } })
    vi.spyOn(api, 'services')
      .mockResolvedValueOnce([{ ...gmail, connections: [{ ...signIn, revokedAt: '2026-12-18T12:00:00Z' }] }])
      .mockResolvedValueOnce([gmail])
      .mockResolvedValue([{ ...gmail, connections: [{ ...signIn, apps: ['daily-tip-note'] }] }])
    const save = vi.spyOn(api, 'setConnectionApps').mockResolvedValue(signIn)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <Router><WorkflowPage name="daily-tip-note" account={account} /></Router>
      </QueryClientProvider>,
    )

    await screen.findByRole('link', { name: 'Connect Gmail' })
    void client.invalidateQueries({ queryKey: ['services'] })
    fireEvent.click(await screen.findByRole('switch', { name: 'Start it for ana@example.com' }))

    expect(await screen.findByText('On')).toBeTruthy()
    expect(save).toHaveBeenCalledWith('s1', ['daily-tip-note'])
    expect(screen.queryByRole('link', { name: 'Connect Gmail' })).toBeNull()
  })
})

it('searches long option lists and sends each date and number separately', async () => {
  const operation = 'start_daily_tip_note'
  const options = Array.from({ length: 13 }, (_, i) => ({ value: String(i), label: 'Person ' + i, group: '' }))
  const base = { isRequired: false, helpText: '' }
  const list = { ...base, field: 'text_area' as const, value: '', placeholder: '', rows: 4, isList: true, isMarkdown: false }
  vi.spyOn(api, 'readWorkflow').mockResolvedValue({
    ...workflow, manifest: { ...workflow.manifest, inputs: [{ name: 'dates', type: 'time' }, { name: 'sizes', type: 'number' }] },
    operations: [{ id: operation, method: 'POST', path: '/api/workflows/daily-tip-note/start' }],
    start: { title: '', description: '', controls: [], follows: null, blocks: [{
      block: 'form', title: '', description: '', extraActions: [], submit: 'button', layout: 'stack',
      fields: [
        { ...base, field: 'select', name: 'owner', label: 'Owner', value: '', options },
        { ...base, field: 'multi_select', name: 'team', label: 'Team', value: [], options },
        { ...list, name: 'dates', label: 'Dates' }, { ...list, name: 'sizes', label: 'Sizes' },
      ],
      action: { block: 'action', label: 'Daily tip note', operation, arguments: {}, fields: [],
        tone: 'default', confirm: '', refresh: 'page', link: null },
    }] },
  })
  const call = vi.spyOn(api, 'callOperation').mockResolvedValue({ id: 'r11', message: 'Started.' })
  render(<QueryClientProvider client={new QueryClient()}><Router><ActionMessageProvider>
    <WorkflowPage name="daily-tip-note" account={account} />
  </ActionMessageProvider></Router></QueryClientProvider>)
  fireEvent.click(await screen.findByRole('button', { name: 'Start now' }))
  const form = within(screen.getByRole('dialog'))
  fireEvent.click(form.getByText('Choose one'))
  fireEvent.change(form.getByLabelText('Search Owner'), { target: { value: '12' } })
  fireEvent.click(form.getByRole('button', { name: 'Person 12' }))
  fireEvent.click(form.getByText('Choose from 13'))
  fireEvent.click(form.getByRole('checkbox', { name: 'Person 3' }))
  expect(form.getByRole('button', { name: 'Remove Person 3' })).toBeTruthy()
  fireEvent.click(form.getByText('+ Add one'))
  fireEvent.change(form.getByLabelText('Dates 1'), { target: { value: '2027-01-07T09:00' } })
  fireEvent.click(form.getByText('+ Add'))
  fireEvent.change(form.getByLabelText('Sizes 1'), { target: { value: '3' } })
  fireEvent.click(form.getByRole('button', { name: 'Daily tip note' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(call).toHaveBeenCalledWith('POST', '/api/workflows/daily-tip-note/start', {
    owner: '12', team: ['3'], dates: [expect.stringMatching(/^2027-01-07T/)], sizes: ['3'],
  })
})

it.each(['member', 'admin'] as const)('shows the shared services used by the workflow to a %s', async role => {
  vi.spyOn(api, 'readWorkflow').mockResolvedValue({
    ...workflow, manifest: { name: 'digest', steps: [{ name: 'review', call: 'github.issue' }, { name: 'send', call: 'slack.send' }] },
  })
  vi.spyOn(api, 'services').mockResolvedValue([
    { slug: 'github', title: 'GitHub', connected: true, usedBy: ['digest'] },
    { slug: 'slack', title: 'Slack', connected: false, usedBy: ['digest'] },
    { slug: 'linear', title: 'Linear', connected: true, usedBy: ['other'] },
  ] as Service[])
  render(<QueryClientProvider client={new QueryClient()}><Router>
    <WorkflowPage name="digest" account={{ ...account, role }} />
  </Router></QueryClientProvider>)
  const details = within(await screen.findByRole('region', { name: 'Details' }))
  expect((await details.findByText('Connected')).parentElement!.textContent).toBe('GitHub Connected')
  expect(details.queryByText('Linear')).toBeNull()
  if (role === 'admin')
    expect(details.getByRole('link', { name: 'Connect Slack' }).getAttribute('href')).toBe('/settings/connections?service=slack&view=connect')
  else {
    expect(details.getByText('Ask an admin to connect Slack.')).toBeTruthy()
    expect(details.queryByRole('link', { name: 'Connect Slack' })).toBeNull()
  }
})
