import { useEffect, useState } from 'react'

import { calendarDaysSince, relativeTimeInWords, secondsSince, timeAway } from '../lib/format'
import { useTimezone } from '../lib/preferences'

interface RelTimeProps {
  iso: string | null | undefined
  fallback?: string
  intervalMs?: number
  calendarDays?: boolean
  isInWords?: boolean
}

export function RelTime({
  iso,
  fallback = '—',
  intervalMs = 30_000,
  calendarDays = false,
  isInWords,
}: RelTimeProps) {
  const timezone = useTimezone()
  const [, setTick] = useState(0)
  useEffect(() => {
    if (!iso) return
    const id = window.setInterval(() => setTick((n) => n + 1), intervalMs)
    return () => window.clearInterval(id)
  }, [iso, intervalMs])

  if (!iso) return <>{fallback}</>
  if (isInWords) return <>{relativeTimeInWords(secondsSince(iso))}</>
  if (calendarDays) {
    const date = new Date(iso)
    const daysAgo = calendarDaysSince(date, timezone)
    if (daysAgo === 1) return <>yesterday</>
    if (daysAgo > 1 && daysAgo < 7) return <>{new Intl.DateTimeFormat('en-US', { weekday: 'long', timeZone: timezone }).format(date)}</>
  }
  return <>{timeAway(iso)}</>
}
