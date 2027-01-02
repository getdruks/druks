import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { Router } from 'wouter'
import { memoryLocation } from 'wouter/memory-location'

import { api, ApiError } from '../api/client'
import type { RunDetail, RunStep, WorkflowDetail } from '../api/types'
import { registerAppUI } from '../apps/registry'
import { RunPage } from './RunPage'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  api: { readWorkflow: vi.fn(), callOperation: vi.fn(), listApps: vi.fn(async () => []), getGate: vi.fn(), getRun: vi.fn(), retryRun: vi.fn(), continueRun: vi.fn(), artifact: vi.fn() },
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
      <Router hook={location.hook}><RunPage id="run-1" username="op@example.com" /></Router>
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
  expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy()
  expect(screen.getByRole('heading', { name: 'It did not finish' })).toBeTruthy()
})

it('names the person whose approval is needed', async () => {
  getRun.mockResolvedValue({
    ...failed,
    run: { ...failed.run, state: 'parked', failure: null, gate: 'ask',
      inputRequest: { presentation: 'external', approver: 'ana@example.com', approves: 'approval' } },
  })
  vi.mocked(api.getGate).mockResolvedValue({
    run: 'run-1', gate: 'ask', artifact: null, parkedAt: failed.run.updatedAt, waitingFor: 'ana@example.com',
    ask: { presentation: 'in_app', approver: 'ana@example.com', label: 'Send it?', approves: 'approval',
      context: [{ block: 'text', text: 'Ready to print' }], controls: [{ id: 'continue', label: 'Approve', note_required: false }] },
  })
  mount()
  expect(await screen.findByRole('heading', { name: 'Waiting for ana' })).toBeTruthy()
  expect(screen.getByText('Ready to print')).toBeTruthy()
  expect(screen.queryByRole('button')).toBeNull()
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
  const steps = Array.from((await screen.findByRole('region', { name: 'Progress' })).querySelectorAll('ol > li'))
  expect(steps.map((one) => one.textContent)).toEqual([
    'Count wordsFinishedWords12', 'Check buildFinishedTry 1: BuildQUEUE', 'Send digestSkippedNot needed this time.', 'Close issueNot reached',
  ])
})

it('keeps the long texts of a list apart under the name of the value', async () => {
  getRun.mockResolvedValue({
    ...failed,
    steps: [{ ...step, name: 'review', gave: { teams: ['design', 'security'], findings: ['# One\n\nAll good.', '# Two\n\nA bug.'] } }],
  })
  mount()
  const steps = await screen.findByRole('region', { name: 'Progress' })
  expect(steps.querySelector('dd')?.textContent).toBe('design, security')
  const findings = steps.querySelector('dd ul')!
  expect(screen.getByText('Findings')).toBeTruthy()
  expect(Array.from(findings.querySelectorAll('h1')).map((title) => title.textContent)).toEqual(['One', 'Two'])
})

it('names the failed step in the alert and shows the reason only there', async () => {
  getRun.mockResolvedValue({
    ...failed, steps: [{ ...step, name: 'send_digest', state: 'failed', error: 'the disk is full' }],
  })
  mount()
  const steps = await screen.findByRole('region', { name: 'Progress' })
  expect(steps.textContent).toContain('Stopped here')
  expect(screen.getByText('Stopped at “Send digest”')).toBeTruthy()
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
  fireEvent.click(await screen.findByRole('button', { name: 'Try again' }))
  await waitFor(() => expect(location.history.at(-1)).toBe('/runs/run-2'))
})

it('opens the new run after a person continues a run on the changed file', async () => {
  getRun.mockResolvedValue({ ...failed, canContinue: true })
  vi.mocked(api.continueRun).mockResolvedValue({ run: 'run-2', message: '**Digest** continues on the current file.' })
  const location = mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Continue on the current file' }))
  await waitFor(() => expect(location.history.at(-1)).toBe('/runs/run-2'))
  expect(api.continueRun).toHaveBeenCalledWith('run-1')
})

it('says why a run cannot continue on the changed file', async () => {
  const reason = "Run run-1 cannot continue on the current file: the workflow has the new input 'topic'."
  getRun.mockResolvedValue({ ...failed, canContinue: true })
  vi.mocked(api.continueRun).mockRejectedValue(new ApiError(reason, 409, null))
  mount()
  const button = await screen.findByRole('button', { name: 'Continue on the current file' })
  fireEvent.click(button)
  expect((await screen.findByText(reason)).getAttribute('role')).toBe('alert')
  expect((button as HTMLButtonElement).disabled).toBe(false)
})

it('offers only a retry while the file of the run is the same', async () => {
  getRun.mockResolvedValue(failed)
  mount()
  expect(await screen.findByRole('button', { name: 'Try again' })).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Continue on the current file' })).toBeNull()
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
  expect((await screen.findByRole('alert')).textContent).toContain('This work is not here')
})

it('shows the reason as the workflow wrote it and links a retry already underway', async () => {
  getRun.mockResolvedValue({ ...failed, retried: 'second', run: { ...failed.run, failure: 'No model number was given.' } })
  mount()
  expect(await screen.findByText('No model number was given.')).toBeTruthy()
  expect(screen.getByText('Open the new one').getAttribute('href')).toBe('/runs/second')
  expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
})

it('shows answers beside the question and explains a skipped step', async () => {
  getRun.mockResolvedValue({ ...failed, run: { ...failed.run, state: 'finished' },
    steps: [{ ...step, name: 'confirm' }, { ...step, name: 'print', state: 'skipped' }],
    inputs: { paper: false }, conditions: { print: '{{ workflow.paper }}' },
    answers: { confirm: [{ action: 'continue', label: 'Which day?', items: [['Which day?', 'Friday']],
      approval: false, note: null, username: 'ana@example.com', time: failed.run.updatedAt }] },
  })
  mount()
  expect(await screen.findByText('Which day?')).toBeTruthy()
  expect(screen.getByText('Friday')).toBeTruthy()
  expect(screen.getByText(/Answered by ana/)).toBeTruthy()
  expect(screen.getByText('Starts only when “Paper” is on. It was off.')).toBeTruthy()
})

it('shows choice labels and separates missing inputs from false and zero', async () => {
  getRun.mockResolvedValue({ ...failed, run: { ...failed.run, state: 'finished' },
    inputs: { copies: 0, send: false, paper: 'card_stock', note: null, attachments: [] },
    choices: { paper: { card_stock: 'Card stock' } },
  })
  mount()
  const details = await screen.findByRole('region', { name: 'Details' })
  expect(details.textContent).toContain('Copies0SendNoPaperCard stock')
  expect(details.textContent).toContain('Not filled in: Note and Attachments')
})

it('starts another run in one click when the workflow still has no inputs', async () => {
  getRun.mockResolvedValue({ ...failed, canStart: true, run: { ...failed.run, app: '', kind: 'digest', state: 'finished', failure: null } })
  vi.mocked(api.readWorkflow).mockResolvedValue({
    start: { blocks: [{ block: 'form', fields: [], action: { operation: 'start', arguments: {} } }] },
    operations: [{ id: 'start', method: 'POST', path: '/api/workflows/digest/start' }],
  } as unknown as WorkflowDetail)
  vi.mocked(api.callOperation).mockResolvedValue({ id: 'run-2', message: '**Digest** started.' })
  const location = mount()
  const start = await screen.findByRole('button', { name: 'Start another' })
  expect(start.classList.contains('druks-button--primary')).toBe(false)
  fireEvent.click(start)
  await waitFor(() => expect(location.history.at(-1)).toBe('/runs/run-2'))
  expect(api.callOperation).toHaveBeenCalledWith('POST', '/api/workflows/digest/start', {})
})

it('offers to reconnect only for the run that lost its sign-in', async () => {
  getRun.mockResolvedValue({ ...failed, canRetry: true, run: { ...failed.run, app: '', kind: 'digest',
    failure: "OAuth refresh for 'gmail' failed: credentials revoked" } })
  vi.mocked(api.readWorkflow).mockResolvedValue({
    runs: [{ id: 'run-1' }], reconnect: { slug: 'gmail', title: 'Gmail' }, problems: [],
  } as unknown as WorkflowDetail)
  mount()
  const link = await screen.findByRole('link', { name: 'Connect Gmail' })
  expect(link.getAttribute('href')).toBe('/api/oauth/gmail/connect?next=%2Fworkflows%2Fdigest')
  expect(link.classList.contains('druks-button--primary')).toBe(true)
  expect(screen.getByRole('button', { name: 'Try again' }).classList.contains('druks-button--primary')).toBe(false)
})
