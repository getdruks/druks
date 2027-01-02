import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { Router } from 'wouter'
import { memoryLocation } from 'wouter/memory-location'

import { api, ApiError } from '../api/client'
import type { RunDetail, RunStep } from '../api/types'
import { registerAppUI } from '../apps/registry'
import { RunPage } from './RunPage'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  api: { getRun: vi.fn(), retryRun: vi.fn(), continueRun: vi.fn(), artifact: vi.fn() },
}))

registerAppUI({
  name: 'run_page_notes',
  routes: [],
  subjectPath: ({ id }, target) => `/run_page_notes/notes/${id}?run=${target?.run}`,
})

const getRun = vi.mocked(api.getRun)
const failed: RunDetail = {
  subject: null,
  run: {
    id: 'run-1', app: 'run_page_notes', kind: 'run_page_notes.digest', label: 'Digest', retryFrom: null, state: 'failed',
    failure: 'the disk is full', gate: null, createdAt: '2026-11-17T10:00:00Z',
    updatedAt: '2026-11-17T10:01:00Z', accountUsername: 'op@example.com', agentCalls: [],
  },
  documents: [],
  texts: {},
  steps: [],
  canContinue: false,
}
const step: Omit<RunStep, 'name'> = { state: 'finished', error: null, agentCalls: [], gave: {}, tries: [], runs: [] }

function mount() {
  const location = memoryLocation({ path: '/runs/run-1', record: true })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <Router hook={location.hook}><RunPage id="run-1" /></Router>
    </QueryClientProvider>,
  )
  return location
}

afterEach(() => { cleanup(); vi.resetAllMocks() })

it('opens a run about a work item on the work item page with the run selected', async () => {
  getRun.mockResolvedValue({ ...failed, subject: { app: 'field_notes', type: 'note', id: '7' } })
  const location = mount()
  await waitFor(() => expect(location.history.at(-1)).toBe('/run_page_notes/notes/7?run=run-1'))
  expect(location.history).toHaveLength(1)
})

it('shows a run about no work item with why it failed', async () => {
  getRun.mockResolvedValue(failed)
  mount()
  expect(await screen.findByText('the disk is full')).toBeTruthy()
  expect(screen.getByRole('button', { name: /retry/i })).toBeTruthy()
  expect(screen.getByText('Digest').nextElementSibling?.textContent).toBe('failed')
})

it('names the item and the task of a failed task under its label', async () => {
  getRun.mockResolvedValue({
    ...failed,
    run: { ...failed.run, kind: 'chat.run_task', label: 'Run task', task: 'Check for new releases.', item: 'acme/api' },
  })
  mount()
  expect(await screen.findByText('Run task')).toBeTruthy()
  expect(screen.getByText('acme/api · Check for new releases.')).toBeTruthy()
})

it('shows the documents that the calls of the run wrote', async () => {
  getRun.mockResolvedValue({ ...failed, documents: [{ id: 'artifact-1', kind: 'markdown', title: 'Solution report', name: 'artifact.md' }] })
  vi.mocked(api.artifact).mockResolvedValue({ kind: 'markdown', title: 'Solution report', content: '# Two Sum\n\nA one-pass hash map.' })
  mount()
  const document = await screen.findByRole('region', { name: 'Solution report' })
  await waitFor(() => expect(document.querySelector('h1')?.textContent).toBe('Two Sum'))
  expect(document.textContent).toContain('A one-pass hash map.')
})

it('shows the text answers of the steps of the run', async () => {
  getRun.mockResolvedValue({ ...failed, texts: { daily_tip: 'Use `collections.Counter` to count.' } })
  mount()
  const answer = await screen.findByRole('region', { name: 'Daily tip' })
  expect(answer.querySelector('code')?.textContent).toBe('collections.Counter')
})

it('shows each step of the run with its state and what it gave', async () => {
  getRun.mockResolvedValue({
    ...failed,
    texts: { daily_tip: 'Count the words.', build: 'DONE' },
    steps: [
      { ...step, name: 'count_words', gave: { words: 12, daily_tip: 'Count the words.' } },
      { ...step, name: 'check_build', gave: { build: 'DONE' }, tries: [{ build: 'QUEUE' }, { build: 'DONE' }] },
      { ...step, name: 'send_digest', state: 'skipped' },
      { ...step, name: 'close_issue', state: 'not_reached' },
    ],
  })
  mount()
  const steps = Array.from((await screen.findByRole('region', { name: 'Steps' })).querySelectorAll('ol > li'))
  expect(steps.map((one) => one.textContent)).toEqual([
    'Count words FinishedWords12', 'Check build FinishedTry 1: BuildQUEUE', 'Send digest Skipped', 'Close issue Not reached',
  ])
})

it('keeps the long texts of a list apart under the name of the value', async () => {
  getRun.mockResolvedValue({
    ...failed,
    steps: [{ ...step, name: 'review', gave: { teams: ['design', 'security'], findings: ['# One\n\nAll good.', '# Two\n\nA bug.'] } }],
  })
  mount()
  const steps = await screen.findByRole('region', { name: 'Steps' })
  expect(steps.querySelector('dd')?.textContent).toBe('design, security')
  const findings = steps.querySelector('details')!
  expect(findings.querySelector('summary')?.textContent).toBe('Findings')
  expect(Array.from(findings.querySelectorAll('h1')).map((title) => title.textContent)).toEqual(['One', 'Two'])
})

it('shows why the run failed one time, at the step that failed', async () => {
  getRun.mockResolvedValue({
    ...failed, steps: [{ ...step, name: 'send_digest', state: 'failed', error: 'the disk is full' }],
  })
  mount()
  const steps = await screen.findByRole('region', { name: 'Steps' })
  expect(steps.textContent).toContain('the disk is full')
  expect(screen.getAllByText('the disk is full')).toHaveLength(1)
})

it('links each run that a step started and says why a start did not happen', async () => {
  getRun.mockResolvedValue({
    ...failed,
    steps: [{
      ...step, name: 'review_teams', state: 'running',
      runs: [
        { item: 'design', run: 'run-7', state: 'running', reason: null },
        { item: 'security', run: null, state: null, reason: 'The account cannot use the workflow.' },
      ],
    }],
  })
  mount()
  expect((await screen.findByRole('link', { name: 'design' })).getAttribute('href')).toBe('/runs/run-7')
  expect(screen.getByText('security').parentElement!.textContent).toContain('The account cannot use the workflow.')
})

it('opens the new run after a retry', async () => {
  getRun.mockResolvedValue(failed)
  vi.mocked(api.retryRun).mockResolvedValue({ run: 'run-2', message: '**Digest** started again.' })
  const location = mount()
  fireEvent.click(await screen.findByRole('button', { name: /retry/i }))
  await waitFor(() => expect(location.history.at(-1)).toBe('/runs/run-2'))
})

it('opens the new run after a person continues a run on the changed file', async () => {
  getRun.mockResolvedValue({ ...failed, canContinue: true })
  vi.mocked(api.continueRun).mockResolvedValue({ run: 'run-2', message: '**Digest** continues on the current file.' })
  const location = mount()
  fireEvent.click(await screen.findByRole('button', { name: 'continue on the current file' }))
  await waitFor(() => expect(location.history.at(-1)).toBe('/runs/run-2'))
  expect(api.continueRun).toHaveBeenCalledWith('run-1')
})

it('says why a run cannot continue on the changed file', async () => {
  const reason = "Run run-1 cannot continue on the current file: the workflow has the new input 'topic'."
  getRun.mockResolvedValue({ ...failed, canContinue: true })
  vi.mocked(api.continueRun).mockRejectedValue(new ApiError(reason, 409, null))
  mount()
  const button = await screen.findByRole('button', { name: 'continue on the current file' })
  fireEvent.click(button)
  expect((await screen.findByText(reason)).getAttribute('role')).toBe('alert')
  expect((button as HTMLButtonElement).disabled).toBe(false)
})

it('offers only a retry while the file of the run is the same', async () => {
  getRun.mockResolvedValue(failed)
  mount()
  expect(await screen.findByRole('button', { name: /retry/i })).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'continue on the current file' })).toBeNull()
})

it('reads the run again from Try again after a failed read', async () => {
  getRun.mockRejectedValueOnce(new Error('offline')).mockResolvedValue(failed)
  mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Try again' }))
  expect(await screen.findByText('the disk is full')).toBeTruthy()
  expect(getRun.mock.calls).toEqual([['run-1'], ['run-1']])
})

it('says so when the run does not exist', async () => {
  getRun.mockRejectedValue(new ApiError('run not found', 404, null))
  mount()
  expect((await screen.findByRole('alert')).textContent).toContain('does not exist')
})
