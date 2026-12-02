import { describe, expect, it } from 'vitest'

import { scheduleCadence } from './cron'

describe('schedule cadence', () => {
  it.each([
    ['0 9 * * 1', 'Every Monday at 09:00'],
    ['0 9 L * *', 'At 09:00 on the last day of the month'],
    ['0 9 * * 1#2', 'At 09:00 on the second Monday of the month'],
    ['0 9 * * L5', 'At 09:00 on the last Friday of the month'],
    ['0 9 15W * *', 'At 09:00 on the weekday nearest day 15'],
    ['0 9 * * 1/2', 'Every Monday, Wednesday, Friday at 09:00'],
    ['0 9 */2 * *', '0 9 */2 * *'],
    ['0 9 * * */2', 'Every Sunday, Tuesday, Thursday, Saturday at 09:00'],
    ['0,30 9-17 * JAN,MAR MON-FRI', 'At minute 0, minute 30 past hour 9 through hour 17 on Monday through Friday in January, March'],
    ['R * * * *', 'At a random minute past every hour'],
    ['*/15,7 * * * *', '*/15,7 * * * *'],
    ['0 */2,3 * * *', '0 */2,3 * * *'],
  ])('describes %s in words', (cron, description) => {
    expect(scheduleCadence(cron).description).toBe(description)
  })
})
