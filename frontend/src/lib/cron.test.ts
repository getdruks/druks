import { describe, expect, it } from 'vitest'

import { cronWords, timetable, readCron, scheduleCadence, writeCron } from './cron'

describe('schedule cadence', () => {
  it.each([
    ['0 9 * * 1', 'Every Monday at 09:00'],
    ['0 9 * * 1#2', 'At 09:00, on the second Monday of the month'],
    ['R * * * *', 'R * * * *'],
  ])('describes %s in words', (cron, description) => {
    expect(scheduleCadence(cron).description).toBe(description)
  })
})

describe('the parts of a cron', () => {
  it('reads a time and days, or a number of minutes, and puts them in words', () => {
    expect(readCron('30 8 * * 1-5')).toEqual({ time: '08:30', days: [false, true, true, true, true, true, false] })
    expect(readCron('*/15 * * * *')).toEqual({ minutes: 15 })
    expect(readCron('0 9 1 * *')).toBeNull()
    expect(['30 8 * * 1-5', '0 9 * * *', '0 18 * * 0,5', '*/15 * * * *', '0 9 1 * *'].map((cron) => cronWords(cron))).toEqual([
      'Weekdays at 08:30',
      'Every day at 09:00',
      'Every Friday, Sunday at 18:00',
      'Every 15 minutes',
      scheduleCadence('0 9 1 * *').description,
    ])
    expect(cronWords('0 9 * * *', 'UTC')).toBe('Every day at 09:00 (UTC)')
    expect(cronWords('*/15 * * * *', 'UTC')).toBe('Every 15 minutes')
  })

  it('writes the parts back as a cron', () => {
    expect(writeCron({ time: '08:30', days: [false, true, true, true, true, false, false] })).toBe('30 8 * * 1,2,3,4')
    expect(writeCron({ time: '09:00', days: Array<boolean>(7).fill(true) })).toBe('0 9 * * *')
    expect(writeCron({ minutes: 5 })).toBe('*/5 * * * *')
  })
})

it.each([
  ['30 8 * * 1-5', 'Weekdays at 08:30'],
  ['0 18 * * 0,5', 'Every Friday and Sunday at 18:00'],
  ['0 9 1 * *', 'Monthly on day 1 at 09:00'],
  ['* * * * *', 'Every minute'],
  ['0 * * * 1-5', 'Every hour, Monday to Friday'],
  ['*/20 8-17 * * *', 'Every 20 minutes from 08:00 to 17:59'],
  ['5 9 7 1 *', 'Every year on 7 January at 09:05'],
  ['R * * * *', 'On a custom timetable'],
])('writes %s without exposing cron syntax', (cron, words) => {
  expect(timetable(cron, 'Europe/Paris')).toBe(`${words} (Europe/Paris)`)
})
