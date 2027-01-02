import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Route, Router, Switch } from 'wouter'
import { memoryLocation } from 'wouter/memory-location'

import { api, ApiError } from '../api/client'
import { useSSE } from '../api/sse'
import type { App, Block, Gate, Link, PageSnapshot, RunDetail, RunSummary, SubjectStatus } from '../api/types'
import { registerInstalledApps } from '../apps/installed'
import { getAppUI } from '../apps/registry'
import { inboxWaitingQuery } from '../lib/inbox'
import { ActionMessageProvider } from '../components/MessageBar'
import { AppPage } from './AppPage'
import { followedSubjects, mergeRegions } from './pages'

vi.mock('../api/client', async () => {
  const real = await vi.importActual<typeof import('../api/client')>('../api/client')
  const stubs = {
    listApps: vi.fn(), readPage: vi.fn(), getGate: vi.fn(), retryRun: vi.fn(), getRun: vi.fn(), cancelRun: vi.fn(),
    artifact: vi.fn(),
  }
  return { ApiError: real.ApiError, subjectApi: real.subjectApi, api: stubs }
})
vi.mock('../api/sse', () => ({ useSSE: vi.fn() }))

const listApps = vi.mocked(api.listApps)
const readPage = vi.mocked(api.readPage)
const getRun = vi.mocked(api.getRun)
const sse = vi.mocked(useSSE)

afterEach(() => {
  cleanup()
  // A queued one-shot answer must not leak into the next test.
  listApps.mockReset()
  readPage.mockReset()
  vi.mocked(api.retryRun).mockReset()
  vi.mocked(api.getGate).mockReset()
  getRun.mockReset()
  vi.mocked(api.cancelRun).mockReset()
  sse.mockReset()
  window.history.replaceState(null, '', '/')
})

const ROSTER = [
  {
    name: 'field_notes',
    icon: 'notebook',
    description: '',
    builtin: false,
    subjectTypes: ['note'],
    hasFrontend: false,
    hasAppFile: false,
    navigation: [],
    operations: [],
    pages: [{
      name: 'note',
      label: 'note',
      path: '/field_notes/notes/{note_id}',
      parent: '',
      subjectType: '',
      order: 0,
    }],
  },
] as App[]

const NOTE_7 = { subjectApp: 'field_notes', subjectType: 'note', subjectId: '7' }

function region(name: string, text: string, follows = NOTE_7): Block {
  return {
    block: 'section',
    title: 'Decision',
    name,
    controls: [],
    follows,
    blocks: [{ block: 'text', text }],
  }
}

function snapshot(blocks: Block[], follows: PageSnapshot['follows'] = null): PageSnapshot {
  return { title: 'Note 7', description: '', controls: [], blocks, follows }
}

describe('followedSubjects', () => {
  it('collects the page and every region, once per subject', () => {
    const page = snapshot(
      [
        region('decision', 'waiting'),
        { block: 'card', title: '', description: '', controls: [], blocks: [region('nested', 'also')] },
        region('other', 'another', { subjectApp: 'field_notes', subjectType: 'note', subjectId: '9' }),
      ],
      { subjectApp: 'field_notes', subjectType: 'note', subjectId: '7' },
    )

    expect(followedSubjects(page)).toEqual([
      { subjectApp: 'field_notes', subjectType: 'note', subjectId: '7' },
      { subjectApp: 'field_notes', subjectType: 'note', subjectId: '9' },
    ])
  })

  it('finds nothing on a page that follows nothing', () => {
    expect(followedSubjects(snapshot([{ block: 'text', text: 'static' }]))).toEqual([])
  })
})

describe('mergeRegions', () => {
  it('replaces only the followed region', () => {
    const stable: Block = { block: 'text', text: 'outside the region' }
    const previous = snapshot([stable, region('decision', 'waiting')])
    const fresh = snapshot([{ block: 'text', text: 'changed' }, region('decision', 'answered')])

    const merged = mergeRegions(previous, fresh, NOTE_7)

    expect(merged.blocks[0]).toBe(stable)
    expect(merged.blocks[1]).toEqual(region('decision', 'answered'))
    expect(merged.title).toBe(previous.title)
  })

  it('replaces a region nested inside a card', () => {
    const previous = snapshot([
      { block: 'card', title: 'Run', description: '', controls: [], blocks: [region('decision', 'waiting')] },
    ])
    const fresh = snapshot([
      { block: 'card', title: 'Run', description: '', controls: [], blocks: [region('decision', 'answered')] },
    ])

    const merged = mergeRegions(previous, fresh, NOTE_7)

    const card = merged.blocks[0] as Extract<Block, { block: 'card' }>
    expect(card.blocks[0]).toEqual(region('decision', 'answered'))
  })

  it('replaces the whole page when the page itself follows', () => {
    const previous = snapshot([{ block: 'text', text: 'old' }], { subjectApp: 'field_notes', subjectType: 'note', subjectId: '7' })
    const fresh = snapshot([{ block: 'text', text: 'new' }], { subjectApp: 'field_notes', subjectType: 'note', subjectId: '7' })

    expect(mergeRegions(previous, fresh, NOTE_7)).toBe(fresh)
  })
})

function renderPage(first: PageSnapshot, query = '') {
  listApps.mockResolvedValue(ROSTER)
  readPage.mockResolvedValue(first)
  // A retry reads the address of the browser.
  window.history.replaceState(null, '', `/field_notes/notes/7${query}`)
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <Router>
        <ActionMessageProvider><AppPage app="field_notes" page="note" /></ActionMessageProvider>
      </Router>
    </QueryClientProvider>,
  )
  return queryClient
}

function fireSnapshot() {
  const [, options] = sse.mock.calls.at(-1)!
  return act(async () => {
    await options.handlers.snapshot!({})
  })
}

describe('a row header', () => {
  function row(facts: Partial<SubjectStatus>, description = '') {
    return {
      ...snapshot([]),
      description,
      status: {
        value: 'subject_status',
        working: 'Working',
        default: '',
        subject: NOTE_7,
        status: {
          state: 'running',
          kind: 'field_notes.plan',
          label: 'Make roadmap',
          run: '1',
          agent: null,
          gate: null,
          failure: null,
          reason: null,
          triggeredAt: new Date().toISOString(),
          accountUsername: null,
          phase: null,
          phaseEndsAt: null,
          canRetry: false,
          ...facts,
        },
      },
    } satisfies PageSnapshot
  }

  function overview(facts: Partial<SubjectStatus>): PageSnapshot {
    const page = row(facts)
    return {
      ...page,
      blocks: [{ block: 'gate_controls', subject: NOTE_7, status: page.status.status }],
    }
  }

  it.each([
    [null, null, 'Won'],
    ['finished', null, 'Won'],
    ['parked', 'review', 'Needs you'],
    ['failed', null, 'Failed'],
  ] as const)('for the state %s and the gate %s, shows "%s" in the header and the cell', async (state, gate, words) => {
    const page = row({ state, gate })
    const status = { ...page.status, default: 'Won' }
    renderPage({
      ...page,
      status,
      blocks: [{
        block: 'table', title: '',
        columns: [{ label: 'Lead', align: 'start' }, { label: 'Status', align: 'start' }],
        rows: [{
          cells: [{ value: 'text', text: 'One', description: '', link: null, image: null }, status],
          group: '', detail: '', key: '',
        }],
        empty: null, select: '', actions: [],
      }],
    })

    const heading = await screen.findByRole('heading', { name: /Note 7/ })
    const badge = within(heading.parentElement!).getByText(words)
    if (words === 'Won') expect(badge.className).toBe('dui-status dui-status-neutral')
    expect(screen.getByRole('cell').textContent).toBe(words)
  })

  it('keeps the description beside a linked state of a listed row', async () => {
    const link: Link = {
      block: 'link', label: '', page: '', url: '', arguments: {}, tone: 'default',
      subject: { subjectApp: 'field_notes', subjectType: 'reply', subjectId: '4' },
    }
    const page = row({ state: 'finished' }, 'Quote requested')
    renderPage({
      ...page,
      status: { ...page.status, default: 'Won' },
      blocks: [{
        block: 'table', title: '',
        columns: [{ label: 'Lead', align: 'start' }],
        rows: [{
          cells: [{
            value: 'text', isTitle: true, text: 'One', description: 'Quote requested', link: null, image: null,
            related: [{ value: 'status', label: 'Quote failed', tone: 'danger', link }],
          }],
          group: '', detail: '', key: '',
        }],
        empty: null, select: '', actions: [],
      }],
    })
    const cell = within(await screen.findByRole('rowheader'))
    expect(cell.getByText('Quote requested')).toBeTruthy()
    expect(within(screen.getByRole('heading', { name: /Note 7/ }).parentElement!).getByText('Won')).toBeTruthy()
    expect(cell.getByRole('link', { name: 'Quote failed' }).getAttribute('href')).toBe('/field_notes/reply/4')
  })

  it('links the address of an editable field while the form shows its values', async () => {
    const address = 'https://example.org/desk'
    renderPage(snapshot([{
      block: 'form', title: 'Details', description: '', submit: 'button', layout: 'inplace', extraActions: [],
      fields: [{
        field: 'text', label: 'Address', name: 'address', value: address, placeholder: '', helpText: '', isRequired: false,
      }],
      action: {
        block: 'action', label: 'Save', operation: 'edit_product', arguments: { row_id: '7' },
        fields: [], tone: 'default', link: null, confirm: '', refresh: 'page',
      },
    }]))

    const link = await screen.findByRole('link', { name: `${address} (opens in a new tab)` })
    expect(link.getAttribute('href')).toBe(address)
    expect(link.getAttribute('target')).toBe('_blank')
  })

  it('shows the reason and the time the workflow failed', async () => {
    const finishedAt = '2024-01-03T05:30:00Z'
    renderPage(overview({ state: 'failed', failure: 'The file is missing.', finishedAt, canRetry: true }))

    const title = await screen.findByRole('heading', { name: 'Make roadmap failed' })
    const card = title.closest('section')!
    expect(within(card).getByText('The file is missing.')).toBeTruthy()
    expect(within(card).getByText('Wed 3 Jan 2024, 05:30').getAttribute('datetime')).toBe(finishedAt)
    expect(within(card).getAllByRole('button').map((button) => button.textContent)).toEqual(['Make roadmap again'])
    expect(card.textContent).not.toMatch(/\brun\b/i)
    expect(api.getGate).not.toHaveBeenCalled()
  })

  it.each([
    ['failed', 'The file is missing.', 'The file is missing.'],
    ['failed', null, 'Druks did not record a reason.'],
    ['cancelled', 'Wrong file.', 'Wrong file.'],
    ['cancelled', null, null],
  ] as const)('explains %s with reason %s when the person cannot retry', async (state, failure, reason) => {
    renderPage(overview({ state, failure }))

    const title = await screen.findByRole('heading', { name: state === 'failed' ? 'Make roadmap failed' : 'Stopped' })
    const card = within(title.closest('section')!)
    if (reason) expect(card.getByText(reason)).toBeTruthy()
    else expect(title.closest('section')!.querySelector('p')).toBeNull()
    expect(card.queryByRole('button')).toBeNull()
  })

  it('starts the failed workflow again and refreshes the header and card with the reply', async () => {
    renderPage(overview({ state: 'failed', run: 'failed-work', canRetry: true }))
    const button = await screen.findByRole('button', { name: 'Make roadmap again' })
    readPage.mockResolvedValue(overview({ state: 'scheduled', run: 'next' }))
    vi.mocked(api.retryRun).mockResolvedValue({ run: 'next', message: '**Make roadmap** started again.' })
    fireEvent.click(button)

    const bar = await screen.findByRole('status')
    expect(api.retryRun).toHaveBeenCalledWith('failed-work')
    expect(bar.textContent).toBe('Make roadmap started again.')
    expect(bar.querySelector('strong')?.textContent).toBe('Make roadmap')
    expect(await screen.findByText('Working')).toBeTruthy()
    expect(screen.queryByText('Make roadmap failed')).toBeNull()
    expect(screen.queryByText('Make roadmap again')).toBeNull()
  })

  it('keeps the failure and shows the refusal when the conversation was deleted', async () => {
    renderPage(overview({ state: 'failed', canRetry: true }))
    const message = 'The conversation was deleted. Start a task from another chat.'
    vi.mocked(api.retryRun).mockRejectedValue(new ApiError(message, 409, message, 'CONVERSATION_DELETED'))
    fireEvent.click(await screen.findByRole('button', { name: 'Make roadmap again' }))

    expect((await screen.findByRole('alert')).textContent).toBe(message)
    expect(screen.getByText('Failed')).toBeTruthy()
    expect(screen.getByText('Make roadmap failed')).toBeTruthy()
  })

  it.each(['RUN_NOT_FAILED', 'RUN_NOT_LATEST', 'SUBJECT_BUSY'])('reports a restart and reads the page after %s', async (code) => {
    renderPage(overview({ state: 'failed', run: 'failed-work', canRetry: true }))
    const button = await screen.findByRole('button', { name: 'Make roadmap again' })
    readPage.mockResolvedValue(overview({ state: 'scheduled', run: 'next' }))
    vi.mocked(api.retryRun).mockRejectedValue(new ApiError('Conflict', 409, null, code))
    fireEvent.click(button)

    expect((await screen.findByRole('alert')).textContent).toBe('This workflow already started again.')
    expect(await screen.findByText('Working')).toBeTruthy()
    expect(screen.queryByText('Make roadmap again')).toBeNull()
  })

  describe('with a run in the address', () => {
    function runDetail(run: Partial<RunSummary>, results: Partial<RunDetail> = {}): RunDetail {
      return {
        subject: { app: 'field_notes', type: 'note', id: '7' },
        run: {
          id: 'selected', app: 'field_notes', kind: 'field_notes.summarize', label: 'Summarize', retryFrom: null,
          state: 'failed', failure: null, gate: null, createdAt: '2026-12-20T10:00:00Z',
          updatedAt: '2026-12-20T10:05:00Z', accountUsername: 'op', agentCalls: [], ...run,
        },
        documents: [], texts: {}, steps: [], canContinue: false, ...results,
      }
    }

    const waiting = { state: 'parked', gate: 'review', run: 'question' } as const
    const question: Gate = {
      run: 'question', gate: 'review', parkedAt: '2026-12-20T10:00:00Z', artifact: null,
      ask: { presentation: 'in_app', controls: [{ id: 'approve', label: 'Approve', note_required: false }], questions: [] },
    }

    async function selectedCard() {
      const title = await screen.findByRole('heading', { name: 'Summarize' })
      return title.closest('section')!
    }

    async function workingBox() {
      const words = await screen.findByText('“Summarize” is working. This page updates by itself.')
      return words.closest('section')!
    }

    it('stops that run while another workflow waits, and shows why it stopped', async () => {
      getRun.mockResolvedValue(runDetail({ state: 'running' }))
      vi.mocked(api.getGate).mockResolvedValue(question)
      renderPage(overview(waiting), '?run=selected')
      const box = within(await workingBox())
      expect(screen.getAllByRole('button', { name: 'Stop the work' })).toHaveLength(1)

      fireEvent.click(box.getByRole('button', { name: 'Stop the work' }))
      const dialog = within(screen.getByRole('dialog', { name: 'Stop “Summarize”?' }))
      fireEvent.change(dialog.getByRole('textbox', { name: 'Reason optional' }), { target: { value: 'Wrong file.' } })
      vi.mocked(api.cancelRun).mockResolvedValue({ run: 'selected', result: 'cancelled' })
      getRun.mockResolvedValue(runDetail({ state: 'cancelled', failure: 'Wrong file.' }))
      fireEvent.click(dialog.getByRole('button', { name: 'Stop the work' }))

      const card = within((await screen.findByRole('heading', { name: 'Stopped' })).closest('section')!)
      expect(api.cancelRun).toHaveBeenCalledWith('selected', 'Wrong file.')
      expect(card.getByText('Wrong file.')).toBeTruthy()
      expect(card.queryByRole('button')).toBeNull()
      expect(screen.queryByRole('button', { name: 'Stop the work' })).toBeNull()
      expect(screen.getByRole('button', { name: 'Approve' })).toBeTruthy()
    })

    it('starts the failed run again beside the question of another workflow, and names the new run', async () => {
      getRun.mockImplementation(async (id) => runDetail(
        id === 'selected' ? { failure: 'The file is missing.' } : { id, state: 'running' },
      ))
      vi.mocked(api.getGate).mockResolvedValue(question)
      vi.mocked(api.retryRun).mockResolvedValue({ run: 'next', message: '**Summarize** started again.' })
      renderPage(overview(waiting), '?run=selected')
      const card = within((await screen.findByRole('heading', { name: 'Summarize failed' })).closest('section')!)
      expect(card.getByText('Sun 20 Dec 2026, 10:05').getAttribute('datetime')).toBe('2026-12-20T10:05:00Z')
      expect(card.getByText('The file is missing.')).toBeTruthy()
      expect(await screen.findByRole('button', { name: 'Approve' })).toBeTruthy()
      expect(api.getGate).toHaveBeenCalledWith('question')

      fireEvent.click(card.getByRole('button', { name: 'Summarize again' }))

      expect((await screen.findByRole('status')).textContent).toBe('Summarize started again.')
      expect(api.retryRun).toHaveBeenCalledWith('selected')
      expect(window.location.search).toBe('?run=next')
      expect(await workingBox()).toBeTruthy()
      expect(screen.queryByRole('heading', { name: 'Summarize failed' })).toBeNull()
      expect(screen.getByRole('button', { name: 'Approve' })).toBeTruthy()
    })

    it.each([
      ['cancelled', 'Wrong file.', 'Wrong file.'],
      ['cancelled', null, null],
      ['orphaned', null, null],
    ] as const)('explains a %s run with reason %s and offers no retry', async (state, failure, reason) => {
      getRun.mockResolvedValue(runDetail({ state, failure }))
      vi.mocked(api.getGate).mockResolvedValue(question)
      renderPage(overview(waiting), '?run=selected')

      const section = (await screen.findByRole('heading', { name: 'Stopped' })).closest('section')!
      expect(within(section).getByText('Sun 20 Dec 2026, 10:05')).toBeTruthy()
      if (reason) expect(within(section).getByText(reason)).toBeTruthy()
      else expect(section.querySelector('p')).toBeNull()
      expect(within(section).queryByRole('button')).toBeNull()
    })

    it('puts the new run in the place of the failed run of the row and keeps the rest of the address', async () => {
      getRun.mockImplementation(async (id) => runDetail({ id, state: id === 'next' ? 'running' : 'failed' }))
      const round = new URLSearchParams({ parkedAt: '2026-12-20T10:00:00Z' })
      renderPage(
        overview({ state: 'failed', run: 'failed-work', canRetry: true }),
        `?tag=a%26b&run=failed-work&${round}#facts`,
      )
      const button = await screen.findByRole('button', { name: 'Make roadmap again' })
      readPage.mockResolvedValue(overview({ state: 'scheduled', run: 'next' }))
      vi.mocked(api.retryRun).mockResolvedValue({ run: 'next', message: '**Make roadmap** started again.' })
      fireEvent.click(button)

      expect((await screen.findByRole('status')).textContent).toBe('Make roadmap started again.')
      expect(window.location.search + window.location.hash).toBe('?tag=a%26b&run=next#facts')
    })

    it('keeps the open form and the typed text when a retry changes the address', async () => {
      getRun.mockImplementation(async (id) => runDetail({ id }))
      const page = overview({ state: 'failed', run: 'failed-work', canRetry: true })
      renderPage({
        ...page,
        blocks: [...page.blocks, {
          block: 'form', title: 'Details', description: '', submit: 'button', layout: 'inplace', extraActions: [],
          fields: [{
            field: 'text', label: 'Address', name: 'address', value: 'Rack 3', placeholder: '', helpText: '',
            isRequired: false,
          }],
          action: {
            block: 'action', label: 'Save', operation: 'edit_product', arguments: { row_id: '7' },
            fields: [], tone: 'default', link: null, confirm: '', refresh: 'page',
          },
        }],
      }, '?run=failed-work&edit=1')
      const input = await screen.findByRole<HTMLInputElement>('textbox', { name: 'Address' })
      fireEvent.change(input, { target: { value: 'Rack 4' } })
      vi.mocked(api.retryRun).mockResolvedValue({ run: 'next', message: '**Make roadmap** started again.' })
      fireEvent.click(screen.getByRole('button', { name: 'Make roadmap again' }))

      await waitFor(() => expect(window.location.search).toBe('?run=next&edit=1'))
      expect(screen.getAllByRole('status').map((message) => message.textContent)).toContain('Make roadmap started again.')
      expect(screen.getByRole<HTMLInputElement>('textbox', { name: 'Address' }).value).toBe('Rack 4')
    })

    it('stays at the address of another run after a retry on the card of the row', async () => {
      getRun.mockResolvedValue(runDetail({ state: 'finished' }))
      renderPage(overview({ state: 'failed', run: 'failed-work', canRetry: true }), '?run=selected')
      vi.mocked(api.retryRun).mockResolvedValue({ run: 'next', message: '**Make roadmap** started again.' })
      fireEvent.click(await screen.findByRole('button', { name: 'Make roadmap again' }))

      expect((await screen.findByRole('status')).textContent).toBe('Make roadmap started again.')
      expect(window.location.search).toBe('?run=selected')
    })

    it('offers no retry for the failed run of the row that the person cannot start again', async () => {
      getRun.mockResolvedValue(runDetail({ id: 'failed-work', failure: 'The file is missing.' }))
      renderPage(row({ state: 'failed', run: 'failed-work' }), '?run=failed-work')

      const card = within((await screen.findByRole('heading', { name: 'Summarize failed' })).closest('section')!)
      expect(card.getByText('The file is missing.')).toBeTruthy()
      expect(card.queryByRole('button')).toBeNull()
    })

    it('shows the failure and the retry of the run of the row one time', async () => {
      getRun.mockResolvedValue(runDetail({ id: 'failed-work', failure: 'The file is missing.' }))
      renderPage(
        overview({ state: 'failed', run: 'failed-work', failure: 'The file is missing.', canRetry: true }),
        '?run=failed-work',
      )

      expect(await screen.findAllByText('The file is missing.')).toHaveLength(1)
      await waitFor(() => expect(getRun).toHaveBeenCalledWith('failed-work'))
      expect(screen.getAllByText('The file is missing.')).toHaveLength(1)
      expect(screen.getAllByRole('heading', { name: 'Make roadmap failed' })).toHaveLength(1)
      expect(screen.getAllByRole('button', { name: 'Make roadmap again' })).toHaveLength(1)
      expect(screen.queryByRole('alert')).toBeNull()
    })

    it('shows the question of the row one time, with no alert, when the address names no round', async () => {
      getRun.mockResolvedValue(runDetail({ id: 'question', state: 'parked', gate: 'review' }))
      vi.mocked(api.getGate).mockResolvedValue(question)
      renderPage(overview(waiting), '?run=question')

      const box = (await screen.findByText('“Summarize” waits for an answer.')).closest('section')!
      expect(within(box).getByRole('button', { name: 'Stop the work' })).toBeTruthy()
      expect(await screen.findAllByRole('button', { name: 'Approve' })).toHaveLength(1)
      expect(screen.queryByRole('alert')).toBeNull()
    })

    it('shows what a finished run gave and when it ended', async () => {
      getRun.mockResolvedValue(runDetail({ state: 'finished' }, {
        steps: [{ name: 'count_words', state: 'finished', error: null, agentCalls: [], gave: { words: 12 }, tries: [], runs: [] }],
        texts: { daily_tip: 'Count the words.' },
        documents: [{ id: 'artifact-1', kind: 'markdown', title: 'Solution report', name: 'artifact.md' }],
      }))
      vi.mocked(api.artifact).mockResolvedValue({ kind: 'markdown', title: 'Solution report', content: 'A one-pass hash map.' })
      renderPage(row(waiting), '?run=selected')

      const section = await selectedCard()
      const card = within(section)
      expect(section.querySelector('.dui-section-head .dim')!.textContent).toBe('Finished Sun 20 Dec 2026, 10:05')
      expect(section.querySelector('time')?.getAttribute('datetime')).toBe('2026-12-20T10:05:00Z')
      expect(card.getByRole('region', { name: 'Progress' }).textContent).toContain('Count words')
      expect(card.getByRole('region', { name: 'Daily tip' }).textContent).toContain('Count the words.')
      expect(await card.findByText('A one-pass hash map.')).toBeTruthy()
    })

    it('names a finished run that gave nothing', async () => {
      getRun.mockResolvedValue(runDetail({ state: 'finished' }))
      renderPage(row(waiting), '?run=selected')

      const section = await selectedCard()
      expect(section.querySelector('.dui-section-head .dim')!.textContent).toBe('Finished Sun 20 Dec 2026, 10:05')
      expect(within(section).queryByRole('region')).toBeNull()
    })

    it.each<[string, () => Promise<RunDetail>]>([
      ['of another app', async () => runDetail({ state: 'running', app: 'other_notes' })],
      ['of another row', async () => ({ ...runDetail({ state: 'running' }), subject: { app: 'field_notes', type: 'note', id: '9' } })],
      ['of a row of another record', async () => ({ ...runDetail({ state: 'running' }), subject: { app: 'field_notes', type: 'reply', id: '7' } })],
      ['of the same row of another app', async () => ({ ...runDetail({ state: 'running' }), subject: { app: 'notebook', type: 'note', id: '7' } })],
      ['that Druks does not give', async () => { throw new ApiError('run not found', 404, null) }],
    ])('keeps the row and shows nothing of a run %s', async (_name, read) => {
      getRun.mockImplementation(read)
      renderPage({ ...row({}), blocks: [{ block: 'text', text: 'Saved facts' }] }, '?run=selected')

      expect((await screen.findByRole('alert')).textContent).toBe('This run is unavailable.')
      expect(screen.getByText('Saved facts')).toBeTruthy()
      expect(screen.queryByText(/Summarize/)).toBeNull()
      expect(screen.queryByRole('button', { name: 'Stop the work' })).toBeNull()
    })

    it('reads the run again from Try again after a read that got no answer', async () => {
      getRun.mockRejectedValueOnce(new Error('offline')).mockResolvedValue(runDetail({ state: 'finished' }))
      renderPage(row({}), '?run=selected')

      expect((await screen.findByRole('alert')).textContent).toContain('Druks could not read this run.')
      fireEvent.click(screen.getByRole('button', { name: 'Try again' }))

      expect(within(await selectedCard()).getByText('Finished')).toBeTruthy()
      expect(screen.queryByRole('alert')).toBeNull()
    })

    it('shows only the run that the address names now', async () => {
      getRun.mockImplementation(async (id) => runDetail({ id, label: id === 'first' ? 'Summarize' : 'Translate' }))
      renderPage(row({}), '?run=first')
      await screen.findByRole('heading', { name: 'Summarize failed' })

      await act(async () => { window.history.pushState(null, '', '?run=second') })

      expect(await screen.findByRole('heading', { name: 'Translate failed' })).toBeTruthy()
      expect(screen.queryByRole('heading', { name: 'Summarize failed' })).toBeNull()
    })
  })

  it('stops the working run of the row with the reason that the person gives', async () => {
    renderPage(row({ run: 'work' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Stop the work' }))
    const dialog = within(screen.getByRole('dialog', { name: 'Stop the work?' }))
    fireEvent.change(dialog.getByRole('textbox', { name: 'Reason optional' }), { target: { value: 'Wrong file.' } })
    vi.mocked(api.cancelRun).mockResolvedValue({ run: 'work', result: 'cancelled' })
    fireEvent.click(dialog.getByRole('button', { name: 'Stop the work' }))
    await waitFor(() => expect(api.cancelRun).toHaveBeenCalledWith('work', 'Wrong file.'))

    readPage.mockResolvedValue(overview({ state: 'cancelled', run: 'work', failure: 'Wrong file.' }))
    await fireSnapshot()

    expect(await screen.findByText('Wrong file.')).toBeTruthy()
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('updates the header when the page also follows another subject', async () => {
    const otherSubject = { subjectApp: 'field_notes', subjectType: 'note', subjectId: '9' }
    const page = { ...row({}), follows: otherSubject }
    renderPage(page)
    await screen.findByText('Working')
    expect(sse.mock.calls.map(([url]) => url)).toContain('/api/apps/field_notes/note/9/stream')

    readPage.mockResolvedValue({ ...page, status: row({ state: 'failed' }).status })
    await fireSnapshot()

    expect(await screen.findByText('Failed')).toBeTruthy()
  })

  it('keeps the description under the title while the workflow line shows', async () => {
    renderPage(row({}, 'Ready to review'))

    const description = await screen.findByText('Ready to review')
    expect(description.previousElementSibling?.querySelector('h1')?.textContent).toBe('Note 7')
    expect(description.nextElementSibling?.textContent).toBe('Make roadmap · started just now')
  })

  it('keeps the start time in the header and table while work is parked without a question', async () => {
    const page = row({ state: 'parked' })
    renderPage({
      ...page,
      blocks: [{
        block: 'table',
        title: '',
        columns: [{ label: 'Status', align: 'start' }],
        rows: [{ cells: [page.status], group: '', detail: '', key: '' }],
        empty: null,
        select: '',
        actions: [],
      }],
    })

    expect(await screen.findAllByText(/Make roadmap · started/)).toHaveLength(2)
  })

  it('replaces the working status and start time when the workflow finishes', async () => {
    renderPage(row({ phase: 'queued_for_vm' }))
    const heading = await screen.findByRole('heading', { name: /Note 7/ })
    expect(within(heading.parentElement!).getByText('Working')).toBeTruthy()
    expect(screen.getByText(/Make roadmap · started/).textContent).toBe('Make roadmap · started just now')

    readPage.mockResolvedValue(row({ state: 'finished', finishedAt: '2026-12-22T15:56:00Z' }))
    await fireSnapshot()

    const line = await screen.findByText(/Make roadmap · finished/)
    expect(line.textContent).toBe('Make roadmap · finished 22 December 2026, 15:56')
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('Note 7')
  })

  it.each([
    ['parked', 'review', 'Needs you'],
    ['failed', null, 'Failed'],
  ] as const)('shows a status without a workflow line for a %s run', async (state, gate, label) => {
    renderPage(row({ state, gate, failure: 'Stopped.' }))
    const heading = await screen.findByRole('heading', { name: /Note 7/ })
    expect(within(heading.parentElement!).getByText(label)).toBeTruthy()
    expect(screen.queryByText(/Make roadmap/)).toBeNull()
  })

  it('opens the counted list tab from its URL and links to Overview by id', async () => {
    const pages = [
      { name: 'product', path: '/catalog/product/{row_id}', parent: '', label: 'Overview', subjectType: 'product', order: 0 },
      { name: 'product.peers', path: '/catalog/product/{row_id}/peers', parent: 'product', label: 'Peers', subjectType: '', order: 2 },
      { name: 'product.roadmap', path: '/catalog/product/{row_id}/roadmap', parent: 'product', label: 'Roadmap', subjectType: '', order: 1 },
    ]
    const roster = [{ ...ROSTER[0]!, name: 'catalog', pages, subjectTypes: ['product'] }]
    registerInstalledApps(roster)
    listApps.mockResolvedValue(roster)
    readPage.mockResolvedValue({
      ...snapshot([{
        block: 'table',
        title: 'Peers',
        columns: [{ label: 'Name', align: 'start' }],
        rows: [],
        empty: { block: 'empty_state', title: 'No peers yet.', description: '', controls: [] },
        select: '',
        actions: [],
      }]),
      title: 'getdruks/druks',
      tabCounts: { 'product.peers': 0, 'product.roadmap': 25 },
    })
    const { hook } = memoryLocation({ path: '/catalog/product/7/peers' })
    render(
      <QueryClientProvider client={new QueryClient()}>
        <Router hook={hook}>
          <Switch>
            {getAppUI('catalog')!.routes.map(({ path, render }) => (
              <Route key={path} path={path}>{(params) => render(params as Record<string, string>)}</Route>
            ))}
          </Switch>
        </Router>
      </QueryClientProvider>,
    )

    await screen.findByText('getdruks/druks')
    expect(readPage).toHaveBeenCalledWith('catalog', '/product/7/peers')
    expect(await screen.findByRole('heading', { level: 2, name: 'Peers 0' })).toBeTruthy()
    const tabs = within(await screen.findByRole('navigation', { name: /page tabs/ }))
    expect(tabs.getAllByRole('link').map((tab) => tab.textContent)).toEqual([
      'Overview', 'Roadmap 25', 'Peers 0',
    ])
    expect(tabs.getByRole('link', { current: 'page' }).textContent).toBe('Peers 0')
    expect(screen.getByRole('link', { name: 'Overview' }).getAttribute('href')).toBe('/catalog/product/7')
  })
})

it('rereads only while the page follows the dock, even when the count stays the same', async () => {
  const queryClient = renderPage({
    ...snapshot([{ block: 'text', text: 'Ready' }]),
    isRefreshedWithDock: true,
  })
  await screen.findByText('Ready')
  const counts = { total: 0, byPage: {}, byApp: {} }
  queryClient.setQueryData(inboxWaitingQuery.queryKey, counts)
  expect(readPage).toHaveBeenCalledTimes(1)

  readPage.mockResolvedValue(snapshot([{ block: 'text', text: 'Failed' }]))
  queryClient.setQueryData(inboxWaitingQuery.queryKey, counts)
  await screen.findByText('Failed')
  expect(queryClient.getQueryState(inboxWaitingQuery.queryKey)?.isInvalidated).toBe(false)

  queryClient.setQueryData(inboxWaitingQuery.queryKey, { ...counts, total: 1 })
  expect(readPage).toHaveBeenCalledTimes(2)
})

it('rereads a row that lists questions each time the dock is read', async () => {
  const question = {
    block: 'link' as const, label: '', page: '', arguments: {}, url: '',
    subject: { subjectApp: 'field_notes', subjectType: 'note', subjectId: '7' },
  }
  const queryClient = renderPage({ ...snapshot([{ block: 'text', text: 'Asked' }]), questionLinks: [question] })
  await screen.findByText('Asked')
  const counts = { total: 1, byPage: {}, byApp: {} }
  queryClient.setQueryData(inboxWaitingQuery.queryKey, counts)

  readPage.mockResolvedValue(snapshot([{ block: 'text', text: 'Answered by Bo' }]))
  queryClient.setQueryData(inboxWaitingQuery.queryKey, counts)

  await screen.findByText('Answered by Bo')
})

describe('a followed region', () => {
  it('watches the subject through the stream the app already serves', async () => {
    renderPage(snapshot([region('decision', 'waiting')]))

    await waitFor(() => expect(screen.getByText('waiting')).toBeTruthy())
    expect(sse.mock.calls.at(-1)?.[0]).toBe('/api/apps/field_notes/note/7/stream')
  })

  it('watches every subject of the type through the board stream', async () => {
    renderPage(snapshot([region('board', 'waiting', { subjectApp: 'field_notes', subjectType: 'note', subjectId: '' })]))

    await waitFor(() => expect(screen.getByText('waiting')).toBeTruthy())
    expect(sse.mock.calls.at(-1)?.[0]).toBe('/api/apps/field_notes/note/stream')
  })

  it('opens no stream for a page that follows nothing', async () => {
    renderPage(snapshot([{ block: 'text', text: 'static' }]))

    await waitFor(() => expect(screen.getByText('static')).toBeTruthy())
    expect(sse).not.toHaveBeenCalled()
  })

  it('rereads the page on a snapshot and swaps the region', async () => {
    renderPage(snapshot([{ block: 'text', text: 'outside' }, region('decision', 'waiting')]))
    await waitFor(() => expect(screen.getByText('waiting')).toBeTruthy())

    readPage.mockResolvedValue(snapshot([{ block: 'text', text: 'outside' }, region('decision', 'answered')]))
    await fireSnapshot()

    await waitFor(() => expect(screen.getByText('answered')).toBeTruthy())
    expect(screen.queryByText('waiting')).toBeNull()
    expect(screen.getByText('outside')).toBeTruthy()
  })

  it('refreshes the dock count when the followed region shows the answer', async () => {
    const queryClient = renderPage(snapshot([region('decision', 'waiting')]))
    await screen.findByText('waiting')
    queryClient.setQueryData(inboxWaitingQuery.queryKey, { total: 1, byPage: {}, byApp: { field_notes: 1 } })
    readPage.mockResolvedValue(snapshot([region('decision', 'answered')]))

    await fireSnapshot()

    expect(queryClient.getQueryState(inboxWaitingQuery.queryKey)?.isInvalidated).toBe(true)
  })

  it('retries a failed read and shows the recovered page', async () => {
    renderPage(snapshot([region('decision', 'waiting')]))
    await waitFor(() => expect(screen.getByText('waiting')).toBeTruthy())

    readPage
      .mockRejectedValueOnce(new Error('page function raised'))
      .mockResolvedValue(snapshot([region('decision', 'answered')]))
    await fireSnapshot()

    await waitFor(() => expect(screen.getByText('answered')).toBeTruthy())
    expect(readPage).toHaveBeenCalledTimes(3)
  })

  it('keeps the page after all three refresh attempts fail', async () => {
    renderPage(snapshot([region('decision', 'waiting')]))
    await waitFor(() => expect(screen.getByText('waiting')).toBeTruthy())

    readPage.mockRejectedValue(new Error('page function raised'))
    await fireSnapshot()

    expect(screen.getByText('waiting')).toBeTruthy()
    expect(readPage).toHaveBeenCalledTimes(4)
  })
})

describe('the timeline link', () => {
  it('takes a page about one subject to that subject', async () => {
    renderPage(snapshot([{ block: 'text', text: 'body' }], NOTE_7))

    const link = await screen.findByRole('link', { name: 'Everything Druks did about this note' })
    expect(link.getAttribute('href')).toBe('/field_notes/note/7')
  })

  it('stays off a page that follows every subject of a type', async () => {
    renderPage(snapshot([{ block: 'text', text: 'board' }], { subjectApp: 'field_notes', subjectType: 'note', subjectId: '' }))

    await waitFor(() => expect(screen.getByText('board')).toBeTruthy())
    expect(screen.queryByRole('link', { name: /Everything Druks did/ })).toBeNull()
  })
})

describe('a snapshot from one subject', () => {
  const NOTE_9 = { subjectApp: 'field_notes', subjectType: 'note', subjectId: '9' }

  it('uses the dock refresh setting from the new board snapshot', () => {
    const previous = snapshot([region('board', 'full')])
    const fresh = { ...snapshot([region('board', 'cut')]), isRefreshedWithDock: true }
    expect(mergeRegions(previous, fresh, NOTE_7).isRefreshedWithDock).toBe(true)
  })

  it('updates tab counts when a followed region changes', () => {
    const previous = { ...snapshot([region('peers', 'one')]), tabCounts: { peers: 1 } }
    const fresh = { ...snapshot([region('peers', 'two')]), tabCounts: { peers: 2 } }

    expect(mergeRegions(previous, fresh, NOTE_7).tabCounts).toEqual({ peers: 2 })
  })

  it('leaves a region that watches another subject alone', () => {
    const mine = region('decision', 'waiting')
    const theirs = region('other', 'untouched', NOTE_9)
    const previous = snapshot([mine, theirs])
    const fresh = snapshot([region('decision', 'answered'), region('other', 'changed', NOTE_9)])

    const merged = mergeRegions(previous, fresh, NOTE_7)

    expect(merged.blocks[0]).toEqual(region('decision', 'answered'))
    expect(merged.blocks[1]).toBe(theirs)
  })

  it('leaves the page alone when the page watches another subject', () => {
    const previous = snapshot([{ block: 'text', text: 'old' }], NOTE_9)
    const fresh = snapshot([{ block: 'text', text: 'new' }], NOTE_9)

    expect(mergeRegions(previous, fresh, NOTE_7)).toBe(previous)
  })
})

describe('a page that changed shape', () => {
  it('is taken whole when a region is deleted', () => {
    const previous = snapshot([region('decision', 'waiting'), region('other', 'also')])
    const fresh = snapshot([region('decision', 'answered')])

    expect(mergeRegions(previous, fresh, NOTE_7)).toBe(fresh)
  })

  it('is taken whole when a region was renamed', () => {
    const previous = snapshot([region('decision', 'waiting')])
    const fresh = snapshot([region('verdict', 'answered')])

    expect(mergeRegions(previous, fresh, NOTE_7)).toBe(fresh)
  })
})
