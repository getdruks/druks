const days = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
const months = ['', 'January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']

function fieldWords(field: string, unit: string, names?: string[]): string {
  return field.split(',').map((part) => {
    const [weekdays, occurrence] = part.split('#')
    if (occurrence) return `the ${['', 'first', 'second', 'third', 'fourth', 'fifth'][Number(occurrence)]} ${fieldWords(weekdays!, 'day', days)} of the month`
    if (/^L\d$/.test(part)) return `the last ${days[Number(part.slice(1))]} of the month`
    if (/^(\d+W|W\d+)$/.test(part)) return `the weekday nearest day ${part.replace('W', '')}`
    const [range, step] = part.split('/') as [string, string?]
    if (range === '*' && step && names === days) {
      return days.slice(0, 7).filter((_, index) => index % Number(step) === 0).join(', ')
    }
    if (/^[0-6]$/.test(range) && step && names === days) {
      return days.slice(Number(range), 7).filter((_, index) => index % Number(step) === 0).join(', ')
    }
    if (range === '*') return step ? `every ${step} ${unit}s` : `every ${unit}`
    const random = /^R(?:\((\d+)-(\d+)\))?$/.exec(range)
    if (random) {
      const bounds = random[1] ? ` from ${random[1]} through ${random[2]}` : ''
      return step ? `every ${step} ${unit}s from a random start${bounds}` : `a random ${unit}${bounds}`
    }
    const words = range.split('-').map((value) => {
      if (value === 'L') return 'the last day of the month'
      if (names) return names[Number(value)] ?? names.find((name) => name.toUpperCase().startsWith(value.toUpperCase())) ?? value
      return `${unit} ${value}`
    }).join(' through ')
    return step ? `${words}, every ${step} ${unit}s` : words
  }).join(', ')
}

export function scheduleCadence(cron: string): { description: string; name: string } {
  const [minute, hour, day, month, weekday] = cron.trim().toUpperCase().replaceAll('?', '*').split(/\s+/) as [string, string, string, string, string]
  if (day.includes('/') || month.includes('/') || (weekday.includes('/') && !/^(\*|[0-6])\/[1-7]$/.test(weekday))) return { description: cron, name: '' }
  const clock = /^\d+$/.test(hour) && /^\d+$/.test(minute)
    ? `${hour.padStart(2, '0')}:${minute.padStart(2, '0')}` : null
  if (day === '*' && month === '*') {
    if (clock) {
      if (weekday === '*') return { description: `Every day at ${clock}`, name: 'daily' }
      const daysOfWeek = fieldWords(weekday, 'day', days)
      if (!weekday.includes('#') && !/^L\d/.test(weekday) && !/^R(?:\(|$)/.test(weekday)) {
        return { description: `Every ${daysOfWeek} at ${clock}`, name: daysOfWeek }
      }
    }
    if (weekday === '*') {
      if (hour === '*' && minute === '*') return { description: 'Every minute', name: 'minute' }
      if (hour === '*' && /^\*\/\d+$/.test(minute) && 60 % Number(minute.slice(2)) === 0) return { description: `Every ${minute.slice(2)} minutes`, name: `${minute.slice(2)}-minute` }
      if (hour === '*' && /^\d+$/.test(minute)) return { description: `Every hour at minute ${minute}`, name: 'hourly' }
      if (/^\*\/\d+$/.test(hour) && 24 % Number(hour.slice(2)) === 0 && /^\d+$/.test(minute)) return { description: `Every ${hour.slice(2)} hours at minute ${minute}`, name: `${hour.slice(2)}-hour` }
    }
  }
  if (minute.includes('/') || hour.includes('/')) return { description: cron, name: '' }
  const time = clock ? `At ${clock}` : `At ${fieldWords(minute, 'minute')} past ${fieldWords(hour, 'hour')}`
  const dates = day === '*' ? '' : ` on ${fieldWords(day, 'day')}`
  const week = weekday === '*' ? '' : `${dates ? ' or' : ' on'} ${fieldWords(weekday, 'day', days)}`
  const season = month === '*' ? '' : ` in ${fieldWords(month, 'month', months)}`
  return { description: `${time}${dates}${week}${season}`, name: '' }
}
