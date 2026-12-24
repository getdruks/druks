import { useQuery } from '@tanstack/react-query'

import { api } from '../api/client'
import type { BrowserRecording } from '../api/types'
import { calendarDaysSince, clockTime } from './format'

export function useRecordings(filters: Parameters<typeof api.browserRecordings>[0]) {
  return useQuery({
    queryKey: ['browserRecordings', filters],
    queryFn: () => api.browserRecordings(filters),
    refetchInterval: 5_000,
    retry: false,
  })
}

export function recordingTitle({ title, conversationId, site }: BrowserRecording) {
  return title ?? (conversationId ? 'New conversation' : site ?? 'Browser')
}

export function playedTime(seconds: number) {
  return `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`
}

export function recordingDay(at: string, timeZone: string) {
  const day = new Date(at)
  const days = calendarDaysSince(day, timeZone)
  if (days === 0) return 'Today'
  if (days === 1) return 'Yesterday'
  return day.toLocaleDateString('en-GB', { timeZone, day: 'numeric', month: 'long' })
}

export function recordingTime(at: string, timeZone: string) {
  return `${recordingDay(at, timeZone)} at ${clockTime(at, timeZone)}`
}
