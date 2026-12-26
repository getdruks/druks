import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import type { WorkflowList, WorkflowMap, WorkflowMapPart, WorkflowRow, WorkflowRun } from '../api/types'
import { MapPage, WorkflowsPage } from './WorkflowsPage'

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
    manifest: { name, runs: { onDemand: true }, steps: [] },
    schedule: null,
    isPaused: false,
    agent: null,
    reconnect: null,
    yourLastRun: null,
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
    renderPage({ workflows: [row('digest'), row('send-mail')], invalid: [] })

    const table = within(await screen.findByRole('table', { name: 'Workflows' }))
    expect(screen.getAllByRole('heading').map((heading) => heading.textContent)).toEqual(['Workflows'])
    expect(screen.queryByRole('navigation', { name: 'Workflows' })).toBeNull()
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search workflows' }), { target: { value: 'mail' } })
    expect(table.getAllByRole('link').map((link) => link.textContent)).toEqual(['Send mail'])
  })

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
    const table = within(screen.getByRole('table', { name: /Start a workflow/ }))
    expect(table.getByRole('link', { name: 'Check blog post' }).getAttribute('href')).toBe('/workflows/check-blog-post')
    expect(screen.getByText('Draft')).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'New workflow' })).toBeNull()
    // Only an admin reads the events, so a member gets no watchers.
    expect(api.listWorkflowEvents).not.toHaveBeenCalled()
  })

  it('lists each watcher by the label of its event, and opens the file of one that is editable', async () => {
    vi.spyOn(api, 'listWorkflowEvents').mockResolvedValue({
      'gmail.email_received': { label: 'A new email arrives in Gmail', service: 'Gmail', inputs: [], signIn: { slug: 'gmail', access: ['read'] }, schedule: '*/5 * * * *', watcher: { name: 'gmail-new-emails', file: null, isEditable: false } },
      'mail.bounced': { label: 'An email bounces in Mail', service: 'Mail', inputs: [], signIn: null, schedule: '0 * * * *', watcher: { name: 'mail-bounces', file: 'bounces.yaml', isEditable: true } },
    })
    renderPage({ workflows: [], invalid: [] })

    const watchers = within(await screen.findByRole('region', { name: /^Watchers/ }))
    expect(watchers.getAllByRole('listitem').map((item) => item.querySelector('strong')!.textContent)).toEqual(['A new email arrives in Gmail', 'An email bounces in Mail'])
    expect(watchers.getAllByRole('link', { name: 'Open' }).map((link) => link.getAttribute('href'))).toEqual(['/workflows/edit?watcher=gmail-new-emails', '/workflows/edit?file=bounces.yaml'])
  })

  it('says what starts a workflow in words, and names an event with no label', async () => {
    vi.spyOn(api, 'listWorkflowEvents').mockResolvedValue({
      'github.pr_opened': { label: 'A pull request opens in GitHub', service: 'GitHub', inputs: [{ name: 'repo', type: 'text', many: false, optional: false }], signIn: null, schedule: null, watcher: null },
      'report.approved': { label: null, service: 'Report', inputs: [], signIn: null, schedule: null, watcher: null },
    })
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

function renderMap(parts: WorkflowMap) {
  vi.spyOn(api, 'listWorkflowEvents').mockResolvedValue({})
  vi.spyOn(api, 'readWorkflowMap').mockResolvedValue(parts)
  render(<QueryClientProvider client={new QueryClient()}><MapPage /></QueryClientProvider>)
}

describe('MapPage', () => {
  it('searches the map and keeps the links to invalid files and idle watchers', async () => {
    const watcher: WorkflowMapPart = {
      kind: 'Watcher', name: 'incidents', title: 'Incidents', file: 'incidents.yaml', description: null,
      uses: [], workflows: [], records: {}, problems: 0, agentId: null, inputs: [], outputs: [],
      event: 'status.incident', live: 0, isIdle: true, hasSignIn: false, isConnected: false,
    }
    renderMap({
      'Watcher:incidents': watcher,
      'Workflow:digest': { ...watcher, kind: 'Workflow', name: 'digest', title: 'Digest', file: 'digest.yaml', event: null, isIdle: false, problems: 1 },
    })

    const digest = await screen.findByRole('button', { name: /Digest/ })
    expect(screen.getByRole('heading', { name: 'Map' })).toBeTruthy()
    expect(screen.getByText('Before a change, see what it reaches. Click one to see its lines.')).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'New workflow' })).toBeNull()
    expect(screen.getByRole('link', { name: '1 file is not valid' }).getAttribute('href')).toBe('/workflows/edit?file=digest.yaml')
    expect(screen.getByRole('link', { name: '1 watcher does not run' }).getAttribute('href')).toBe('/workflows/edit?file=incidents.yaml')
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search the map' }), { target: { value: 'digest' } })
    expect(digest.hasAttribute('data-faded')).toBe(false)
    expect(screen.getByRole('button', { name: /Incidents/ }).dataset.faded).toBe('true')
  })

  it('opens the file of a watcher from the map, and the watcher of a service where the list opens it', async () => {
    const part: WorkflowMapPart = {
      kind: 'Watcher', name: 'gmail-new-emails', title: 'Gmail new emails', file: null, description: null,
      uses: [], workflows: [], records: {}, problems: 0, agentId: null, inputs: [], outputs: [],
      event: 'gmail.email_received', live: 0, isIdle: false, hasSignIn: false, isConnected: false,
    }
    renderMap({
      'Watcher:gmail-new-emails': part,
      'Watcher:acme-billing-mail': { ...part, name: 'acme-billing-mail', title: 'Acme billing mail', file: 'acme-billing-mail.yaml', event: 'acme.billing_mail' },
    })

    fireEvent.click(await screen.findByRole('button', { name: /Gmail new emails/ }))
    const servicePart = within(screen.getByRole('region', { name: 'Gmail new emails' }))
    expect(servicePart.getByRole('link', { name: 'Open' }).getAttribute('href')).toBe('/workflows/edit?watcher=gmail-new-emails')
    fireEvent.click(screen.getByRole('button', { name: /Acme billing mail/ }))
    const localPart = within(screen.getByRole('region', { name: 'Acme billing mail' }))
    expect(localPart.getByRole('link', { name: 'Open' }).getAttribute('href')).toBe('/workflows/edit?file=acme-billing-mail.yaml')
  })

  it('says on the map what starts a workflow', async () => {
    const workflow = { name: 'digest', runs: { onDemand: true, onSchedule: '0 9 * * *' }, record: null, uses: [], steps: {}, live: 0 }
    renderMap({
      'Workflow:digest': {
        kind: 'Workflow', name: 'digest', title: 'Digest', file: 'digest.yaml', description: null,
        uses: [], workflows: [workflow], records: {}, problems: 0, agentId: null, inputs: [], outputs: [],
        event: null, live: 0, isIdle: false, hasSignIn: false, isConnected: false,
      },
    })

    expect(await screen.findByText('Every day at 09:00, or from Start')).toBeTruthy()
  })

  it('shows each user of a picked step, also through another workflow, until Escape', async () => {
    const part: WorkflowMapPart = {
      kind: 'Step', name: 'send', title: 'Send', file: 'send.yaml', description: 'Sends mail.',
      uses: [], workflows: [], records: {}, problems: 0, agentId: null, inputs: [], outputs: [],
      event: null, live: 0, isIdle: false, hasSignIn: false, isConnected: false,
    }
    const workflow = { name: 'notify', runs: {}, record: null, uses: ['Step:send'], steps: {}, live: 1 }
    renderMap({
      'Step:send': part,
      'Workflow:notify': { ...part, kind: 'Workflow', name: 'notify', title: 'Notify', uses: workflow.uses, workflows: [workflow], live: 1 },
      'App:reports': { ...part, kind: 'App', name: 'reports', title: 'Reports', uses: ['Workflow:notify'] },
    })
    fireEvent.click(await screen.findByRole('button', { name: /Send/ }))
    const card = within(screen.getByRole('region', { name: 'Send' }))
    expect(card.getByText(/A change reaches 2: Notify and Reports/)).toBeTruthy()
    expect(card.getByText('1 run goes on now.')).toBeTruthy()
    expect(card.getByRole('link', { name: 'Open' }).getAttribute('href')).toBe('/workflows/steps/send')
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByRole('region', { name: 'Send' })).toBeNull()
  })
})
