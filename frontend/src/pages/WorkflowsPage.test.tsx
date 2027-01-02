import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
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
  startedBy: null,
}

function row(name: string, changes: Partial<WorkflowRow> = {}): WorkflowRow {
  return {
    file: `${name}.yaml`,
    state: 'loaded',
    problems: [],
    manifest: { name, runs: { onDemand: true }, steps: [] },
    schedule: null,
    isPaused: false,
    agent: null,
    reconnect: null,
    runs: [],
    question: null,
    ...changes,
  }
}

function renderPage(listed: WorkflowList, isAdmin = true) {
  vi.spyOn(api, 'readWorkflowMap').mockResolvedValue({})
  if (!vi.isMockFunction(api.listWorkflowEvents)) vi.spyOn(api, 'listWorkflowEvents').mockResolvedValue({})
  vi.spyOn(api, 'listWorkflows').mockResolvedValue(listed)
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <WorkflowsPage isAdmin={isAdmin} />
    </QueryClientProvider>,
  )
}

describe('WorkflowsPage', () => {
  it('shows the searchable table under one heading without tabs for an admin', async () => {
    renderPage({ workflows: [row('digest'), row('send-mail')] })

    const table = within(await screen.findByRole('table', { name: 'Workflows' }))
    expect(screen.getAllByRole('heading').map((heading) => heading.textContent)).toEqual(['Workflows'])
    expect(screen.queryByRole('navigation', { name: 'Workflows' })).toBeNull()
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search workflows' }), { target: { value: 'mail' } })
    expect(table.getAllByRole('link').map((link) => link.textContent)).toEqual(['Send mail'])
  })

  it('keeps a failed workflow in the table', async () => {
    renderPage({ workflows: [row('summarize-support-inbox', { runs: [FAILED] })] })

    const table = within(await screen.findByRole('table', { name: 'Workflows' }))
    const failed = within(table.getByRole('row', { name: /Summarize support inbox/ }))
    expect(failed.getByText('Failed')).toBeTruthy()
  })

  it('says that a file is not valid in place of its state, also on a phone', async () => {
    renderPage({ workflows: [row('send-mail', { state: 'new', problems: ['steps.0.uses: No such step.'] }), row('scan-code', { state: 'new' })] })

    // The table, and the list of a narrow screen.
    expect(await screen.findAllByText(/^Not valid\./)).toHaveLength(2)
    expect(screen.getAllByText('Druks runs this workflow after its next start, because an App file changed too.')).toHaveLength(2)
  })

  it('shows a stopped run and its reason below the newer run that replaced it', async () => {
    const replaced: WorkflowRun = { ...FAILED, state: 'cancelled', failure: 'A newer run replaced this run.' }
    const newer: WorkflowRun = { ...FAILED, id: 'r2', state: 'running', failure: null }
    renderPage({ workflows: [row('morning-routine', { runs: [newer, replaced] })] })

    const table = within(await screen.findByRole('table', { name: 'Workflows' }))
    const latest = table.getByText('Working').closest('td')!
    expect(within(latest).getByText('Stopped')).toBeTruthy()
    expect(within(latest).getByText('A newer run replaced this run.')).toBeTruthy()
  })

  it('gives a member the workflows to start, and no new workflow', async () => {
    const manifest = { name: 'check-blog-post', runs: { onDemand: true }, inputs: [{ name: 'draft' }], steps: [] }
    renderPage({ workflows: [row('check-blog-post', { manifest })] }, false)

    expect(await screen.findByRole('heading', { name: /Start a workflow/ })).toBeTruthy()
    const table = within(screen.getByRole('table', { name: /Start a workflow/ }))
    expect(table.getByRole('link', { name: 'Check blog post' }).getAttribute('href')).toBe('/workflows/check-blog-post')
    expect(screen.getByText('Draft')).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'New workflow' })).toBeNull()
    expect(api.listWorkflowEvents).not.toHaveBeenCalled()
  })

  it('says what starts a workflow in words, and names an event with no label', async () => {
    vi.spyOn(api, 'listWorkflowEvents').mockResolvedValue({
      'github.pr_opened': { label: 'A pull request opens in GitHub', service: 'GitHub', inputs: [{ name: 'repo', type: 'text', many: false, optional: false }], signIn: null, schedule: null, watcher: null },
      'report.approved': { label: null, service: 'Report', inputs: [], signIn: null, schedule: '*/5 * * * *', watcher: { name: 'new-reports', file: 'reports.yaml', isEditable: true } },
    })
    const onEvent = { 'github.pr_opened': {}, 'report.approved': {} }
    renderPage({ workflows: [row('explain-change', { manifest: { name: 'explain-change', runs: { onEvent }, steps: [] } })] })

    // The table, and the list of a narrow screen.
    expect(await screen.findAllByText('When a pull request opens in GitHub or when report approved')).toHaveLength(2)
    expect(screen.queryByRole('region', { name: /^Watchers/ })).toBeNull()
  })

  it('offers the examples when the folder has no workflow', async () => {
    renderPage({ workflows: [] })

    expect(await screen.findByRole('heading', { name: 'No workflows yet' })).toBeTruthy()
    expect(screen.getByRole('link', { name: /Check blog post/ }).getAttribute('href')).toBe(
      '/workflows/new?example=Check%20blog%20post',
    )
  })
})
