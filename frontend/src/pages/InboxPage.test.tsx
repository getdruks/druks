import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import type { WorkflowUpdate } from '../api/types'
import { InboxPage } from './InboxPage'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  api: { needsYouItems: vi.fn(), inboxUpdates: vi.fn(), inboxDone: vi.fn(), runEvents: vi.fn() },
}))

const failure: WorkflowUpdate = {
  run: 'run-1', workflow: null, startedAt: '2026-12-17T08:30:00Z', startedBy: 'schedule', app: 'chat',
  title: 'Run task', subjectType: null, subjectId: null, subjectLabel: null, parents: [],
  at: '2026-12-17T09:00:00Z', unreadNotification: null, failure: 'Connect your Anthropic subscription.',
  reconnect: null, canRetry: false, phase: null, provider: null, resumesAt: null,
}

beforeEach(() => {
  vi.stubGlobal('matchMedia', () => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
  vi.mocked(api.needsYouItems).mockResolvedValue([])
  vi.mocked(api.runEvents).mockResolvedValue([])
})

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.resetAllMocks() })

it('names the item and the task of a failed task on its row in Updates and when it opens', async () => {
  vi.mocked(api.inboxUpdates).mockResolvedValue([
    { ...failure, task: 'Check for new releases.', item: 'acme/api' },
    { ...failure, run: 'run-2', app: null, title: 'Summarize mail', task: null, item: null },
  ])
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><InboxPage active username="op" /></QueryClientProvider>)
  fireEvent.click(await screen.findByRole('tab', { name: 'Updates 2' }))
  const [task, workflow] = within(screen.getByRole('tabpanel')).getAllByRole('button')
  const lines = (row: HTMLElement) => Array.from(row.querySelectorAll('.ib-title, .ib-ask'), line => line.textContent)
  expect(lines(task!)).toEqual(['Run task', 'acme/api · Check for new releases.', 'Failed. Connect your Anthropic subscription.'])
  expect(lines(workflow!)).toEqual(['Summarize mail', 'Failed. Connect your Anthropic subscription.'])
  fireEvent.click(task!)
  const opened = (await screen.findByRole('heading', { name: 'Run task' })).nextElementSibling
  expect(opened?.textContent).toBe('acme/api · Check for new releases.')
})
