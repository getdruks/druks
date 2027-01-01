import cronstrue from 'cronstrue'

const DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
const DAY = '([0-7]|SUN|MON|TUE|WED|THU|FRI|SAT)'
const DAYS_OF_WEEK = new RegExp(`^${DAY}(-${DAY})?(,${DAY}(-${DAY})?)*$`)

function dayName(value: string): string {
  return DAYS[Number(value)] ?? DAYS.find((day) => day.toUpperCase().startsWith(value))!
}

// cronstrue writes "At 08:00" for a daily cron and "only on Monday" for a weekly one, so those
// two keep the words of the agent pages.
export function scheduleCadence(cron: string): { description: string; name: string } {
  const [minute, hour, day, month, weekday] = cron.trim().toUpperCase().replaceAll('?', '*').split(/\s+/) as [string, string, string, string, string]
  if (/^\d+$/.test(minute) && /^\d+$/.test(hour) && day === '*' && month === '*') {
    const time = `${hour.padStart(2, '0')}:${minute.padStart(2, '0')}`
    if (weekday === '*') return { description: `Every day at ${time}`, name: 'daily' }
    if (DAYS_OF_WEEK.test(weekday)) {
      const days = weekday.split(',').map((part) => part.split('-').map(dayName).join(' through ')).join(', ')
      return { description: `Every ${days} at ${time}`, name: days }
    }
  }
  try {
    return { description: cronstrue.toString(cron, { use24HourTimeFormat: true }), name: '' }
  } catch {
    // croniter accepts forms that cronstrue cannot read, such as R for a random minute.
    return { description: cron, name: '' }
  }
}

// A cron that a person can change with a time and the days of the week, or with a number
// of minutes. Each other cron is changed as text.
export type CronParts = { time: string; days: boolean[] } | { minutes: number }

export function readCron(cron: string): CronParts | null {
  const [minute, hour, day, month, weekday, ...rest] = cron.trim().split(/\s+/) as [string, string, string, string, string, ...string[]]
  const every = /^\*\/(\d+)$/.exec(minute)
  if (every && `${hour} ${day} ${month} ${weekday}` === '* * * *' && !rest.length) return { minutes: Number(every[1]) }
  if (!/^\d+$/.test(minute) || !/^\d+$/.test(hour) || day !== '*' || month !== '*' || rest.length || !/^([0-7](-[0-7])?)(,[0-7](-[0-7])?)*$|^\*$/.test(weekday)) return null
  const days = Array<boolean>(7).fill(weekday === '*')
  for (const part of weekday === '*' ? [] : weekday.split(',')) {
    const [first, last = first] = part.split('-').map(Number) as [number, number?]
    for (let index = first; index <= last; index++) days[index % 7] = true
  }
  return { time: `${hour.padStart(2, '0')}:${minute.padStart(2, '0')}`, days }
}

export function writeCron(parts: CronParts): string {
  if ('minutes' in parts) return `*/${parts.minutes} * * * *`
  const [hour, minute] = parts.time.split(':').map(Number)
  const days = parts.days.flatMap((isOn, index) => (isOn ? [index] : []))
  return `${minute} ${hour} * * ${days.length === 7 ? '*' : days.join(',')}`
}

/** How often a cron repeats, with no time, such as "Weekdays" or "Every 15 minutes". */
export function repeatWords(cron: string): string {
  const parts = readCron(cron)
  if (!parts) return scheduleCadence(cron).description
  if ('minutes' in parts) return parts.minutes === 1 ? 'Every minute' : `Every ${parts.minutes} minutes`
  const days = parts.days.map(Number).join('')
  if (days === '1111111') return 'Every day'
  if (days === '0111110') return 'Weekdays'
  // The week starts on Monday, as in the window that changes the days.
  return `Every ${[1, 2, 3, 4, 5, 6, 0].filter((index) => parts.days[index]).map((index) => DAYS[index]).join(', ')}`
}

/** A cron in words with its time, such as "Weekdays at 08:00", and with the timezone when
 * one is given, such as "Weekdays at 08:00 (UTC)". */
export function cronWords(cron: string, timezone?: string): string {
  const parts = readCron(cron)
  const words = parts && 'time' in parts ? `${repeatWords(cron)} at ${parts.time}` : repeatWords(cron)
  // Every few minutes is the same in each timezone.
  return timezone && !(parts && 'minutes' in parts) ? `${words} (${timezone})` : words
}

/** A timetable on a generated page always names its zone and never exposes the cron. */
export function timetable(cron: string, timezone = 'UTC'): string {
  const zone = ` (${timezone})`
  const parts = readCron(cron)
  if (parts && 'time' in parts && (!cron.includes('-') || cron.endsWith(' 1-5'))) {
    return `${repeatWords(cron).replace(/, ([^,]+)$/u, ' and $1')} at ${parts.time}${zone}`
  }
  const interval = /^(\*|0|\*\/\d+) (\*|\d+-\d+) \* \* (\*|1-5)$/u.exec(cron)
  if (interval) {
    const [, minute, hours, weekdays] = interval
    const n = Number(minute!.slice(2)) || 1
    let words = minute === '0' ? 'Every hour' : n === 1 ? 'Every minute' : `Every ${n} minutes`
    if (hours !== '*') {
      const [from, to] = hours!.split('-').map((part) => part.padStart(2, '0'))
      words += ` from ${from}:00 to ${to}:59`
    }
    if (weekdays === '1-5') words += ', Monday to Friday'
    return words + zone
  }
  const monthly = /^(\d+) (\d+) (\d+) (\*|\d+) \*$/u.exec(cron)
  if (monthly) {
    const [, minute, hour, day, month] = monthly
    const time = `${hour!.padStart(2, '0')}:${minute!.padStart(2, '0')}`
    if (month === '*') return `Monthly on day ${day} at ${time}${zone}`
    const name = new Date(2000, Number(month) - 1).toLocaleString('en-GB', { month: 'long' })
    return `Every year on ${day} ${name} at ${time}${zone}`
  }
  return `On a custom timetable${zone}`
}
