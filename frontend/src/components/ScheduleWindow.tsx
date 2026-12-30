import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { CircleX, Plus, X } from 'lucide-react'
import { Link } from 'wouter'

import { api } from '../api/client'
import type { RunState, ScheduleArguments, ScheduleCalls } from '../api/types'
import { cronWords, readCron, writeCron } from '../lib/cron'
import { clockTime, relTimeFromIso, zonedInput, zonedToUtc } from '../lib/format'
import { useTimezone } from '../lib/preferences'
import { dayWords, isFailedResult, refreshSchedules, reportPlace, splitCalls, type Entry } from '../lib/schedules'
import { RUN_LABELS } from '../lib/states'
import { LOOKS } from '../lib/workflows'
import { Button, Select, TextInput } from './Control'
import '../agents.css'
import '../workflows.css'

const WEEK = [[1, 'Monday'], [2, 'Tuesday'], [3, 'Wednesday'], [4, 'Thursday'], [5, 'Friday'], [6, 'Saturday'], [0, 'Sunday']] as const
const TIME = /^([01]\d|2[0-3]):[0-5]\d$/
// A date input can hold a year of more than four digits, which no Date reads.
const DATE = /^\d{4}-\d{2}-\d{2}$/
// Run now stays off for a moment after it starts a run, so a second click does not start another.
const RUN_NOW_PAUSE_MS = 5000

export function ScheduleWindow({ entry: saved, agentId, onClose }: {
  entry?: Entry
  agentId?: string
  onClose: () => void
}) {
  const timezone = useTimezone()
  const entry: Entry = saved ?? {
    key: 'new', name: 'New schedule', source: '', cron: '0 15 * * 5', timezone, nextAt: null, isPaused: false, runs: [],
  }
  const schedule = entry.schedule
  const isTask = !saved || Boolean(schedule?.task && !schedule.forEach.some((item) => 'task' in item))
  const canEdit = !saved || Boolean(entry.save || schedule?.arguments)
  const agents = useQuery({ queryKey: ['agents'], queryFn: api.agents, enabled: !saved && !agentId })
  const rooms = useQuery({ queryKey: ['scheduleRooms'], queryFn: api.scheduleRooms, enabled: !saved })
  const [selectedAgent, setSelectedAgent] = useState(agentId)
  const agent = selectedAgent ?? agents.data?.[0]?.id
  const [task, setTask] = useState(schedule?.task ?? '')
  const [items, setItems] = useState(() => schedule?.forEach.length
    ? schedule.forEach.map(({ item }) => String(item ?? ''))
    : schedule?.arguments?.item ? [String(schedule.arguments.item)] : [])
  const [draft, setDraft] = useState('')
  const [room, setRoom] = useState('')
  const [calls, setCalls] = useState<ScheduleArguments[]>(() => schedule?.forEach.length
    ? schedule.forEach.map((item) => ({ ...schedule.arguments, ...item }))
    : [{ ...schedule?.arguments }])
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
  const [triggered, setTriggered] = useState<{ run: string | null }>()
  const [isRunNowPaused, setIsRunNowPaused] = useState(false)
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
  const results = (schedule?.results ?? []).filter((result) => result !== null)
    .sort((first, second) => Date.parse(second.createdAt) - Date.parse(first.createdAt))
  const newest = results[0]

  useEffect(() => { dialog.current!.showModal() }, [])

  useEffect(() => {
    if (!isRunNowPaused) return
    const timer = setTimeout(() => setIsRunNowPaused(false), RUN_NOW_PAUSE_MS)
    return () => clearTimeout(timer)
  }, [isRunNowPaused])

  function addItems(text: string) {
    setItems([...items, ...text.split(/[,\r\n]/).map((part) => part.trim()).filter(Boolean)])
    setDraft('')
  }

  function changeField(index: number, name: string, value: string | number | boolean) {
    const call: ScheduleArguments = { ...calls[index], [name]: value }
    if (value === '') delete call[name]
    setCalls(calls.map((other, position) => position === index ? call : other))
  }

  const hasInvalidCall = !isTask && schedule?.fields.some((field) => calls.some((call) => {
    const value = call[field.name]
    if (value == null || value === '') return field.required
    return field.type === 'integer' && !Number.isInteger(value)
  }))
  const disabled = busy || Boolean(problem || hasInvalidCall) || (isTask && !task.trim()) || (!saved && !agent)

  function save() {
    const list = draft.trim() ? [...items, draft.trim()] : items
    if (!saved) {
      return api.createAgentSchedule(agent!, { task: task.trim(), for_each: list, cron: changed, room: room || null })
    }
    if (!schedule) return entry.save!(changed)
    return api.changeSchedule(schedule.id, {
      tool: schedule.tool, cron: changed, ...(isTask ? taskCalls(list) : splitCalls(calls)),
    })
  }

  function taskCalls(list: string[]): ScheduleCalls {
    const { item: only, ...shared } = { ...schedule?.arguments, task: task.trim() } as ScheduleArguments
    // The runs of a schedule with no list stay with its one call.
    if (list.length === 1 && list[0] === only) return { arguments: { ...shared, item: only }, for_each: [] }
    return { arguments: shared, for_each: list.map((item) => ({ item })) }
  }

  async function act(action: () => Promise<unknown>, close = true) {
    setBusy(true)
    setError('')
    try {
      await action()
      await refreshSchedules(queryClient)
      if (!saved) {
        await Promise.all([
          queryClient.invalidateQueries({ queryKey: ['agentConversations'] }),
          queryClient.invalidateQueries({ queryKey: ['chat', 'conversations'] }),
        ])
      }
      if (entry.save) await queryClient.invalidateQueries({ queryKey: ['appSettings'] })
      if (close) onClose()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      setBusy(false)
    }
  }

  async function runNow() {
    setTriggered(await entry.runNow!())
    setIsRunNowPaused(true)
  }

  const now = zonedInput(new Date().toISOString(), timezone)
  const today = new Date(`${now.slice(0, 10)}T00:00Z`).getUTCDay()
  const nextDay = Array.from({ length: 8 }, (_, offset) => (today + offset) % 7)
    .find((day, offset) => days[day] && (offset > 0 || time > now.slice(11)))
  const weekday = WEEK.find(([number]) => number === nextDay)?.[1]

  return (
    <dialog ref={dialog} data-small className="dui-dialog wf-alarm" aria-labelledby="alarm" onClose={onClose}>
      <header className="dui-dialog-head">
        <div><h2 className="dui-dialog-title" id="alarm">{saved && canEdit ? 'Change the time' : entry.name}</h2>
          {saved && canEdit && <p className="dim">{entry.name}</p>}{href && <p>{before}<Link className="druks-action-link" href={href}>{who}</Link>{after}</p>}</div>
        <Button variant="quiet" size="compact" iconOnly aria-label="Close" title="Close" onClick={onClose}><X size={16} aria-hidden="true" /></Button>
      </header>
      <div className="dui-dialog-body">
        {!saved && !agentId && <>
          {agents.isPending && <p role="status">Loading agents…</p>}
          {agents.isError && <p role="alert">Could not load agents. <Button onClick={() => void agents.refetch()}>Try again</Button></p>}
          {agents.isSuccess && (agents.data.length ? <label className="wf-alarm-field">Agent
            <Select value={agent} disabled={busy} onChange={(event) => setSelectedAgent(event.target.value)}>
              {agents.data.map((choice) => <option key={choice.id} value={choice.id}>{choice.name}</option>)}
            </Select>
          </label> : <Link className="druks-action-link" href="/agents/new">New agent</Link>)}
        </>}
        {isTask && canEdit && <>
          <label className="wf-alarm-field">What should it do?
            <textarea rows={2} value={task} disabled={busy} onChange={(event) => setTask(event.target.value)} />
          </label>
          <div className="wf-alarm-field">
            <label htmlFor="schedule-items">Run it once for each (optional)</label>
            <div className="wf-alarm-chips">
              {items.map((item, index) => <span key={index}>{item}
                <button type="button" aria-label={`Remove ${item}`} disabled={busy} onClick={() => setItems(items.filter((_, position) => index !== position))}><X size={12} aria-hidden="true" /></button>
              </span>)}
              <input id="schedule-items" placeholder="Add…" value={draft} disabled={busy}
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={(event) => {
                  if (event.nativeEvent.isComposing) return
                  if (event.key === 'Enter' || event.key === ',') {
                    event.preventDefault()
                    addItems(draft)
                  } else if (event.key === 'Backspace' && !draft) setItems(items.slice(0, -1))
                }}
                onPaste={(event) => {
                  const text = event.clipboardData.getData('text')
                  if (/[,\r\n]/.test(text)) {
                    event.preventDefault()
                    addItems(draft + text)
                  }
                }}
              />
            </div>
          </div>
        </>}
        {schedule && !isTask && schedule.fields.length > 0 && <div className="wf-alarm-calls">
          <table>
            <thead><tr>{schedule.fields.map((field) => <th key={field.name}>{field.title}{field.required && ' *'}</th>)}<th /></tr></thead>
            <tbody>{calls.map((call, index) => <tr key={index}>
              {schedule.fields.map(({ name, title, type, required }) => <td key={name}>
                {type === 'boolean' ?
                  <Select compact aria-label={title} value={String(call[name] ?? '')} disabled={busy} required={required}
                    onChange={(event) => changeField(index, name, event.target.value === '' ? '' : event.target.value === 'true')}>
                    <option value="">—</option><option value="true">Yes</option><option value="false">No</option>
                  </Select>
                  : <TextInput aria-label={title} type={type === 'string' ? 'text' : 'number'} step={type === 'integer' ? 1 : 'any'}
                    value={String(call[name] ?? '')} required={required} disabled={busy}
                    onChange={(event) => changeField(index, name, type === 'string' || !event.target.value ? event.target.value : event.target.valueAsNumber)} />}
              </td>)}
              <td>{calls.length > 1 && <Button variant="quiet" size="compact" iconOnly aria-label={`Remove call ${index + 1}`} disabled={busy}
                onClick={() => setCalls(calls.filter((_, position) => position !== index))}><X size={16} aria-hidden="true" /></Button>}</td>
            </tr>)}</tbody>
          </table>
          <Button size="compact" variant="quiet" disabled={busy} onClick={() => setCalls([...calls, { ...schedule.arguments }])}><Plus size={16} aria-hidden="true" />Add another</Button>
        </div>}
        {!canEdit && entry.cron ? <p>{cronWords(entry.cron, entry.timezone)}</p> :
        <fieldset className="wf-alarm-fields" disabled={!canEdit || busy} onChange={() => setIsEdited(true)}>
          <legend className="dui-field-label">When it starts</legend>
          {(isDays || isOnce) && (
            <div className="wf-alarm-time">
              {isDays && <span>at</span>}
              <input className="dui-input" type="text" aria-label="Time" value={time} onChange={(event) => setTime(event.target.value)} />
              {isOnce && <input className="dui-input wf-alarm-date" type="date" aria-label="Date" value={date} onChange={(event) => setDate(event.target.value)} />}
              {isDays && (
                <fieldset>
                  <legend className="wf-hidden">Days</legend>
                  {WEEK.map(([day, name]) => (
                    <label key={day}>
                      <input type="checkbox" aria-label={name} checked={days[day]} onChange={() => setDays(days.map((isOn, index) => (index === day ? !isOn : isOn)))} />
                      <span aria-hidden="true">{name.slice(0, 3)}</span>
                    </label>
                  ))}
                </fieldset>
              )}
            </div>
          )}
          {isMinutes && <label className="wf-alarm-time wf-alarm-every">Every <input className="dui-input" type="text" inputMode="numeric" value={minutes} onChange={(event) => setMinutes(event.target.value)} /> minutes</label>}
          {!parts && !isOnce && <>
            <p>{cronWords(entry.cron, entry.timezone)}</p>
            <details><summary>Technical details</summary>
              <TextInput aria-label="Cron" value={cron} onChange={(event) => setCron(event.target.value)} />
            </details>
          </>}
        </fieldset>}
        {!saved && Boolean(rooms.data?.length) && <label className="wf-alarm-field">Report in
          <Select value={room} disabled={busy} onChange={(event) => setRoom(event.target.value)}>
            <option value="">Chat</option>
            {rooms.data?.map((channel) => <option key={channel.id} value={channel.id}>#{channel.name}</option>)}
          </Select>
        </label>}
        {!saved && rooms.isError && <p role="alert">Could not load the channels. <Button onClick={() => void rooms.refetch()}>Try again</Button></p>}
        {saved && <dl>
          {schedule && <div><dt>Report in</dt><dd>{reportPlace(schedule)}</dd></div>}
          <div><dt>Next run</dt><dd>{problem ? <b>{problem}</b> : isEdited ? 'Changes when you save' : entry.nextAt ? nextWords(entry.nextAt, entry.timezone) : 'None'}</dd></div>
          <div><dt>Timezone</dt><dd>{entry.timezone}</dd></div>
          {last && (
            <div><dt>Last run</dt><dd>
              {relTimeFromIso(last.createdAt)}
              {last.earlierRun
                ? <p>Skipped. An earlier run of the workflow has not finished. <Link className="druks-action-link" href={`/runs/${last.earlierRun}`}>Open the earlier run</Link></p>
                // Only a record with a repository has unchanged rows, so a count of none says nothing.
                : <p>{RUN_LABELS[last.status] === 'Failed' ? <b>Failed</b> : RUN_LABELS[last.status] ?? last.status}{last.rows && ` · ${last.rows.started.length} started, ${last.rows.emptyNeeds.length} not started${last.rows.upToDate.length ? `, ${last.rows.upToDate.length} unchanged` : ''}`}</p>}
              {last.rows?.emptyNeeds.length ? <ul>{last.rows.emptyNeeds.map((row) => <li key={row.id}><code>{row.key}</code> · empty: {row.needs.join(', ')}</li>)}</ul> : null}
            </dd></div>
          )}
          {newest && (
            <div><dt>Last run</dt><dd>
              {relTimeFromIso(newest.createdAt)}
              <p>{results.some(isFailedResult) ? <b>Failed</b> : LOOKS[newest.state as RunState][2]}</p>
            </dd></div>
          )}
        </dl>}
        {triggered && <p role="status">{triggered.run
          ? <>A run started. <Link className="druks-action-link" href={`/runs/${triggered.run}`}>Open the run</Link></>
          : 'The schedule was triggered.'}</p>}
        {error && <p className="mcp-error" role="alert"><CircleX size={16} aria-hidden="true" /> {error}</p>}
      </div>
      <footer className="dui-form-submit">
        {!saved ? <span>{problem || `First run ${weekday} at ${time}`}</span> : <div>
          {entry.runNow && canEdit && <Button variant="quiet" size="compact" disabled={busy || isRunNowPaused} onClick={() => void act(runNow, false)}>Run now</Button>}
          {entry.pause && <Button variant="quiet" size="compact" disabled={busy} onClick={() => void act(() => entry.pause!(!entry.isPaused))}>{entry.isPaused ? 'Resume' : 'Pause'}</Button>}
          {entry.remove && <Button variant="quiet" size="compact" disabled={busy} onClick={() => void act(entry.remove!)}>Delete</Button>}
        </div>}
        <Button variant="quiet" disabled={busy} onClick={onClose}>{canEdit ? 'Cancel' : 'Close'}</Button>
        {!canEdit && entry.runNow && <Button variant="primary" disabled={busy || isRunNowPaused} onClick={() => void act(runNow, false)}>Run now</Button>}
        {canEdit && <Button variant="primary" disabled={disabled} onClick={() => void act(save)}>{saved ? 'Save changes' : 'Save'}</Button>}
      </footer>
    </dialog>
  )
}

function nextWords(at: string, timeZone: string): string {
  const [title, date] = dayWords(at, timeZone)
  return `${title === 'Today' || title === 'Tomorrow' ? title : `${title} ${date}`} at ${clockTime(at, timeZone)}`
}
