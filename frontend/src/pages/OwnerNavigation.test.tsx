import { onlineManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Route, Router } from 'wouter'
import { memoryLocation } from 'wouter/memory-location'

import { ApiError, subjectApi } from '../api/client'
import { useSSE } from '../api/sse'
import type { RunSummary, SubjectResponse } from '../api/types'
import { buildApi, type WorkItemDetail } from '../apps/software_factory/api'
import { WorkItemPage } from '../apps/software_factory/WorkItemPage'
import { SubjectPage } from './SubjectPage'

vi.mock('../api/sse', () => ({ useSSE: vi.fn() }))
vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  // The decision controls read the run's app pages from the roster.
  api: { listApps: vi.fn(async () => []) },
  subjectApi: {
    read: vi.fn(),
    stream: vi.fn((...address: string[]) => `/stream/${address.join('/')}`),
    transcriptBase: vi.fn(() => '/transcript'),
  },
}))
vi.mock('../apps/software_factory/api', () => ({
  buildApi: { workItem: vi.fn(), subjectStreamUrl: vi.fn((id: number) => `/stream/${id}`) },
}))
vi.mock('../druksui/GateControls', () => ({
  GateControls: ({ run, expected }: { run: string; expected?: string }) => (
    <div data-testid="gate">{JSON.stringify({ run, expected })}</div>
  ),
}))
vi.mock('../components/RunControls', () => ({
  CancelRun: () => null,
  RetryRun: () => <button>Retry run</button>,
}))
vi.mock('../components/RunTranscript', () => ({ RunTranscript: () => <div>Transcript</div> }))

const run = (id: string): RunSummary => ({
  id,
  app: 'notes',
  kind: 'notes.summarize',
  label: id,
  retryFrom: null,
  state: 'parked',
  gate: 'review',
  inputRequest: { presentation: 'in_app', controls: [{ id: 'approve', label: 'Approve', note_required: false }] },
  createdAt: '2026-09-01T00:00:00Z',
  updatedAt: '2026-09-01T00:00:00Z',
  accountUsername: 'operator',
  agentCalls: [],
})
const status: SubjectResponse['status'] = {
  state: 'parked',
  run: 'newer',
  kind: 'notes.summarize',
  label: 'Summarize',
  canRetry: false,
  agent: null,
  gate: 'review',
  failure: null,
  reason: null,
  triggeredAt: null,
  accountUsername: 'operator',
  phase: null,
  phaseEndsAt: null,
}
const subject: SubjectResponse = {
  summary: { id: '7', key: 'A note' },
  status,
  timeline: [run('older'), run('newer')],
}
const item: WorkItemDetail = {
  ...subject,
  summary: {
    id: '7',
    key: 'A task',
    title: 'A task',
    source: 'linear',
    repo: 'org/repo',
    projectName: 'Project',
    ticketKey: 'DRU-7',
    resolution: null,
    createdAt: '2026-09-01T00:00:00Z',
    updatedAt: '2026-09-01T00:00:00Z',
    links: { repo: 'https://example.invalid/repo' },
  },
}

const address = { subject: '/notes/note', work: '/software_factory/work-items' }
const read = { subject: vi.mocked(subjectApi.read), work: vi.mocked(buildApi.workItem) }
const missing = new ApiError('Druks has no such row.', 404, null)

function mount(page: 'subject' | 'work', path: string) {
  const location = memoryLocation({ path })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } })
  render(
    <QueryClientProvider client={client}>
      <Router hook={location.hook}>
        {page === 'subject' ? <SubjectPage app="notes" /> : (
          <Route path={`${address.work}/:id`}>
            {({ id }) => <WorkItemPage workItemId={Number.parseInt(id)} />}
          </Route>
        )}
      </Router>
    </QueryClientProvider>,
  )
  return Object.assign(location, { client })
}

/** What the page gave to its stream on the last render. */
const stream = () => vi.mocked(useSSE).mock.lastCall![1]
const breakStream = () => act(() => stream().onError!(new Event('error')))
const idle = (client: QueryClient) => waitFor(() => expect(client.isFetching()).toBe(0))
beforeEach(() => {
  vi.mocked(subjectApi.read).mockResolvedValue(subject)
  vi.mocked(buildApi.workItem).mockResolvedValue(item)
})
afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe('owner navigation', () => {
  it.each(['', '?run=newer'])('keeps the newest transcript collapsed on load: %s', async (query) => {
    vi.mocked(subjectApi.read).mockResolvedValue({
      ...subject,
      timeline: [{
        ...run('newer'),
        agentCalls: [{
          id: 'call-1', agent: 'summarize', label: 'Summarize', status: 'succeeded',
          accountUsername: 'operator', startedAt: '2026-09-01T00:00:00Z',
        }],
      }],
    })
    mount('subject', `/notes/note/7${query}`)

    const toggle = await screen.findByRole('button', { name: /transcript/ })
    expect(toggle.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByText('Transcript')).toBeNull()
    expect(screen.getByTestId('gate')).toBeTruthy()

    fireEvent.click(toggle)
    expect(screen.getByText('Transcript')).toBeTruthy()
    expect(toggle.getAttribute('aria-expanded')).toBe('true')
    fireEvent.click(toggle)
    expect(screen.queryByText('Transcript')).toBeNull()
  })

  it('keeps an open transcript through a failed read and the read after it', async () => {
    const timeline: RunSummary[] = [{
      ...run('newer'),
      agentCalls: [{
        id: 'call-1', agent: 'summarize', label: 'Summarize', status: 'succeeded',
        accountUsername: 'operator', startedAt: '2026-09-01T00:00:00Z',
      }],
    }]
    read.subject.mockResolvedValue({ ...subject, timeline })
    const { client } = mount('subject', '/notes/note/7')
    const toggle = await screen.findByRole('button', { name: /transcript/ })
    fireEvent.click(toggle)

    read.subject.mockRejectedValue(new Error('offline'))
    breakStream()
    await idle(client)
    expect(screen.getByText('Transcript')).toBeTruthy()

    read.subject.mockResolvedValue({ ...subject, summary: { id: '7', key: 'A longer note' }, timeline })
    breakStream()
    expect(await screen.findByText('A longer note')).toBeTruthy()
    expect(screen.getByRole('button', { name: /transcript/ })).toBe(toggle)
    expect(screen.getByText('Transcript')).toBeTruthy()
  })

  it.each(['subject', 'work'] as const)(
    'keeps the %s owner through a stream error with a failed read, and shows the next snapshot',
    async (page) => {
      const { client } = mount(page, `${address[page]}/7`)
      const [gate] = await screen.findAllByTestId('gate')

      read[page].mockRejectedValue(new Error('offline'))
      breakStream()
      await idle(client)
      expect(read[page]).toHaveBeenCalledTimes(3)

      const fixture = page === 'subject' ? subject : item
      const summary = { ...fixture.summary, key: 'A longer text', title: 'A longer text' }
      act(() => stream().handlers.snapshot!({ ...fixture, summary }))
      expect((await screen.findAllByText('A longer text')).length).toBeGreaterThan(0)
      expect(screen.getAllByTestId('gate')[0]).toBe(gate)
      expect(stream().enabled).toBe(true)
    },
  )

  it.each(['subject', 'work'] as const)(
    'says in the %s owner that a missing row does not exist, and stops asking',
    async (page) => {
      read[page].mockRejectedValue(missing)
      const { client } = mount(page, `${address[page]}/7`)
      expect(await screen.findByText(/does not exist/)).toBeTruthy()
      expect(stream().enabled).toBe(false)

      act(() => {
        onlineManager.setOnline(false)
        onlineManager.setOnline(true)
      })
      await idle(client)
      expect(read[page]).toHaveBeenCalledTimes(1)
    },
  )

  it.each(['subject', 'work'] as const)(
    'drops a loaded row in the %s owner when its stream says that it is gone, and not the row of another address',
    async (page) => {
      const location = mount(page, `${address[page]}/7`)
      await screen.findAllByTestId('gate')

      act(() => stream().handlers.gone!({}))
      expect(screen.getByText(/does not exist/)).toBeTruthy()
      expect(screen.queryByTestId('gate')).toBeNull()
      expect(stream().enabled).toBe(false)

      await act(() => location.navigate(`${address[page]}/8`))
      expect((await screen.findAllByTestId('gate')).length).toBeGreaterThan(0)
      expect(stream().enabled).toBe(true)
      expect(read[page]).toHaveBeenCalledTimes(2)

      await act(() => location.navigate(`${address[page]}/7`))
      expect(screen.getByText(/does not exist/)).toBeTruthy()
      expect(stream().enabled).toBe(false)
    },
  )

  it.each(['subject', 'work'] as const)(
    'drops a loaded row in the %s owner when a later read answers 404',
    async (page) => {
      mount(page, `${address[page]}/7`)
      await screen.findAllByTestId('gate')

      read[page].mockRejectedValue(missing)
      breakStream()
      expect(await screen.findByText(/does not exist/)).toBeTruthy()
      expect(screen.queryByTestId('gate')).toBeNull()
      expect(read[page]).toHaveBeenCalledTimes(2)
      expect(stream().enabled).toBe(false)
    },
  )

  it.each(['subject', 'work'] as const)(
    'opens an external request from an Activity link in the %s owner',
    async (page) => {
      const timeline: RunSummary[] = [{
        ...run('external'),
        inputRequest: {
          presentation: 'external',
          label: 'Review implementation on GitHub: PR #42',
          url: 'https://github.com/org/repo/pull/42',
        },
      }]
      vi.mocked(subjectApi.read).mockResolvedValue({ ...subject, timeline })
      vi.mocked(buildApi.workItem).mockResolvedValue({ ...item, timeline })
      mount(page, `${page === 'subject' ? '/notes/note/7' : '/software_factory/work-items/7'}?run=external&parkedAt=round`)

      expect(await screen.findByText(/Review implementation on GitHub: PR #42/)).toBeTruthy()
      expect(screen.getByRole('link', { name: /Open (request|review)/ }).getAttribute('href')).toBe('https://github.com/org/repo/pull/42')
      expect(screen.queryByTestId('gate')).toBeNull()
      expect(screen.queryByRole('alert')).toBeNull()
      expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
    },
  )

  it('uses the work item PR for a retained external ask without a URL', async () => {
    vi.mocked(buildApi.workItem).mockResolvedValue({
      ...item,
      summary: { ...item.summary, links: { ...item.summary.links, pr: 'https://github.com/org/repo/pull/42' } },
      timeline: [{ ...run('external'), inputRequest: { presentation: 'external' } }],
    })
    mount('work', '/software_factory/work-items/7?run=external&parkedAt=round')
    expect((await screen.findByRole('link', { name: /Open review/ })).getAttribute('href')).toBe('https://github.com/org/repo/pull/42')
    expect(screen.queryByTestId('gate')).toBeNull()
  })

  it('does not link an external request to a script URL', async () => {
    vi.mocked(subjectApi.read).mockResolvedValue({
      ...subject,
      timeline: [{ ...run('external'), inputRequest: { presentation: 'external', label: 'External review', url: 'javascript:alert(1)' } }],
    })
    mount('subject', '/notes/note/7?run=external&parkedAt=round')
    await screen.findByText(/External review/)
    expect(screen.queryByRole('link', { name: /Open request/ })).toBeNull()
    expect(screen.queryByTestId('gate')).toBeNull()
  })

  it.each(['failed', 'cancelled'] as const)(
    'offers retry only for a failed run: %s',
    async (state) => {
      vi.mocked(subjectApi.read).mockResolvedValue({
        ...subject,
        timeline: [{ ...run('stopped'), state, inputRequest: null }],
      })
      mount('subject', '/notes/note/7?run=stopped')
      await screen.findByText(state, { exact: true })
      expect(Boolean(screen.queryByRole('button', { name: 'Retry run' }))).toBe(state === 'failed')
    },
  )
  it('offers retry for a failed run when a run of another workflow is newer', async () => {
    vi.mocked(subjectApi.read).mockResolvedValue({
      ...subject,
      timeline: [
        { ...run('review'), kind: 'reviews.review', state: 'failed', inputRequest: null },
        { ...run('summary'), state: 'running', inputRequest: null },
      ],
    })
    mount('subject', '/notes/note/7')
    expect(await screen.findByRole('button', { name: 'Retry run' })).toBeTruthy()
  })
  it.each(['subject', 'work'] as const)(
    'selects the requested older run in the %s owner and preserves the exact round',
    async (page) => {
      const path = page === 'subject' ? '/notes/note/7' : '/software_factory/work-items/7'
      const location = mount(
        page,
        `${path}?${new URLSearchParams({ run: 'older', parkedAt: '2026-09-01T12:34:56.123456Z' })}`,
      )
      const gates = () => screen.getAllByTestId('gate').map((gate) => JSON.parse(gate.textContent!))
      await waitFor(() =>
        expect(gates()).toContainEqual({ run: 'older', expected: '2026-09-01T12:34:56.123456Z' }),
      )
      await act(() => location.navigate(`${path}?run=newer&parkedAt=later`))
      await waitFor(() => expect(gates()).toContainEqual({ run: 'newer', expected: 'later' }))
      expect(gates().find((gate) => gate.run === 'older')?.expected).toBeUndefined()
    },
  )

  it.each(['subject', 'work'] as const)(
    'does not send an unknown %s run\'s round to another review',
    async (page) => {
      mount(
        page,
        `${page === 'subject' ? '/notes/note/7' : '/software_factory/work-items/7'}?run=missing&parkedAt=old`,
      )
      expect(await screen.findByText(/This run does not belong/)).toBeTruthy()
      for (const gate of screen.queryAllByTestId('gate'))
        expect(JSON.parse(gate.textContent!).expected).toBeUndefined()
    },
  )

  it('keeps the work item view when an answer drops the round from the address', async () => {
    const path = '/software_factory/work-items/7?run=newer'
    const location = mount('work', `${path}&parkedAt=round`)
    const gate = await screen.findByTestId('gate')
    await act(() => location.navigate(path))
    expect(screen.getByTestId('gate')).toBe(gate)
  })

  it('restores the URL run after manual selection and query-only Back navigation', async () => {
    const path = '/software_factory/work-items/7'
    const first = `${path}?run=older`
    const location = mount('work', first)
    await screen.findByTestId('gate')
    fireEvent.click(screen.getByRole('button', { name: 'Select newer run newer' }))
    expect(JSON.parse(screen.getByTestId('gate').textContent!).run).toBe('newer')
    await act(() => location.navigate(`${path}?run=newer`))
    await act(() => location.navigate(first))
    expect(JSON.parse(screen.getByTestId('gate').textContent!).run).toBe('older')
  })

  it('decodes a subject identity exactly once', async () => {
    mount('subject', '/notes/note/a%2520b%2Fc%3F%23%C3%A9')
    await waitFor(() => expect(subjectApi.read).toHaveBeenCalledWith('notes', 'note', 'a%20b/c?#é'))
  })

  it('shows malformed subject addresses without calling the API', async () => {
    mount('subject', '/notes/note/%')
    expect(await screen.findByRole('alert')).toBeTruthy()
    expect(subjectApi.read).not.toHaveBeenCalled()
  })

  it('does not label a failed retained request as current', async () => {
    vi.mocked(buildApi.workItem).mockResolvedValue({
      ...item,
      timeline: [
        {
          ...run('failed'),
          state: 'failed',
          failure: 'Stopped',
          inputRequest: { presentation: 'external' },
        },
      ],
    })
    mount('work', '/software_factory/work-items/7?run=failed')
    expect((await screen.findAllByText('Stopped')).length).toBeGreaterThan(0)
    expect(screen.queryByText('needs you')).toBeNull()
    expect(screen.queryByTestId('gate')).toBeNull()
  })
})
