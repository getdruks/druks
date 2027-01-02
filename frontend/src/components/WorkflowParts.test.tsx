import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import { EarlierRuns } from './WorkflowParts'

afterEach(() => {
  cleanup()
  window.history.replaceState(null, '')
})

describe('EarlierRuns', () => {
  it.each([
    [1, 'Saved. 1 run goes on with the earlier version.'],
    [3, 'Saved. 3 runs go on with the earlier version.'],
  ])('says after a save that %i runs keep the earlier version', (earlierRuns, words) => {
    window.history.replaceState({ earlierRuns }, '')
    render(<EarlierRuns />)
    expect(screen.getByRole('status').textContent).toBe(words)
  })

  it.each([null, { earlierRuns: 0 }])('says nothing with the state %o', (state) => {
    window.history.replaceState(state, '')
    render(<EarlierRuns />)
    expect(screen.queryByRole('status')).toBeNull()
  })
})
