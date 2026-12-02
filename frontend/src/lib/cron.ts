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
