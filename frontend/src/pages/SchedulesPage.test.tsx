import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Router } from 'wouter'

import { api } from '../api/client'
import type { DashboardAgentSchedule, DashboardReminder, DashboardSchedule, ScheduleResult } from '../api/types'
import { SchedulesPage } from './SchedulesPage'

vi.mock('../api/client', () => ({ api: {
  dashboardSchedules: vi.fn(),
  agents: vi.fn(),
  scheduleRooms: vi.fn(),
  listWorkflows: vi.fn(),
  updateAppSettings: vi.fn(),
  runSchedule: vi.fn(),
  changeSchedule: vi.fn(),
  setScheduleEnabled: vi.fn(),
  stopSchedule: vi.fn(),
  changeReminder: vi.fn(),
  deleteReminder: vi.fn(),
} }))

// Tuesday 15 December 2026, 08:00 in Madrid.
const NOW = new Date('2026-12-15T07:00:00Z')
const digest: DashboardSchedule = {
  app: 'notes', kind: 'notes.daily_digest', cron: '0 9 * * *', defaultCron: '0 9 * * *',
  enabled: true, timezone: 'Europe/Madrid', nextRunAt: '2026-12-15T08:00:00Z', runs: [],
}
const nightly: DashboardSchedule = { ...digest, kind: 'notes.nightly', cron: '0 3 * * *', enabled: false, nextRunAt: null }
const news: DashboardAgentSchedule = {
  id: 's1', conversationId: 'c1', agent: 'Sales researcher', tool: 'chat_run_task',
  task: 'Find news about the companies I call today', fields: [], forEach: [], channel: null, room: null,
  arguments: { task: 'Find news about the companies I call today' }, cron: '30 8 * * 1-5',
  timezone: 'Europe/Madrid', nextRunAt: '2026-12-16T07:30:00Z', isEnabled: true, results: [null],
}
const finished: ScheduleResult = { runId: 'r1', conversationId: 'c1', threadUrl: null, createdAt: '2026-12-15T06:00:00Z', state: 'finished', text: null }
const failure: ScheduleResult = { ...finished, runId: 'r2', state: 'failed', text: 'The model is down.' }
const call: DashboardReminder = {
  id: 'm1', conversationId: 'c2', agent: null, body: 'Call Fabrikam about the renewal', cron: '',
  timezone: 'Europe/Madrid', nextSendAt: '2026-12-15T10:00:00Z',
}

function mount(isAdmin = true) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <Router><SchedulesPage isAdmin={isAdmin} /></Router>
    </QueryClientProvider>,
  )
}

async function open(name: string) {
  fireEvent.click(await screen.findByRole('button', { name: new RegExp(name) }))
  return screen.findByRole('dialog')
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
  vi.mocked(api.dashboardSchedules).mockResolvedValue({ rows: [digest, nightly], schedules: [news], reminders: [call] })
  vi.mocked(api.changeSchedule).mockResolvedValue({})
  vi.mocked(api.setScheduleEnabled).mockResolvedValue({ isEnabled: false })
  vi.mocked(api.changeReminder).mockResolvedValue({})
  vi.mocked(api.listWorkflows).mockResolvedValue({ workflows: [] })
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.resetAllMocks()
})

describe('SchedulesPage', () => {
  it('lists each schedule and reminder by the day of its next run, and the paused ones last', async () => {
    mount()

    await screen.findByRole('heading', { name: 'Today' })
    expect(screen.getAllByRole('heading', { level: 2 }).map((heading) => heading.textContent)).toEqual([
      'Today',
      'Tomorrow',
      'Paused',
    ])
    expect(screen.getAllByRole('button').map((button) => button.textContent)).toEqual([
      'New schedule',
      '09:00Daily DigestEvery day · Notes',
      '11:00Call Fabrikam about the renewalOnce · Reminder',
      '08:30Find news about the companies I call todayWeekdays · Sales researcher',
      '03:00NightlyEvery day · Notes',
    ])
  })

  it('names the schedules that failed today', async () => {
    const failed = { run: 'tick-1', status: 'ERROR', createdAt: '2026-12-15T06:00:00Z', startedAt: null, finishedAt: null, rows: null, earlierRun: null }
    vi.mocked(api.dashboardSchedules).mockResolvedValue({ rows: [{ ...digest, runs: [failed] }], schedules: [], reminders: [] })
    mount()

    expect(await screen.findByText('Daily Digest failed today.')).toBeTruthy()
    expect(screen.getByText('Failed today')).toBeTruthy()
  })

  it('names an agent schedule when the newest result of one of its items failed today, and not one whose runs finished', async () => {
    const listed = { ...news, forEach: [{ item: 'Contoso' }, { item: 'Fabrikam' }], results: [finished, failure] }
    const tool: DashboardAgentSchedule = { ...news, id: 's2', tool: 'list_work', task: null, arguments: { repository: 'acme/api' }, results: [finished] }
    vi.mocked(api.dashboardSchedules).mockResolvedValue({ rows: [], schedules: [listed, tool], reminders: [] })
    mount()

    expect(await screen.findByText('Find news about the companies I call today failed today.')).toBeTruthy()
    expect(screen.getByRole('button', { name: /Find news/ }).textContent).toContain('Failed today')
    expect(screen.getByRole('button', { name: /list_work/ }).textContent).not.toContain('Failed today')
  })

  it('names two schedules of one tool apart by the values of their calls', async () => {
    const tool: DashboardAgentSchedule = { ...news, tool: 'start_qa_echo', task: null, arguments: { repository: 'acme/api', options: ['open'] }, results: [failure] }
    const listed = { ...tool, id: 's2', arguments: {}, forEach: [{ repository: 'acme/web' }, { repository: 'acme/docs' }] }
    vi.mocked(api.dashboardSchedules).mockResolvedValue({ rows: [], schedules: [tool, listed], reminders: [] })
    mount()

    expect(await screen.findByText('start_qa_echo · acme/api, start_qa_echo · acme/web · acme/docs failed today.')).toBeTruthy()
  })

  it('gives the time of the newest result of an agent schedule, and says Failed when an item failed', async () => {
    const listed = { ...news, forEach: [{ item: 'Contoso' }, { item: 'Fabrikam' }], results: [{ ...failure, createdAt: '2026-12-14T06:00:00Z' }, finished] }
    vi.mocked(api.dashboardSchedules).mockResolvedValue({ rows: [], schedules: [listed], reminders: [] })
    mount()
    const dialog = await open('Find news')

    expect(within(dialog).getByText('Last run').closest('div')!.textContent).toBe('Last run1h agoFailed')
  })

  it('counts the rows of the last tick of a workflow on a record, and names each that it did not start', async () => {
    const tick = {
      run: 'tick-2', status: 'SUCCESS', createdAt: '2026-12-15T06:00:00Z', startedAt: null, finishedAt: null,
      rows: { started: [{ id: 1, key: 'acme/api' }], emptyNeeds: [{ id: 2, key: 'acme/web', needs: ['branch'] }], upToDate: [] },
      earlierRun: null,
    }
    vi.mocked(api.dashboardSchedules).mockResolvedValue({ rows: [{ ...digest, runs: [tick] }], schedules: [], reminders: [] })
    mount()
    const dialog = await open('Daily Digest')

    expect(within(dialog).getByText('Finished · 1 started, 1 not started')).toBeTruthy()
    expect(within(dialog).getByText('acme/web').closest('li')!.textContent).toBe('acme/web · empty: branch')
  })

  it('says why Druks skipped the last invocation of a workflow, and links to the earlier run', async () => {
    const tick = {
      run: 'tick-3', status: 'SUCCESS', createdAt: '2026-12-15T06:00:00Z', startedAt: null, finishedAt: null, rows: null,
      earlierRun: 'r7',
    }
    vi.mocked(api.dashboardSchedules).mockResolvedValue({ rows: [{ ...digest, runs: [tick] }], schedules: [], reminders: [] })
    mount()
    const dialog = await open('Daily Digest')

    expect(within(dialog).getByText('Skipped. An earlier run of the workflow has not finished.')).toBeTruthy()
    expect(within(dialog).getByRole('link', { name: 'Open the earlier run' }).getAttribute('href')).toBe('/runs/r7')
    expect(within(dialog).queryByText(/Finished/)).toBeNull()
  })

  it('changes the days of an agent schedule in its window', async () => {
    mount()
    await open('Find news')

    fireEvent.click(screen.getByRole('checkbox', { name: 'Friday' }))
    expect(screen.getByText('Changes when you save')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))

    await waitFor(() => expect(api.changeSchedule).toHaveBeenCalledWith('s1', {
      tool: 'chat_run_task', arguments: news.arguments, for_each: [], cron: '30 8 * * 1,2,3,4',
    }))
    expect(api.setScheduleEnabled).not.toHaveBeenCalled()
  })

  it('keeps a paused agent schedule paused when its time changes', async () => {
    vi.mocked(api.dashboardSchedules).mockResolvedValue({ rows: [], schedules: [{ ...news, isEnabled: false, nextRunAt: null }], reminders: [] })
    mount()
    await open('Find news')

    fireEvent.change(screen.getByRole('textbox', { name: 'Time' }), { target: { value: '09:00' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))

    await waitFor(() => expect(api.changeSchedule).toHaveBeenCalledWith('s1', { tool: 'chat_run_task', arguments: news.arguments, for_each: [], cron: '0 9 * * 1,2,3,4,5' }))
    expect(api.setScheduleEnabled).not.toHaveBeenCalled()
  })

  it('changes the calls of a tool and keeps the inputs that the table does not show', async () => {
    const tool: DashboardAgentSchedule = {
      ...news, tool: 'list_work', task: null, arguments: { repository: 'acme/api', options: ['open'] },
      fields: [{ name: 'repository', title: 'Repository', type: 'string', required: true }],
    }
    vi.mocked(api.dashboardSchedules).mockResolvedValue({ rows: [], schedules: [tool], reminders: [] })
    mount()
    const dialog = await open('list_work')
    expect(within(dialog).queryByRole('button', { name: 'Remove call 1' })).toBeNull()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Add another' }))
    fireEvent.change(within(dialog).getAllByLabelText('Repository')[1]!, { target: { value: 'acme/web' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(api.changeSchedule).toHaveBeenCalledWith('s1', {
      tool: 'list_work', arguments: { options: ['open'] }, for_each: [{ repository: 'acme/api' }, { repository: 'acme/web' }],
      cron: '30 8 * * 1,2,3,4,5',
    }))
  })

  it('moves a reminder that sends once to another day, and refuses a time that is not one', async () => {
    mount()
    await open('Call Fabrikam')

    fireEvent.change(screen.getByRole('textbox', { name: 'Time' }), { target: { value: '25:00' } })
    expect(screen.getByText('Write a time, such as 16:00')).toBeTruthy()
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Save changes' }).disabled).toBe(true)
    fireEvent.change(screen.getByRole('textbox', { name: 'Time' }), { target: { value: '11:00' } })
    fireEvent.change(screen.getByLabelText('Date'), { target: { value: '2026-12-20' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))

    await waitFor(() => expect(api.changeReminder).toHaveBeenCalledWith('m1', { sendAt: '2026-12-20T10:00:00.000Z' }))
  })

  it('says that Run now started a run, links to it, and keeps the button off for a moment', async () => {
    vi.mocked(api.runSchedule).mockResolvedValue({ run: 'r1' })
    mount()
    const dialog = await open('Daily Digest')

    fireEvent.click(within(dialog).getByRole('button', { name: 'Run now' }))

    expect((await within(dialog).findByRole('link', { name: 'Open the run' })).getAttribute('href')).toBe('/runs/r1')
    expect(within(dialog).getByRole('status').textContent).toContain('A run started.')
    const runNow = within(dialog).getByRole<HTMLButtonElement>('button', { name: 'Run now' })
    expect(runNow.disabled).toBe(true)
    fireEvent.click(runNow)
    expect(api.runSchedule).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(runNow.disabled).toBe(false), { timeout: 6000 })
  }, 10_000)

  it('says that Run now triggered the schedule, with no link, when it names no run', async () => {
    vi.mocked(api.runSchedule).mockResolvedValue({ run: null })
    mount()
    const dialog = await open('Daily Digest')

    fireEvent.click(within(dialog).getByRole('button', { name: 'Run now' }))

    expect((await within(dialog).findByRole('status')).textContent).toBe('The schedule was triggered.')
    expect(within(dialog).queryByRole('link', { name: 'Open the run' })).toBeNull()
  })

  it('writes a yearly schedule in words and keeps its expression under Technical details', async () => {
    const yearly = { ...digest, cron: '15 4 1 3 *' }
    vi.mocked(api.dashboardSchedules).mockResolvedValue({ rows: [yearly], schedules: [], reminders: [] })
    mount()
    const dialog = within(await open('Daily Digest'))
    expect(dialog.getByText('At 04:15, on day 1 of the month, only in March (Europe/Madrid)')).toBeTruthy()
    expect(dialog.getByLabelText('Cron').closest('details')!.open).toBe(false)
    expect(dialog.getByLabelText('Cron')).toHaveProperty('value', yearly.cron)
  })

  it('gives a member no change of the schedule of an app', async () => {
    mount(false)
    await open('Daily Digest')

    expect(screen.getByRole('button', { name: 'Run now' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Save changes' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Pause' })).toBeNull()
  })
})
