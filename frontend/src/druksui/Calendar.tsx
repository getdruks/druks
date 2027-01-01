import { ChevronLeft, ChevronRight } from 'lucide-react'
import { useContext } from 'react'
import { Link } from 'wouter'

import type { TimelineItem } from '../api/types'
import { zonedInput } from '../lib/format'
import { useFormatters } from '../lib/preferences'
import { useRawLocation } from '../lib/useRawLocation'
import { MissingValues } from './DataBlocks'
import { LinkControl } from './LinkControl'
import { PagesContext } from './pages'
import './Calendar.css'

const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
const MONTH_CONTROL = 'druks-button druks-button--quiet druks-button--icon-only druks-button--compact'

/** The complete weeks of one month, with each entry on its local day. */
export function Calendar({ month, items }: { month: string; items: TimelineItem[] }) {
  const { timezone, clockTime } = useFormatters()
  const { path, base, search } = useRawLocation()
  const { isOnPage, snapshot, inlineFilters } = useContext(PagesContext)
  const options = snapshot?.calendarOptions
  const choices = Object.entries(options?.choices ?? {})
  const legend = choices.filter(([name]) => items.some(item => item.choice === name))
  const states = new Map(items.flatMap(item => item.status && item.status.tone !== 'neutral'
    ? [[item.status.label, item.status.tone] as const] : []))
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
  const monthTitle = (date: Date) => date.toLocaleDateString('en-GB', { month: 'long', year: 'numeric', timeZone: 'UTC' })
  const title = monthTitle(first)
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
  function getMonthHref(offset: number | string) {
    const target = new Date(typeof offset === 'number' ? first : offset)
    target.setUTCDate(1)
    if (typeof offset === 'number') target.setUTCMonth(first.getUTCMonth() + offset)
    const query = new URLSearchParams(search)
    query.set('month', target.toISOString().slice(0, 10))
    return `${path.slice(base.length)}?${query}${window.location.hash}`
  }

  function entry(item: TimelineItem, index: number) {
    const time = clockTime(item.when)
    const when = [time !== '00:00' && time, item.choice, item.status?.label].filter(Boolean).join(' · ')
    const tone = item.status?.tone
    const hasState = tone === 'warning' || tone === 'danger' || tone === 'active'
    const colour = !hasState && choices.length >= 2 && choices.length <= 6 && item.choice
      ? options?.choices[item.choice] : undefined
    return <div key={index} className="dui-calendar-entry" data-tone={tone}
      data-series={colour} data-unset={options?.label && !item.choice || undefined}>
      {when && <span>{when}</span>}
      {item.link ? <LinkControl className="dui-event-title" link={item.link} label={item.title} />
        : <strong className="dui-event-title">{item.title}</strong>}
      {item.description && <span>{item.description}</span>}
    </div>
  }

  return (
    <div className="dui-calendar">
      <div className="dui-calendar-bar">
        {inlineFilters}
        <div className="dui-month">
          {isOnPage && <Link className={MONTH_CONTROL} href={getMonthHref(-1)} aria-label="Previous month">
            <ChevronLeft size={16} aria-hidden="true" />
          </Link>}
          <h2 className="dui-section-title">{title}</h2>
          {isOnPage && <Link className={MONTH_CONTROL} href={getMonthHref(1)} aria-label="Next month">
            <ChevronRight size={16} aria-hidden="true" />
          </Link>}
          {isOnPage && month.slice(0, 7) !== today.slice(0, 7) &&
            <Link className="dui-link" href={getMonthHref(today)}>Today</Link>}
        </div>
      </div>
      {!!(legend.length || states.size) && <ul className="dui-chart-legend">
        {!!legend.length && <li className="dim">{options?.label}</li>}
        {legend.map(([name, colour]) => <li key={name}>
          {choices.length >= 2 && choices.length <= 6 && <i className="dui-chart-key" data-series={colour} />}{name}
        </li>)}
        {Array.from(states, ([word, tone]) => <li key={tone + word}><i className="dui-chart-key" data-tone={tone} />{word}</li>)}
      </ul>}
      {!weeks.flat().some(day => day.startsWith(month.slice(0, 7)) && days.has(day)) &&
        <p className="dui-month-empty">No {snapshot?.listPlural || 'events'} in {title}.
          {options?.nearest && <> <Link className="dui-link" href={getMonthHref(options.nearest)}>
            Show {monthTitle(new Date(options.nearest))}
          </Link></>}
        </p>}
      <div className="dui-weeks">
        <table aria-label={title}>
          <thead><tr>{WEEKDAYS.map(day => <th key={day} scope="col">{day}</th>)}</tr></thead>
          <tbody>
            {weeks.map(week => <tr key={week[0]}>
              {week.map((day, dayIndex) => {
                const outside = day.slice(0, 7) !== month.slice(0, 7)
                const entries = days.get(day) ?? []
                const priority = (item: TimelineItem) => item.status?.tone === 'danger' || item.status?.tone === 'warning'
                const ordered = entries.length > 4 ? [...entries.filter(priority), ...entries.filter(item => !priority(item))] : entries
                const showMonth = day === weeks[0]![0] || day.endsWith('-01') || outside && entries.length > 0
                return <td key={day} data-outside={outside || undefined}>
                  <time dateTime={day} aria-label={day} aria-current={day === today ? 'date' : undefined}>
                    {Number(day.slice(8))}{showMonth && ' ' + new Date(day).toLocaleDateString('en-GB', { month: 'short', timeZone: 'UTC' })}
                  </time>
                  <span className="dui-weekday">{WEEKDAYS[dayIndex]}</span>
                  {ordered.slice(0, 4).map(entry)}
                  {ordered.length > 4 && <details><summary>{ordered.length - 4} more</summary>{ordered.slice(4).map(entry)}</details>}
                </td>
              })}
            </tr>)}
          </tbody>
        </table>
      </div>
      <MissingValues />
    </div>
  )
}
