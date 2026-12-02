import { describe, expect, it } from 'vitest'

import { scheduleCadence } from './cron'

describe('schedule cadence', () => {
  it.each([
    ['0 9 * * 1', 'Every Monday at 09:00'],
    ['0 9 * * 1#2', 'At 09:00, on the second Monday of the month'],
    ['R * * * *', 'R * * * *'],
  ])('describes %s in words', (cron, description) => {
    expect(scheduleCadence(cron).description).toBe(description)
  })
})
