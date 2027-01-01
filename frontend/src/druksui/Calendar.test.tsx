import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Router } from 'wouter'
import { memoryLocation } from 'wouter/memory-location'

import type { Block } from '../api/types'
import { Blocks } from './Blocks'
import { PagesContext } from './pages'

afterEach(() => {
  vi.useRealTimers()
  cleanup()
})

const DECEMBER: Block = {
  block: 'calendar',
  month: '2026-12-22',
  items: [{
    when: '2026-12-23T01:15:00+02:00',
    title: 'Acme',
    description: '',
    status: { value: 'status', tone: 'warning', label: 'Needs you', link: null },
    link: { block: 'link', url: '', label: '', page: '', arguments: {}, subject: { subjectApp: 'desk', subjectType: 'lead', subjectId: '4' } },
  }],
}

function renderCalendar(isOnPage = true) {
  const memory = memoryLocation({ path: '/desk/lead?view=calendar&team=a%26b&month=2026-12-01', record: true })
  render(
    <Router hook={memory.hook} searchHook={memory.searchHook}>
      <PagesContext.Provider value={{ app: 'desk', pages: [], operations: [], isOnPage }}>
        <Blocks blocks={[DECEMBER]} />
      </PagesContext.Provider>
    </Router>,
  )
  return memory
}

describe('Calendar', () => {
  it('starts on Monday, completes the weeks around the month and marks today', () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-12-22T12:00:00Z'))
    renderCalendar()
    const table = within(screen.getByRole('table', { name: 'December 2026' }))
    expect(table.getAllByRole('columnheader').map((day) => day.textContent))
      .toEqual(['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'])
    const cells = table.getAllByRole('cell')
    expect(cells).toHaveLength(35)
    expect(cells[0]?.querySelector('time')?.dateTime).toBe('2026-11-30')
    expect(cells.at(-1)?.querySelector('time')?.dateTime).toBe('2027-01-03')
    expect(table.getByText('22').getAttribute('aria-current')).toBe('date')
  })

  it('puts the time, title and status on the day in the shell time zone', () => {
    renderCalendar()
    const day = within(screen.getByLabelText('2026-12-22').closest('td')!)
    expect(day.getByText('Acme')).toBeTruthy()
    expect(day.getByText('23:15 · Needs you')).toBeTruthy()
  })

  it('shows both the stage and the waiting state but gives the state colour priority', () => {
    const snapshot = {
      title: 'Leads', description: '', controls: [], follows: null, blocks: [],
      calendarOptions: { nearest: null, label: 'Stage', choices: { New: 1, Won: 4 } },
    }
    const items = DECEMBER.items.map(item => ({ ...item, choice: 'New' }))
    render(<PagesContext.Provider value={{ app: 'desk', pages: [], operations: [], snapshot }}>
      <Blocks blocks={[{ ...DECEMBER, items }]} />
    </PagesContext.Provider>)
    const event = screen.getByText('23:15 · New · Needs you').closest('.dui-calendar-entry')!
    expect(event.getAttribute('data-tone')).toBe('warning')
    expect(event.hasAttribute('data-series')).toBe(false)
    expect(screen.getByText('New').querySelector('i')?.dataset.series).toBe('1')
    expect(screen.queryByText('Won')).toBeNull()
  })

  it('gives the entry a keyboard link to its row', () => {
    renderCalendar()
    const link = screen.getByRole('link', { name: 'Acme' })
    link.focus()
    expect(document.activeElement).toBe(link)
    expect(link.getAttribute('href')).toBe('/desk/lead/4')
  })

  it.each([['Previous month', '2026-11-01'], ['Next month', '2027-01-01']])(
    '%s takes the keyboard focus and changes only the month in the address, to the first day of its month',
    (name, month) => {
      const memory = renderCalendar()
      const control = screen.getByRole('link', { name })
      control.focus()
      expect(document.activeElement).toBe(control)
      fireEvent.click(control)
      expect(memory.history?.at(-1)).toBe(`/desk/lead?view=calendar&team=a%26b&month=${month}`)
    },
  )

  it('keeps urgent items in the first four, folds the rest and dates adjacent entries', () => {
    const row = { title: 'Closed', when: '2026-12-22T11:00:00Z', link: null, status: null, description: '' }
    render(<Blocks blocks={[{ block: 'calendar', month: '2026-12-01', items: [
      ...['A', 'B', 'C', 'D'].map(title => ({ ...row, title })),
      { ...row, status: { value: 'status', tone: 'danger', label: 'Failed', link: null } },
      { ...row, title: 'New year', when: '2027-01-03T00:00:00Z' },
    ] }]} />)
    const day = screen.getByLabelText('2026-12-22').closest('td')!
    expect(Array.from(day.querySelectorAll(':scope > div strong'), one => one.textContent)).toEqual(['Closed', 'A', 'B', 'C'])
    const fold = screen.getByText('1 more')
    fireEvent.click(fold)
    expect(fold.closest('details')?.open).toBe(true)
    expect(within(fold.closest('details')!).getByText('D')).toBeTruthy()
    expect(screen.getByText('3 Jan')).toBeTruthy()
  })

  it('has no arrows outside a page, where nothing reads the month from the address', () => {
    renderCalendar(false)
    expect(screen.getByRole('table', { name: 'December 2026' })).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'Previous month' })).toBeNull()
    expect(screen.queryByRole('link', { name: 'Next month' })).toBeNull()
  })
})
