import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { CalendarDays, Plus, Repeat } from 'lucide-react'

import { api } from '../api/client'
import type { DashboardSchedules, ScheduledRun } from '../api/types'
import { appHome, appLabel } from '../apps/registry'
import { Button } from '../components/Control'
import { Page } from '../components/Page'
import { PageHeading } from '../components/PageHeading'
import { ScheduleWindow } from '../components/ScheduleWindow'
import { dayWords, isFailedResult, scheduleEntry, type Entry } from '../lib/schedules'
import { workflowLabel } from '../lib/workflows'
import { readCron, repeatWords } from '../lib/cron'
import { dashboardPoll } from '../lib/dashboard'
import { calendarDaysSince, clockTime, zonedInput } from '../lib/format'
import { RUN_LABELS } from '../lib/states'
import '../agents.css'
import '../workflows.css'

function listEntries(data: DashboardSchedules, isAdmin: boolean, pages: Set<string>): Entry[] {
  return [
    ...data.rows.map((row) => ({
      key: `app:${row.kind}`,
      // The kind of the workflow of a Workflow file is the name of its file.
      name: row.app ? appLabel(row.kind.split('.').at(-1)!) : workflowLabel(row.kind),
      source: row.app ? appLabel(row.app) : 'Workflow',
      cron: row.cron ?? row.defaultCron,
      timezone: row.timezone,
      nextAt: row.nextRunAt,
      isPaused: !row.enabled,
      runs: row.runs,
      link: (row.app ? ['Part of the app ', appLabel(row.app), appHome(row.app), '.']
        : pages.has(row.kind) ? ['', 'Open the workflow', `/workflows/${row.kind}`, ''] : undefined) as Entry['link'],
      save: isAdmin ? (cron: string) => api.updateAppSettings({ workflowSettings: { [row.kind]: { schedule: cron } } }) : undefined,
      pause: isAdmin ? (isPaused: boolean) => api.updateAppSettings({ workflowSettings: { [row.kind]: { schedule_enabled: !isPaused } } }) : undefined,
      runNow: () => api.runSchedule(row.kind),
    })),
    ...data.schedules.map((schedule) => scheduleEntry(schedule, true)),
    ...data.reminders.map((reminder) => ({
      key: `reminder:${reminder.id}`,
      name: reminder.body,
      source: 'Reminder',
      cron: reminder.cron,
      timezone: reminder.timezone,
      nextAt: reminder.nextSendAt,
      isPaused: false,
      runs: [],
      link: ['', 'Open the chat', `/chat/${reminder.conversationId}`, ''] as Entry['link'],
      save: (value: string) => api.changeReminder(reminder.id, reminder.cron ? { cron: value } : { sendAt: value }),
      remove: () => api.deleteReminder(reminder.id),
    })),
  ]
}

const isFailedRun = (run: ScheduledRun) => RUN_LABELS[run.status] === 'Failed'
const isToday = (at: string, timezone: string) => calendarDaysSince(new Date(at), timezone) === 0

/** Each thing that runs at a set time, by the day of its next run. A schedule that runs
 * every few minutes runs all day, and a paused one has no next run. */
export function SchedulesPage({ isAdmin }: { isAdmin: boolean }) {
  const schedules = useQuery({ queryKey: ['dashboard', 'schedules'], queryFn: api.dashboardSchedules, ...dashboardPoll })
  // Only a workflow of this list has a page for the person.
  const listed = useQuery({ queryKey: ['page', '', 'workflows'], queryFn: api.listWorkflows })
  const [open, setOpen] = useState('')
  const entries = schedules.data ? listEntries(schedules.data, isAdmin, new Set(listed.data?.workflows.map((row) => row.manifest.name))) : []
  const sections = new Map<string, { key: string, title: string, date: string, rows: Entry[] }>()
  const nextAt = (entry: Entry) => (entry.nextAt ? Date.parse(entry.nextAt) : Number.MAX_SAFE_INTEGER)
  for (const entry of [...entries].sort((first, second) => nextAt(first) - nextAt(second))) {
    const parts = readCron(entry.cron)
    const [title, date] = entry.isPaused ? ['Paused', '']
      : !entry.nextAt ? ['No next run', '']
        : parts && 'minutes' in parts ? ['All day', ''] : dayWords(entry.nextAt, entry.timezone)
    const key = date ? zonedInput(entry.nextAt!, entry.timezone).slice(0, 10) : title
    sections.set(key, { key, title, date, rows: [...(sections.get(key)?.rows ?? []), entry] })
  }
  // The days come first, in order, and then the schedules that have no day.
  const LAST = ['All day', 'No next run', 'Paused']
  const ordered = [...sections.values()].sort((first, second) => LAST.indexOf(first.title) - LAST.indexOf(second.title))
  const failed = entries.filter(({ runs: [last], schedule, timezone }) => schedule
    ? schedule.results.some((result) => result && isFailedResult(result) && isToday(result.createdAt, timezone))
    : last && isFailedRun(last) && isToday(last.createdAt, timezone))
  const opened = entries.find((entry) => entry.key === open)
  const create = <Button variant="primary" size="compact" onClick={() => setOpen('new')}><Plus size={16} aria-hidden="true" />New schedule</Button>
  return (
    <Page inset header={
      <PageHeading
        className="agents-heading"
        title="Schedules"
        description={failed.length
          ? `${failed.map((entry) => entry.name).join(', ')} failed today.`
          : 'Each workflow, agent and reminder that runs at a set time, by the day of its next run.'}
        icon={<CalendarDays aria-hidden="true" />}
        actions={create}
      />
    }>
      {schedules.isPending && <p role="status">Loading schedules…</p>}
      {schedules.isError && <p role="alert">Could not load the schedules. <Button onClick={() => void schedules.refetch()}>Try again</Button></p>}
      {schedules.isSuccess && !entries.length && (
        <div className="druks-empty-state agents-empty">
          <span className="druks-avatar druks-avatar--large" aria-hidden="true"><CalendarDays size={26} /></span>
          <h2>Nothing runs at a set time yet</h2>
          <p>Schedule a task with an agent. For a reminder, ask in Chat.</p>
          {create}
        </div>
      )}
      {entries.length > 0 && (
        <div className="wf-agenda">
          {ordered.map(({ key, title, date, rows }) => (
            <section key={key} data-paused={title === 'Paused' || undefined}>
              <header><h2>{title}</h2>{date && <p>{date}</p>}</header>
              <ul>
                {rows.map((entry) => {
                  const parts = readCron(entry.cron)
                  const time = parts && 'time' in parts ? parts.time : entry.nextAt && !entry.cron ? clockTime(entry.nextAt, entry.timezone) : ''
                  return (
                    <li key={entry.key}>
                      <button type="button" onClick={() => setOpen(entry.key)}>
                        <span className="wf-at-time">{time || <Repeat size={18} aria-hidden="true" />}</span>
                        <span>
                          <strong>{entry.name}</strong>
                          <small>{entry.cron ? repeatWords(entry.cron) : 'Once'} · {entry.source}{entry.schedule?.forEach.length ? ` · for ${entry.schedule.forEach.length}` : null}{failed.includes(entry) && <> · <b>Failed today</b></>}</small>
                        </span>
                      </button>
                    </li>
                  )
                })}
              </ul>
            </section>
          ))}
        </div>
      )}
      {(opened || open === 'new') && <ScheduleWindow key={open} entry={opened} onClose={() => setOpen('')} />}
    </Page>
  )
}
