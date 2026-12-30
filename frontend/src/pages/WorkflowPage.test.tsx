import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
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
  file: 'daily-tip-note.yaml', state: 'loaded', manifest: { name: 'daily-tip-note', steps: [] } as unknown as WorkflowDetail['manifest'],
  schedule: null, isPaused: false, agent: null, reconnect: null, question: null,
  runs: Array.from({ length: 10 }, (_, index) => run(index)),
  start: null, operations: [], signIns: {}, lastInputs: null, currentSteps: {}, stepFiles: [], otherChangedFiles: null, results: {},
  changedAt: null, nextRuns: [], timezone: 'UTC', inputs: {}, costs: {}, nextCursor: 'r9', weekRuns: 13, weekCost: 0, weekPeople: 1,
}

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('WorkflowPage', () => {
  it('shows the start message and links to the new run', async () => {
    const operation = 'start_daily_tip_note'
    vi.spyOn(api, 'readWorkflow').mockResolvedValue({
      ...workflow,
      operations: [{ id: operation, method: 'POST', path: '/api/workflows/daily-tip-note/start' }],
      start: {
        title: 'Start it', description: '', controls: [], follows: null,
        blocks: [{
          block: 'form', title: '', description: '', fields: [], extraActions: [], submit: 'button', layout: 'stack',
          action: {
            block: 'action', label: 'Start daily tip note', operation, arguments: {}, fields: [],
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
    fireEvent.click(await screen.findByRole('button', { name: 'Start' }))

    const link = await screen.findByRole('link', { name: 'Open the run' })
    expect(link.getAttribute('href')).toBe('/runs/r11')
    expect(screen.getByRole('status').textContent).toBe('Daily tip note started.')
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
    const list = () => within(screen.getByRole('region', { name: 'Recent runs' })).getAllByRole('listitem')

    await screen.findByRole('heading', { name: 'Recent runs' })
    expect(list()).toHaveLength(5)
    fireEvent.click(screen.getByRole('button', { name: 'Show more' }))
    expect(list()).toHaveLength(10)
    expect(older).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Show more' }))

    expect(await screen.findByText('Finished. The oldest tip')).toBeTruthy()
    expect(list()).toHaveLength(13)
    expect(within(list()[11]!).getByText('started by you')).toBeTruthy()
    expect(within(list()[12]!).getByText('started by a watcher')).toBeTruthy()
    expect(older).toHaveBeenCalledWith('daily-tip-note', 'r9')
    expect(screen.queryByRole('button', { name: 'Show more' })).toBeNull()
  })

  it('says in the delete dialog what goes live at once with an app server', async () => {
    vi.spyOn(api, 'readWorkflow').mockResolvedValue({ ...workflow, otherChangedFiles: [{ file: 'mail.yaml', kind: 'Workflow' }] })
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Router><WorkflowPage name="daily-tip-note" account={{ ...account, role: 'admin' }} /></Router>
      </QueryClientProvider>,
    )

    const dialog = await screen.findByRole('alertdialog', { hidden: true })
    expect(within(dialog).getByText('Druks stops this workflow at once and cancels its live runs.')).toBeTruthy()
    expect(within(dialog).getByText('Druks also uses the changed file mail.yaml at once.')).toBeTruthy()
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

    const next = await screen.findByRole('list', { name: 'Next runs in your timezone (Asia/Tokyo)' })
    expect(within(next).getByText('Dec 27 05:15')).toBeTruthy()
    expect(screen.getByText('Every day at 20:15 (UTC)')).toBeTruthy()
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

    await screen.findByRole('link', { name: 'Connect a Gmail sign-in' })
    void client.invalidateQueries({ queryKey: ['services'] })
    fireEvent.click(await screen.findByRole('switch', { name: 'Run this workflow on ana@example.com' }))

    expect(await screen.findByText('On')).toBeTruthy()
    expect(save).toHaveBeenCalledWith('s1', ['daily-tip-note'])
    expect(screen.queryByRole('link', { name: 'Connect a Gmail sign-in' })).toBeNull()
  })
})
