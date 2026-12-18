import type { QueryClient } from '@tanstack/react-query'

import { api } from '../api/client'
import type { AgentSchedule, DashboardAgentSchedule, ScheduleArguments, ScheduleCalls, ScheduleDetails, ScheduledRun } from '../api/types'
import { calendarDaysSince } from './format'

export type Entry = {
  key: string
  name: string
  source: string
  cron: string
  timezone: string
  nextAt: string | null
  isPaused: boolean
  runs: ScheduledRun[]
  schedule?: ScheduleDetails
  link?: [string, string, string, string]
  save?: (value: string) => Promise<unknown>
  pause?: (isPaused: boolean) => Promise<unknown>
  // ``run`` is null when the schedule starts its runs itself, so Run now names none.
  runNow?: () => Promise<{ run: string | null }>
  remove?: () => Promise<unknown>
}

export function scheduleEntry(schedule: DashboardAgentSchedule | AgentSchedule, canStop: boolean): Entry {
  return {
    key: `schedule:${schedule.id}`,
    name: schedule.task ?? schedule.tool,
    source: 'agent' in schedule ? schedule.agent ?? 'The Bot' : '',
    cron: schedule.cron,
    timezone: schedule.timezone,
    nextAt: schedule.nextRunAt,
    isPaused: !schedule.isEnabled,
    runs: 'runs' in schedule ? schedule.runs : [],
    schedule,
    link: schedule.conversationId ? ['', 'Open the chat', `/chat/${schedule.conversationId}`, ''] : undefined,
    pause: canStop ? (isPaused) => api.setScheduleEnabled(schedule.id, !isPaused) : undefined,
    remove: canStop ? () => api.stopSchedule(schedule.id) : undefined,
  }
}

export function reportPlace(schedule: ScheduleDetails) {
  return schedule.room ?? schedule.channel ?? 'Chat'
}

/** The arguments that every call shares, and the ones of each call that differ. */
export function splitCalls(calls: ScheduleArguments[]): ScheduleCalls {
  const [first = {}, ...others] = calls
  if (!others.length) return { arguments: first, for_each: [] }
  const isShared = ([name, value]: [string, unknown]) => others.every((call) => call[name] === value)
  const shared = Object.fromEntries(Object.entries(first).filter(isShared))
  return {
    arguments: shared,
    for_each: calls.map((call) => Object.fromEntries(Object.entries(call).filter(([name]) => !(name in shared)))),
  }
}

export function refreshSchedules(client: QueryClient) {
  return Promise.all([
    client.invalidateQueries({ queryKey: ['dashboard', 'schedules'] }),
    client.invalidateQueries({ queryKey: ['agentSchedules'] }),
    client.invalidateQueries({ queryKey: ['scheduleRuns'] }),
  ])
}

export function dayWords(at: string, timeZone: string): [string, string] {
  const ahead = -calendarDaysSince(new Date(at), timeZone)
  const weekday = new Intl.DateTimeFormat('en-GB', { timeZone, weekday: 'long' }).format(new Date(at))
  const date = new Intl.DateTimeFormat('en-GB', { timeZone, day: 'numeric', month: 'long' }).format(new Date(at))
  // A time that just passed waits for the next check of Druks, so it is still today.
  return ahead < 2 ? [ahead < 1 ? 'Today' : 'Tomorrow', `${weekday} ${date}`] : [weekday, date]
}
