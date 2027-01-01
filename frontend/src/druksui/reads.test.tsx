import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Route, Router, Switch } from 'wouter'
import { memoryLocation } from 'wouter/memory-location'

import { api, ApiError } from '../api/client'
import { useSSE } from '../api/sse'
import type { App, Block, PageSnapshot } from '../api/types'
import { AppPage } from './AppPage'
import { pageQueryKey } from './pages'

vi.mock('../api/client', async () => {
  const real = await vi.importActual<typeof import('../api/client')>('../api/client')
  const stubs = { listApps: vi.fn(), readPage: vi.fn(), getGate: vi.fn() }
  return { ApiError: real.ApiError, subjectApi: real.subjectApi, api: stubs }
})
vi.mock('../api/sse', () => ({ useSSE: vi.fn() }))

const listApps = vi.mocked(api.listApps)
const readPage = vi.mocked(api.readPage)
const sse = vi.mocked(useSSE)

afterEach(() => {
  cleanup()
  // Reset, not clear: a test that queues a one-shot answer must not leave it
  // for the next one.
  listApps.mockReset()
  readPage.mockReset()
  sse.mockReset()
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
const NOTE_KEY = pageQueryKey('field_notes', '/notes/7', '')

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

function renderPage(first: PageSnapshot, cached?: PageSnapshot, path = '/notes/7') {
  listApps.mockResolvedValue(ROSTER)
  readPage.mockResolvedValue(first)
  const { hook } = memoryLocation({ path: `/field_notes${path}` })
  const destinations: string[] = []
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  if (cached) queryClient.setQueryData(pageQueryKey('field_notes', path, ''), cached)
  render(
    <QueryClientProvider client={queryClient}>
      <Router hook={hook} aroundNav={(navigate, to, options) => {
        destinations.push(to)
        navigate(to, options)
      }}>
        <Switch>
          <Route path="/field_notes"><AppPage app="field_notes" page="" /></Route>
          <Route><AppPage app="field_notes" page="note" /></Route>
        </Switch>
      </Router>
    </QueryClientProvider>,
  )
  return { queryClient, destinations }
}

// The snapshot handler the page gave one subject's stream. ``start`` leaves the
// read running: an act() promise held open across another act() leaves React's
// own queue in a state the next render cannot recover from.
function start(which = 0) {
  sse.mock.calls[which]?.[1].handlers.snapshot?.({})
}

function fireSnapshot(which = 0) {
  return act(async () => {
    start(which)
  })
}

function holdNextRead() {
  let finish!: (page: PageSnapshot) => void
  readPage.mockReturnValueOnce(new Promise((resolve) => {
    finish = resolve
  }))
  return finish
}

describe('a return to a cached page', () => {
  const cached = snapshot([{ block: 'text', text: 'Old note' }])
  const fresh = snapshot([{ block: 'text', text: 'New note' }])

  it('shows the cached page at once and refreshes it without a stream', async () => {
    renderPage(fresh, cached)
    expect(screen.getByText('Old note')).toBeTruthy()
    await screen.findByText('New note')
    expect(screen.queryByText('Old note')).toBeNull()
    expect(readPage).toHaveBeenCalledTimes(1)
  })

  it('keeps the cached page while it retries a failed read', async () => {
    readPage.mockRejectedValueOnce(new Error('Read failed'))
    renderPage(fresh, cached)
    await waitFor(() => expect(readPage).toHaveBeenCalledTimes(1))
    expect(screen.getByText('Old note')).toBeTruthy()
    await screen.findByText('New note')
    expect(readPage).toHaveBeenCalledTimes(2)
  })

  it('shows the error in place of the cached page when its row is gone', async () => {
    const gone = new ApiError('No note 7.', 404, 'No note 7.')
    readPage.mockRejectedValueOnce(gone).mockRejectedValueOnce(gone).mockRejectedValueOnce(gone)
    renderPage(fresh, cached)
    expect(screen.getByText('Old note')).toBeTruthy()

    await screen.findByText('This page is not here', {}, { timeout: 3000 })
    expect(screen.queryByText('Old note')).toBeNull()
  })

  it('shows the error when the stream says that the row is gone', async () => {
    renderPage(snapshot([region('decision', 'Working')]))
    await screen.findByText('Working')
    readPage.mockRejectedValue(new ApiError('No note 7.', 404, 'No note 7.'))
    await act(async () => {
      sse.mock.calls[0]?.[1].handlers.gone?.({})
    })

    await screen.findByText('This page is not here', {}, { timeout: 3000 })
    expect(screen.queryByText('Working')).toBeNull()
  })

  it('keeps the removed row off the screen while "try again" reads the page', async () => {
    const gone = new ApiError('No note 7.', 404, 'No note 7.')
    readPage.mockRejectedValueOnce(gone).mockRejectedValueOnce(gone).mockRejectedValueOnce(gone)
    renderPage(fresh, cached)
    await screen.findByText('This page is not here', {}, { timeout: 3000 })
    const finish = holdNextRead()
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))

    await waitFor(() => expect(readPage).toHaveBeenCalledTimes(4))
    expect(screen.queryByText('Old note')).toBeNull()
    await act(async () => finish(fresh))
    expect(await screen.findByText('New note')).toBeTruthy()
  })
})

describe('a cached home with a redirect', () => {
  function homeForNote(subjectId: string): PageSnapshot {
    return {
      ...snapshot([]),
      title: `Note ${subjectId}`,
      redirect: {
        block: 'link', label: '', page: '', arguments: {}, url: '',
        subject: { subjectApp: 'field_notes', subjectType: 'note', subjectId },
      },
    }
  }

  function openCachedHome() {
    const finish = holdNextRead()
    const { destinations } = renderPage(snapshot([]), homeForNote('9'), '')
    expect(screen.getByText('Loading Field Notes')).toBeTruthy()
    expect(readPage).toHaveBeenCalledExactlyOnceWith('field_notes', '')
    expect(destinations).toEqual([])
    return { finish, destinations }
  }

  it('shows the fresh list without opening the cached row', async () => {
    const { finish, destinations } = openCachedHome()
    const list = snapshot([{
      block: 'table', title: '', columns: [{ label: 'Note', align: 'start' }], rows: [],
      empty: { block: 'empty_state', title: 'No notes yet.', description: '', controls: [] },
      select: '', actions: [],
    }])
    await act(async () => { finish({ ...list, title: 'Notes' }) })

    await screen.findByText('No notes yet.')
    expect(destinations).toEqual([])
  })

  it('opens only the row in the fresh home redirect', async () => {
    const { finish, destinations } = openCachedHome()
    await act(async () => { finish(homeForNote('7')) })

    await screen.findByRole('heading', { name: 'Note 7' })
    expect(destinations).toEqual(['/field_notes/note/7'])
  })
})

describe('a read that is still in flight', () => {
  const cached = snapshot([{ block: 'text', text: 'Cached' }, region('decision', 'Waiting')])
  const openPage = snapshot([{ block: 'text', text: 'Current' }, region('decision', 'Open')])
  const answeredPage = snapshot([{ block: 'text', text: 'Current' }, region('decision', 'Answered')])

  it('keeps the newer subject when the whole page arrives last', async () => {
    const finishPageRead = holdNextRead()
    const { queryClient } = renderPage(answeredPage, cached)
    expect(readPage).toHaveBeenCalledTimes(1)
    await fireSnapshot()
    await screen.findByText('Answered')
    await act(async () => { finishPageRead(openPage) })
    expect(queryClient.getQueryData(NOTE_KEY)).toEqual(answeredPage)
  })

  it('applies the newer subject when the whole page arrives first', async () => {
    renderPage(openPage, cached)
    const finishSubjectRead = holdNextRead()
    start()
    await screen.findByText('Open')
    await act(async () => { finishSubjectRead(answeredPage) })
    await screen.findByText('Answered')
    expect(screen.getByText('Current')).toBeTruthy()
  })

  it('discards an older region when the subject of the page refreshes the whole page', async () => {
    const follows = { subjectApp: 'field_notes', subjectType: 'notebook', subjectId: '1' }
    const { queryClient } = renderPage({ ...cached, follows })
    await screen.findByText('Waiting')
    const finishRegionRead = holdNextRead()
    start(1)
    readPage.mockResolvedValueOnce({ ...answeredPage, follows })
    await fireSnapshot(0)
    await screen.findByText('Answered')
    await act(async () => { finishRegionRead({ ...openPage, follows }) })
    expect(queryClient.getQueryData(NOTE_KEY)).toEqual({ ...answeredPage, follows })
  })

  it('drops a read that lands after a newer one', async () => {
    renderPage(snapshot([region('decision', 'first')]))
    await waitFor(() => expect(screen.getByText('first')).toBeTruthy())

    const releaseSlow = holdNextRead()
    start()

    readPage.mockResolvedValueOnce(snapshot([region('decision', 'newest')]))
    await fireSnapshot()
    await waitFor(() => expect(screen.getByText('newest')).toBeTruthy())

    await act(async () => {
      releaseSlow(snapshot([region('decision', 'stale')]))
    })

    expect(screen.getByText('newest')).toBeTruthy()
    expect(screen.queryByText('stale')).toBeNull()
  })

  it('keeps each subject on its own read number', async () => {
    const NOTE_9 = { subjectApp: 'field_notes', subjectType: 'note', subjectId: '9' }
    renderPage(snapshot([region('decision', 'first'), region('other', 'nine', NOTE_9)]))
    await waitFor(() => expect(screen.getByText('first')).toBeTruthy())

    // The read for note 7 starts first and finishes last; note 9's read in
    // between must not discard it.
    const releaseSeven = holdNextRead()
    start(0)

    readPage.mockResolvedValueOnce(
      snapshot([region('decision', 'first'), region('other', 'nine answered', NOTE_9)]),
    )
    await fireSnapshot(1)
    await waitFor(() => expect(screen.getByText('nine answered')).toBeTruthy())

    await act(async () => {
      releaseSeven(
        snapshot([region('decision', 'seven answered'), region('other', 'nine', NOTE_9)]),
      )
    })

    await waitFor(() => expect(screen.getByText('seven answered')).toBeTruthy())
    expect(screen.getByText('nine answered')).toBeTruthy()
  })
})
