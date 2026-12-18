import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Router } from 'wouter'

import { api } from '../api/client'
import type { WorkflowDetail, WorkflowRun } from '../api/types'
import { WorkflowPage } from './WorkflowPage'

const account = { id: 'a1', username: 'ana', isDefault: true, role: 'member' as const }

function run(index: number): WorkflowRun {
  const at = new Date(Date.UTC(2026, 11, 18, 12, 0) - index * 60_000).toISOString()
  return { id: `r${index}`, state: 'finished', createdAt: at, updatedAt: at, failure: null, requestLabel: null, username: 'ana', conversationId: null }
}

const workflow: WorkflowDetail = {
  file: 'daily-tip-note.yaml', state: 'loaded', manifest: { name: 'daily-tip-note', steps: [] } as unknown as WorkflowDetail['manifest'],
  schedule: null, isPaused: false, agent: null, reconnect: null, yourLastRun: null, question: null,
  runs: Array.from({ length: 10 }, (_, index) => run(index)),
  start: null, operations: [], signIns: {}, lastInputs: null, currentSteps: {}, stepFiles: [], results: {},
  changedAt: null, nextRuns: [], timezone: 'UTC', inputs: {}, costs: {}, nextCursor: 'r9', weekRuns: 13, weekCost: 0, weekPeople: 1,
}

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('WorkflowPage', () => {
  it('shows more runs, then the older ones page by page, until the oldest', async () => {
    vi.spyOn(api, 'readWorkflow').mockResolvedValue(workflow)
    const older = vi.spyOn(api, 'readWorkflowRuns').mockResolvedValue({
      runs: [run(10), run(11), run(12)], inputs: {}, results: { r12: 'The oldest tip' }, currentSteps: {}, costs: {}, nextCursor: null,
    })
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Router><WorkflowPage name="daily-tip-note" account={account} /></Router>
      </QueryClientProvider>,
    )
    const list = () => within(screen.getByRole('region', { name: 'Recent runs' })).getAllByRole('listitem')

    await screen.findByRole('heading', { name: 'Recent runs' })
    expect(list()).toHaveLength(5)
    fireEvent.click(screen.getByRole('button', { name: 'Show more' }))
    expect(list()).toHaveLength(10)
    expect(older).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Show more' }))

    expect(await screen.findByText('Finished. The oldest tip')).toBeTruthy()
    expect(list()).toHaveLength(13)
    expect(older).toHaveBeenCalledWith('daily-tip-note', 'r9')
    expect(screen.queryByRole('button', { name: 'Show more' })).toBeNull()
  })

  it('names the timezone that its schedule runs in', async () => {
    vi.spyOn(api, 'readWorkflow').mockResolvedValue({ ...workflow, schedule: '45 11 * * *' })
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Router><WorkflowPage name="daily-tip-note" account={account} /></Router>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Every day at 11:45 (UTC)')).toBeTruthy()
  })
})
