import { expect, it, vi } from 'vitest'

import { pageDuration, pageNumber, pageTime, relativeTimeInWords } from './format'

it.each([
  [59, 'just now'],
  [60, '1 min ago'],
  [3599, '59 min ago'],
  [3600, '1 hour ago'],
  [86399, '23 hours ago'],
  [86400, '1 day ago'],
  [172800, '2 days ago'],
])('writes a past time of %i seconds as %s', (seconds, words) => {
  expect(relativeTimeInWords(seconds)).toBe(words)
})

it('writes calendar days in the reader’s zone across the spring clock change', () => {
  vi.useFakeTimers({ toFake: ['Date'] })
  try {
    vi.setSystemTime(new Date('2027-03-14T07:30:00Z'))
    const zone = 'America/New_York'
    expect(pageTime('2027-03-14T04:30:00Z', zone)).toBe('Yesterday, 23:30')
    expect(pageTime('2027-03-14T19:26:00Z', zone, true)).toBe('today, 15:26')
    expect(pageTime('2027-03-15T04:00:00Z', zone)).toBe('Tomorrow')
    expect(pageTime('2027-01-07T14:00:00Z', zone)).toBe('Thu 7 Jan, 09:00')
    expect(pageTime('2026-01-07T14:00:00Z', zone)).toBe('Wed 7 Jan 2026, 09:00')
  } finally {
    vi.useRealTimers()
  }
})

it('writes durations in whole units and omits times below one second', () => {
  expect([0.9, 1, 25, 60, 3720, 86400, 172800].map(pageDuration))
    .toEqual(['', '1 second', '25 seconds', '1 min', '1 h 2 min', '1 day', '2 days'])
})

it('writes the digits that a number has, with separators from ten thousand', () => {
  expect([12, 1.5, 2026, 1234567.891, -18, 0.1 + 0.2].map(pageNumber))
    .toEqual(['12', '1.5', '2026', '1,234,567.891', '−18', '0.3'])
})
