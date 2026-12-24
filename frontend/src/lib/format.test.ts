import { expect, it } from 'vitest'

import { relativeTimeInWords } from './format'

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
