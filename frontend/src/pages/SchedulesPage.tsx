import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { CalendarDays, CircleX, Plus, Repeat, X } from 'lucide-react'
import { Link } from 'wouter'

import { api } from '../api/client'
import type { DashboardSchedules, ScheduledRun } from '../api/types'
import { appHome, appLabel } from '../apps/registry'
import { Button, TextInput } from '../components/Control'
import { Page } from '../components/Page'
import { PageHeading } from '../components/PageHeading'
import { workflowLabel } from '../lib/workflows'
import { readCron, repeatWords, writeCron } from '../lib/cron'
import { calendarDaysSince, clockTime, relTimeFromIso, zonedInput, zonedToUtc } from '../lib/format'
import { RUN_LABELS } from '../lib/states'
import '../agents.css'
import '../workflows.css'

const POLL = { refetchInterval: 30_000, refetchOnWindowFocus: true, retry: false } as const
// The days from Monday, each with its number in a cron.
const WEEK = [[1, 'Monday'], [2, 'Tuesday'], [3, 'Wednesday'], [4, 'Thursday'], [5, 'Friday'], [6, 'Saturday'], [0, 'Sunday']] as const
const TIME = /^([01]\d|2[0-3]):[0-5]\d$/
// A date input can hold a year of more than four digits, which no Date reads.
const DATE = /^\d{4}-\d{2}-\d{2}$/

/** One thing that runs at a set time: a schedule of an app or of a Workflow file, a schedule
 * of the person with an agent, or a reminder of the person. A reminder that sends once has
 * no cron, and its save takes the time instead. A change that the person cannot make has no
 * function, and a workflow with no page for the person has no link. */
type Entry = {
  key: string
  name: string
  source: string
  cron: string
  timezone: string
  nextAt: string | null
  isPaused: boolean
  runs: ScheduledRun[]
  link?: [string, string, string, string]
  save?: (value: string) => Promise<unknown>
  pause?: (isPaused: boolean) => Promise<unknown>
  runNow?: () => Promise<unknown>
  remove?: () => Promise<unknown>
}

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
    ...data.schedules.map((schedule) => ({
      key: `schedule:${schedule.id}`,
      name: String(schedule.arguments.task ?? '') || workflowLabel(schedule.tool),
      source: schedule.agent || 'The Bot',
      cron: schedule.cron,
      timezone: schedule.timezone,
      nextAt: schedule.nextRunAt,
      isPaused: !schedule.isEnabled,
      runs: schedule.runs,
      link: ['', 'Open the chat', `/chat/${schedule.conversationId}`, ''] as Entry['link'],
      save: async (cron: string) => {
        await api.changeSchedule(schedule.id, { tool: schedule.tool, arguments: schedule.arguments, cron })
        // A change makes DBOS run the schedule again, so a paused one is paused once more.
        if (!schedule.isEnabled) await api.setScheduleEnabled(schedule.id, false)
      },
      pause: (isPaused: boolean) => api.setScheduleEnabled(schedule.id, !isPaused),
      remove: () => api.stopSchedule(schedule.id),
    })),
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

/** Each thing that runs at a set time, by the day of its next run. A schedule that runs
 * every few minutes runs all day, and a paused one has no next run. */
export function SchedulesPage({ isAdmin }: { isAdmin: boolean }) {
  const schedules = useQuery({ queryKey: ['dashboard', 'schedules'], queryFn: api.dashboardSchedules, ...POLL })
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
  const failed = entries.filter(({ runs: [last], timezone }) => last && isFailedRun(last) && calendarDaysSince(new Date(last.createdAt), timezone) === 0)
  const opened = entries.find((entry) => entry.key === open)
  return (
    <Page inset header={
      <PageHeading
        className="agents-heading"
        title="Schedules"
        description={failed.length
          ? `${failed.map((entry) => entry.name).join(', ')} failed today.`
          : 'Each workflow, agent and reminder that runs at a set time, by the day of its next run.'}
        icon={<CalendarDays aria-hidden="true" />}
        actions={<Link className="druks-button druks-button--primary druks-button--compact" href="/chat"><Plus size={16} aria-hidden="true" />New schedule</Link>}
      />
    }>
      {schedules.isPending && <p role="status">Loading schedules…</p>}
      {schedules.isError && <p role="alert">Could not load the schedules. <Button onClick={() => void schedules.refetch()}>Try again</Button></p>}
      {schedules.isSuccess && !entries.length && (
        <div className="druks-empty-state agents-empty">
          <span className="druks-avatar druks-avatar--large" aria-hidden="true"><CalendarDays size={26} /></span>
          <h2>Nothing runs at a set time yet</h2>
          <p>Ask an agent in Chat to do a task every morning, or to remind you of something.</p>
          <Link className="druks-button druks-button--primary" href="/chat">Open Chat</Link>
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
                          <small>{entry.cron ? repeatWords(entry.cron) : 'Once'} · {entry.source}{failed.includes(entry) && <> · <b>Failed today</b></>}</small>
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
      {opened && <ScheduleWindow key={opened.key} entry={opened} onClose={() => setOpen('')} />}
    </Page>
  )
}

/** One schedule, as the alarm of a phone: the time and the days, or the minutes between two
 * runs, or the time and the date of a reminder that sends once. Each other cron is text. */
function ScheduleWindow({ entry, onClose }: { entry: Entry; onClose: () => void }) {
  const queryClient = useQueryClient()
  const dialog = useRef<HTMLDialogElement>(null)
  const parts = readCron(entry.cron)
  const [time, setTime] = useState(parts && 'time' in parts ? parts.time : entry.nextAt ? clockTime(entry.nextAt, entry.timezone) : '')
  const [days, setDays] = useState(parts && 'days' in parts ? parts.days : [])
  const [minutes, setMinutes] = useState(parts && 'minutes' in parts ? String(parts.minutes) : '')
  const [date, setDate] = useState(entry.nextAt ? zonedInput(entry.nextAt, entry.timezone).slice(0, 10) : '')
  const [cron, setCron] = useState(entry.cron)
  const [isEdited, setIsEdited] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [before, who, href, after] = entry.link ?? ['', '', '', '']
  const isOnce = !entry.cron
  const isDays = parts && 'days' in parts
  const isMinutes = parts && 'minutes' in parts
  const problem = (isOnce || isDays) && !TIME.test(time) ? 'Write a time, such as 16:00'
    : isDays && !days.some(Boolean) ? 'Choose a day'
      : isMinutes && !(Number(minutes) >= 1 && Number(minutes) <= 59 && Number.isInteger(Number(minutes))) ? 'Write a number of minutes from 1 to 59'
        : isOnce && !DATE.test(date) ? 'Choose a date' : ''
  // A wrong time has no instant, so there is no change until the problem is fixed.
  const changed = problem ? '' : isOnce ? zonedToUtc(`${date}T${time}`, entry.timezone)
    : isDays ? writeCron({ time, days }) : isMinutes ? writeCron({ minutes: Number(minutes) }) : cron
  const last = entry.runs[0]

  useEffect(() => { dialog.current!.showModal() }, [])

  async function act(action: () => Promise<unknown>) {
    setBusy(true)
    setError('')
    try {
      await action()
      // The schedule of an app is one of its settings.
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['dashboard', 'schedules'] }),
        queryClient.invalidateQueries({ queryKey: ['appSettings'] }),
      ])
      onClose()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      setBusy(false)
    }
  }

  return (
    <dialog ref={dialog} className="druks-dialog agents-dialog agents-dialog--small wf-alarm" aria-labelledby="alarm" onClose={onClose}>
      <header className="agents-dialog-head">
        <div><h2 id="alarm">{entry.name}</h2>{href && <p>{before}<Link className="druks-action-link" href={href}>{who}</Link>{after}</p>}</div>
        <Button variant="quiet" size="compact" iconOnly aria-label="Close" title="Close" onClick={onClose}><X size={16} aria-hidden="true" /></Button>
      </header>
      <div className="agents-dialog-body">
        <fieldset className="wf-alarm-fields" disabled={!entry.save || busy} onChange={() => setIsEdited(true)}>
          {(isDays || isOnce) && (
            <div className="wf-alarm-time">
              <input type="text" inputMode="numeric" aria-label="Time" value={time} onChange={(event) => setTime(event.target.value)} />
              {isOnce && <input className="wf-alarm-date" type="date" aria-label="Date" value={date} onChange={(event) => setDate(event.target.value)} />}
              {isDays && (
                <fieldset>
                  <legend className="wf-hidden">Days</legend>
                  {WEEK.map(([day, name]) => (
                    <label key={day}>
                      <input type="checkbox" aria-label={name} checked={days[day]} onChange={() => setDays(days.map((isOn, index) => (index === day ? !isOn : isOn)))} />
                      <span aria-hidden="true">{name[0]}</span>
                    </label>
                  ))}
                </fieldset>
              )}
            </div>
          )}
          {isMinutes && <label className="wf-alarm-time wf-alarm-every">Every <input type="text" inputMode="numeric" value={minutes} onChange={(event) => setMinutes(event.target.value)} /> minutes</label>}
          {!parts && !isOnce && <TextInput aria-label="Cron" value={cron} onChange={(event) => setCron(event.target.value)} />}
        </fieldset>
        <dl>
          <div><dt>Next run</dt><dd>{problem ? <b>{problem}</b> : isEdited ? 'Changes when you save' : entry.nextAt ? nextWords(entry.nextAt, entry.timezone) : 'None'}</dd></div>
          <div><dt>Timezone</dt><dd>{entry.timezone}</dd></div>
          {last && (
            <div><dt>Last run</dt><dd>
              {relTimeFromIso(last.createdAt)}
              {/* Only a record with a repository has unchanged rows, so a count of none says nothing. */}
              <p>{isFailedRun(last) && <b>Failed. </b>}{RUN_LABELS[last.status] ?? last.status}{last.rows && ` · ${last.rows.started.length} started, ${last.rows.emptyNeeds.length} not started${last.rows.upToDate.length ? `, ${last.rows.upToDate.length} unchanged` : ''}`}</p>
              {last.rows?.emptyNeeds.length ? <ul>{last.rows.emptyNeeds.map((row) => <li key={row.id}><code>{row.key}</code> · empty: {row.needs.join(', ')}</li>)}</ul> : null}
            </dd></div>
          )}
        </dl>
        {error && <p className="mcp-error" role="alert"><CircleX size={16} aria-hidden="true" /> {error}</p>}
      </div>
      <footer className="agents-dialog-foot">
        <div>
          {entry.runNow && <Button variant="quiet" size="compact" disabled={busy} onClick={() => void act(entry.runNow!)}>Run now</Button>}
          {entry.pause && <Button variant="quiet" size="compact" disabled={busy} onClick={() => void act(() => entry.pause!(!entry.isPaused))}>{entry.isPaused ? 'Resume' : 'Pause'}</Button>}
          {entry.remove && <Button variant="quiet" size="compact" disabled={busy} onClick={() => void act(entry.remove!)}>Delete</Button>}
        </div>
        {entry.save && <Button variant="primary" size="compact" disabled={busy || Boolean(problem)} onClick={() => void act(() => entry.save!(changed))}>Save</Button>}
      </footer>
    </dialog>
  )
}

// The heading of a day of the agenda, and the date under it: "Today" and "Monday 14 December",
// or "Monday" and "21 December".
function dayWords(at: string, timeZone: string): [string, string] {
  const ahead = -calendarDaysSince(new Date(at), timeZone)
  const weekday = new Intl.DateTimeFormat('en-GB', { timeZone, weekday: 'long' }).format(new Date(at))
  const date = new Intl.DateTimeFormat('en-GB', { timeZone, day: 'numeric', month: 'long' }).format(new Date(at))
  // A time that just passed waits for the next check of Druks, so it is still today.
  return ahead < 2 ? [ahead < 1 ? 'Today' : 'Tomorrow', `${weekday} ${date}`] : [weekday, date]
}

function nextWords(at: string, timeZone: string): string {
  const [title, date] = dayWords(at, timeZone)
  return `${title === 'Today' || title === 'Tomorrow' ? title : `${title} ${date}`} at ${clockTime(at, timeZone)}`
}
