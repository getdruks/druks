import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import type { WorkflowList, WorkflowRow, WorkflowRun } from '../api/types'
import { WorkflowsPage } from './WorkflowsPage'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

const FAILED: WorkflowRun = {
  id: 'r1',
  state: 'failed',
  createdAt: '2026-12-14T08:00:00Z',
  updatedAt: '2026-12-14T08:00:15Z',
  failure: 'Gmail refused the sign-in.',
  requestLabel: null,
  username: 'mei',
  conversationId: null,
}

function row(name: string, changes: Partial<WorkflowRow> = {}): WorkflowRow {
  return {
    file: `${name}.yaml`,
    state: 'loaded',
    manifest: { name, runs: { onDemand: true }, steps: [] },
    schedule: null,
    isPaused: false,
    agent: '',
    runs: [],
    question: null,
    ...changes,
  }
}

function renderPage(listed: WorkflowList, isAdmin = true) {
  vi.spyOn(api, 'listWorkflows').mockResolvedValue(listed)
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <WorkflowsPage isAdmin={isAdmin} />
    </QueryClientProvider>,
  )
}

describe('WorkflowsPage', () => {
  it('puts a question, a failure and an invalid file first, each with its way out', async () => {
    renderPage({
      workflows: [
        row('reply-to-customer', { runs: [{ ...FAILED, id: 'r2', state: 'parked', failure: null }], question: 'r2' }),
        row('summarize-support-inbox', { runs: [FAILED] }),
        row('check-blog-post'),
      ],
      invalid: ['broken-report.yaml'],
    })

    const attention = await screen.findByRole('region', { name: /Needs attention/ })
    expect(within(attention).getAllByRole('link').map((link) => [link.textContent, link.getAttribute('href')])).toEqual([
      ['Answer', '/workflows/reply-to-customer'],
      ['Open the run', '/runs/r1'],
      ['Fix the file', '/workflows/edit?file=broken-report.yaml'],
    ])
    expect(screen.getByRole('link', { name: 'New workflow' }).getAttribute('href')).toBe('/workflows/new')
  })

  it('gives a member the workflows to start, and no new workflow', async () => {
    const manifest = { name: 'check-blog-post', runs: { onDemand: true }, inputs: [{ name: 'draft' }], steps: [] }
    renderPage({ workflows: [row('check-blog-post', { manifest })], invalid: [] }, false)

    expect(await screen.findByRole('heading', { name: /Start a workflow/ })).toBeTruthy()
    expect(screen.getByText('Draft')).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'New workflow' })).toBeNull()
  })

  it('says what starts a workflow in words, and names an event with no label', async () => {
    vi.spyOn(api, 'listWorkflowEvents').mockResolvedValue({ 'github.pr_opened': 'A pull request opens in GitHub', 'report.approved': '' })
    const onEvent = { 'github.pr_opened': {}, 'report.approved': {} }
    renderPage({ workflows: [row('explain-change', { manifest: { name: 'explain-change', runs: { onEvent }, steps: [] } })], invalid: [] })

    // The table, and the list of a narrow screen.
    expect(await screen.findAllByText('When a pull request opens in GitHub or on report.approved')).toHaveLength(2)
  })

  it('offers the examples when the folder has no workflow', async () => {
    renderPage({ workflows: [], invalid: [] })

    expect(await screen.findByRole('heading', { name: 'No workflows yet' })).toBeTruthy()
    expect(screen.getByRole('link', { name: /Check blog post/ }).getAttribute('href')).toBe(
      '/workflows/new?example=Check%20blog%20post',
    )
  })
})
