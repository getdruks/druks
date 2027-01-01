import { ChevronLeft, ChevronRight } from 'lucide-react'
import { useContext } from 'react'
import { Link } from 'wouter'

import type { TimelineItem } from '../api/types'
import { zonedInput } from '../lib/format'
import { useFormatters } from '../lib/preferences'
import { useRawLocation } from '../lib/useRawLocation'
import { LinkControl } from './LinkControl'
import { PagesContext } from './pages'
import './Calendar.css'

const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
const MONTH_CONTROL = 'druks-button druks-button--quiet druks-button--icon-only druks-button--compact'

/** The complete weeks of one month, with each entry on its local day. */
export function Calendar({ month, items }: { month: string; items: TimelineItem[] }) {
  const { timezone, clockTime } = useFormatters()
  const { path, base, search } = useRawLocation()
  const { isOnPage } = useContext(PagesContext)
  const today = zonedInput(new Date().toISOString(), timezone).slice(0, 10)
  const days = new Map<string, TimelineItem[]>()
  for (const item of items) {
    const day = zonedInput(item.when, timezone).slice(0, 10)
    const entries = days.get(day) ?? []
    entries.push(item)
    days.set(day, entries)
  }

  // The month is a date without a time zone. UTC keeps the browser's clock out of the grid.
  const first = new Date(month)
  first.setUTCDate(1)
  const title = first.toLocaleDateString('en-GB', { month: 'long', year: 'numeric', timeZone: 'UTC' })
  const cursor = new Date(first)
  cursor.setUTCDate(1 - (first.getUTCDay() + 6) % 7)
  const weeks: string[][] = []
  do {
    const week: string[] = []
    for (let day = 0; day < 7; day++) {
      week.push(cursor.toISOString().slice(0, 10))
      cursor.setUTCDate(cursor.getUTCDate() + 1)
    }
    weeks.push(week)
  } while (cursor.getUTCMonth() === first.getUTCMonth())

  /** The address of the same page one month before or after this month. Only the page
   * itself reads the month from its address. */
  function getMonthHref(offset: number) {
    const target = new Date(first)
    target.setUTCMonth(first.getUTCMonth() + offset)
    const query = new URLSearchParams(search)
    query.set('month', target.toISOString().slice(0, 10))
    return `${path.slice(base.length)}?${query}${window.location.hash}`
  }

  return (
    <div className="dui-calendar">
      <div className="dui-month">
        {isOnPage && (
          <Link className={MONTH_CONTROL} href={getMonthHref(-1)} aria-label="Previous month">
            <ChevronLeft size={16} aria-hidden="true" />
          </Link>
        )}
        <h2>{title}</h2>
        {isOnPage && (
          <Link className={MONTH_CONTROL} href={getMonthHref(1)} aria-label="Next month">
            <ChevronRight size={16} aria-hidden="true" />
          </Link>
        )}
      </div>
      <div className="dui-weeks">
        <table aria-label={title}>
          <thead>
            <tr>{WEEKDAYS.map((day) => <th key={day} scope="col">{day}</th>)}</tr>
          </thead>
          <tbody>
            {weeks.map((week) => (
              <tr key={week[0]}>
                {week.map((day) => (
                  <td key={day} data-outside={day.slice(0, 7) !== month.slice(0, 7) || undefined}>
                    <time dateTime={day} aria-label={day} aria-current={day === today ? 'date' : undefined}>
                      {Number(day.slice(8))}
                    </time>
                    {days.get(day)?.map((item, index) => {
                      const clock = clockTime(item.when)
                      const label = clock === '00:00' ? item.title : `${clock} ${item.title}`
                      return (
                        <div className="dui-calendar-entry" key={index} data-tone={item.status?.tone}>
                          {item.link ? <LinkControl link={item.link} label={label} /> : label}
                          {item.status && <small>{item.status.label}</small>}
                        </div>
                      )
                    })}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
