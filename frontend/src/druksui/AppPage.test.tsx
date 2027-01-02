import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ContextType } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Route, Router, Switch } from 'wouter'
import { memoryLocation } from 'wouter/memory-location'

import { api, ApiError } from '../api/client'
import type { App, PageSnapshot } from '../api/types'
import { ActionMessageProvider } from '../components/MessageBar'
import { AppPage } from './AppPage'
import { ActionMessageContext, AppPathContext } from '../lib/shell'

vi.mock('../api/client', async () => {
  const real = await vi.importActual<typeof import('../api/client')>('../api/client')
  return { ApiError: real.ApiError, api: { listApps: vi.fn(), readPage: vi.fn(), callOperation: vi.fn() } }
})

const listApps = vi.mocked(api.listApps)
const readPage = vi.mocked(api.readPage)
const callOperation = vi.mocked(api.callOperation)

afterEach(cleanup)

const ROSTER = [
  {
    name: 'field_notes',
    icon: 'notebook',
    description: '',
    builtin: false,
    subjectTypes: ['note'],
    hasFrontend: false,
    hasAppFile: false,
    navigation: [['/field_notes', 'notes']],
    operations: [{ id: 'write_note', method: 'POST', path: '/api/apps/field_notes/notes' }],
    pages: [
      {
        name: 'notes',
        label: 'notes',
        path: '/field_notes',
        parent: '',
        subjectType: '',
        order: 0,
      },
      {
        name: 'new_note',
        label: 'new note',
        path: '/field_notes/notes/new',
        parent: '',
        subjectType: '',
        order: 2,
      },
      {
        name: 'note',
        label: 'note',
        path: '/field_notes/notes/{note_id}',
        parent: '',
        subjectType: '',
        order: 3,
      },
      {
        name: 'note_history',
        label: 'note history',
        path: '/field_notes/notes/{note_id}/history',
        parent: 'note',
        subjectType: '',
        order: 4,
      },
      {
        name: 'note_run',
        label: 'note run',
        path: '/field_notes/notes/{note_id}/runs/{run_id}',
        parent: 'note',
        subjectType: '',
        order: 5,
      },
      {
        name: 'recent_notes',
        label: 'recent notes',
        path: '/field_notes/recent',
        parent: 'notes',
        subjectType: '',
        order: 1,
      },
    ],
  },
] satisfies [App]

function renderAt(
  location: string,
  page: string,
  snapshot: PageSnapshot,
  appPath: ContextType<typeof AppPathContext> = null,
) {
  listApps.mockResolvedValue(ROSTER)
  readPage.mockResolvedValue(snapshot)
  const memory = memoryLocation({ path: location, record: true })
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const view = render(
    <QueryClientProvider client={queryClient}>
      <Router hook={memory.hook} searchHook={memory.searchHook}>
        <AppPathContext.Provider value={appPath}>
          <ActionMessageProvider><AppPage app="field_notes" page={page} /></ActionMessageProvider>
        </AppPathContext.Provider>
      </Router>
    </QueryClientProvider>,
  )
  return { ...view, queryClient }
}

const NOTES: PageSnapshot = {
  title: 'Notes',
  description: 'Every note this install captured.',
  controls: [],
  blocks: [{ block: 'text', text: 'a jotted observation' }],
  follows: null,
}

describe('the header of a page with an in-place form', () => {
  const note: PageSnapshot = {
    ...NOTES,
    controls: [{ block: 'link', label: 'All notes', page: 'notes', arguments: {}, url: '', subject: null }],
    blocks: [
      {
        block: 'form', title: '', description: '', submit: 'button', layout: 'inplace', extraActions: [],
        fields: [{
          field: 'text', label: 'Note', name: 'body', value: 'Rack 3', placeholder: '', helpText: '', isRequired: false,
        }],
        action: {
          block: 'action', label: 'Save', operation: 'write_note', arguments: {}, fields: [],
          tone: 'default', link: null, confirm: '', refresh: 'page',
        },
      },
      ...NOTES.blocks,
    ],
  }

  it('keeps the other query values and blocks when Edit and Cancel change the address', async () => {
    const address = '/field_notes/notes/7?tag=a%26b&tag=c&empty='
    renderAt(address, 'note', note)
    const edit = await screen.findByRole('link', { name: 'Edit' })
    expect(edit.closest('.dui-page-head')).toBeTruthy()
    expect(edit.getAttribute('href')).toBe(`${address}&edit=1`)
    expect(screen.getByText('a jotted observation')).toBeTruthy()
    expect(screen.getByRole('link', { name: 'All notes' })).toBeTruthy()
    fireEvent.click(edit)

    const cancel = await screen.findByRole('link', { name: 'Cancel' })
    expect(cancel.getAttribute('href')).toBe(address)
    expect(screen.getByDisplayValue('Rack 3')).toBeTruthy()
    expect(screen.getByText('a jotted observation')).toBeTruthy()
    fireEvent.click(cancel)

    expect(await screen.findByText('Rack 3')).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Edit' }).getAttribute('href')).toBe(`${address}&edit=1`)
  })

  it('discards the draft on browser Back and restores the address before Edit', async () => {
    const address = '/field_notes/notes/7?tag=fan'
    window.history.replaceState(null, '', address)
    listApps.mockResolvedValue(ROSTER)
    readPage.mockResolvedValue(note)
    const page = render(
      <QueryClientProvider client={new QueryClient()}>
        <Router><AppPage app="field_notes" page="note" /></Router>
      </QueryClientProvider>,
    )
    try {
      fireEvent.click(await screen.findByRole('link', { name: 'Edit' }))
      fireEvent.change(await screen.findByRole('textbox'), { target: { value: 'Draft' } })
      await act(async () => { window.history.back() })

      expect(await screen.findByText('Rack 3')).toBeTruthy()
      expect(window.location.pathname + window.location.search).toBe(address)
      expect(screen.queryByRole('textbox')).toBeNull()
    } finally {
      page.unmount()
      window.history.replaceState(null, '', '/')
    }
  })

  it('shows only Cancel and a primary Save during Edit', async () => {
    const { container } = renderAt('/field_notes/notes/7?edit=1', 'note', note)
    const save = await screen.findByRole('button', { name: 'Save' })
    expect(save.classList.contains('druks-button--primary')).toBe(true)
    expect(Array.from(container.querySelectorAll('.dui-page-head a, .dui-page-head button'), (item) => item.textContent))
      .toEqual(['Cancel', 'Save'])
  })

  it('keeps the metric and its note as one fact while editing', async () => {
    renderAt('/field_notes/notes/7?edit=1', 'note', {
      ...note, blocks: [], editForm: note.blocks.find(block => block.block === 'form')!,
      forms: { write_note: { kind: 'edit', inputs: {} } },
      editAside: [{ block: 'metrics', title: '', metrics: [{
        label: 'Call time', description: 'This week', value: { value: 'number', number: 0, unit: '', tone: 'neutral' },
      }] }],
    })
    const list = (await screen.findByText('This week')).closest('.dui-fact-list')
    expect(list?.textContent).toBe('Call time0This week')
  })

  it('keeps the connection action with the failure of that service while editing', async () => {
    const { container } = renderAt('/field_notes/notes/7?edit=1', 'note', {
      ...note, blocks: [], editForm: note.blocks.find(block => block.block === 'form')!,
      forms: { write_note: { kind: 'edit', inputs: {} } },
      editBoxes: [{
        block: 'gate_controls', subject: { subjectApp: 'field_notes', subjectType: 'note', subjectId: '7' },
        status: {
          state: 'failed', label: 'Send note', run: '1', canRetry: true, failure: 'Mail is not connected.',
          kind: 'send', gate: null, reason: null, agent: null, triggeredAt: null, accountUsername: null,
          phase: null, phaseEndsAt: null,
        },
      }, {
        block: 'callout', tone: 'warning', title: 'Mail is not connected', text: 'Connect Mail before sending.',
        controls: [{ block: 'link', url: '/api/connect', label: 'Connect Mail', subject: null, page: '', arguments: {} }],
      }],
    })
    const connect = await screen.findByRole('link', { name: 'Connect Mail' })
    expect(connect.closest('.dui-workflow-failure')?.textContent).toContain('Send note failed')
    expect(container.querySelector('.dui-callout')).toBeNull()
    expect(screen.getByText('Send note again')).toBeTruthy()
  })

  it.each(['0', 'true'])('offers Edit for edit=%s', async (value) => {
    renderAt(`/field_notes/notes/7?edit=${value}`, 'note', note)
    const edit = await screen.findByRole('link', { name: 'Edit' })
    expect(edit.getAttribute('href')).toBe('/field_notes/notes/7?edit=1')
    expect(screen.queryByRole('textbox')).toBeNull()
  })
})

describe('the preview on an add page', () => {
  const field = { helpText: '', isRequired: false }
  const inputs = { text: ['story', 'body'], file: ['clip'], cover: ['poster'] }
  const textArea = { ...field, field: 'text_area' as const, value: '', placeholder: '', rows: 4 }
  const page = {
    ...NOTES,
    title: 'Add post',
    previews: [
      { service: 'facebook_pages', field: 'pages', inputs: { ...inputs, text: ['body'] } },
      { service: 'whatsapp', field: 'numbers', inputs },
      { service: 'instagram', field: 'profiles', inputs },
    ],
    blocks: [{
      block: 'form', title: '', description: '', submit: 'button', layout: 'inplace', extraActions: [],
      fields: [
        { ...textArea, label: 'Text', name: 'body' },
        { ...textArea, label: 'Text for Instagram', name: 'story' },
        { ...field, field: 'upload', label: 'File', name: 'clip', accept: '' },
        { ...field, field: 'upload', label: 'Cover', name: 'poster', accept: '' },
        {
          ...field, field: 'multi_select', label: 'Pages', name: 'pages', value: [],
          options: [{ value: '101', label: 'Druks' }],
        },
        {
          ...field, field: 'multi_select', label: 'Profiles', name: 'profiles', value: [],
          options: [{ value: '201', label: 'druks.ai' }],
        },
      ],
      action: {
        block: 'action', label: 'Add post', operation: 'write_note', arguments: {}, fields: [],
        tone: 'primary', confirm: '', refresh: 'page',
        link: { block: 'link', label: 'Notes', page: 'notes', arguments: {}, url: '', subject: null },
      },
    }],
  } satisfies PageSnapshot

  async function openWithBothAccounts() {
    const rendered = renderAt('/field_notes/notes/new', 'new_note', page)
    fireEvent.click(await screen.findByLabelText('Druks'))
    fireEvent.click(screen.getByLabelText('druks.ai'))
    return rendered
  }

  afterEach(() => {
    vi.unstubAllGlobals()
    callOperation.mockReset()
  })

  it('asks for an account until the person picks one', async () => {
    renderAt('/field_notes/notes/new', 'new_note', page)
    await screen.findByText('Pick an account to see its preview.')
    expect(screen.queryByRole('tablist')).toBeNull()
  })

  it('shows no preview when the shell has no drawing of the service', async () => {
    renderAt('/field_notes/notes/new', 'new_note', { ...page, previews: [page.previews[1]!] })
    await screen.findByLabelText('Text')
    expect(screen.queryByText('Preview')).toBeNull()
  })

  it('draws each picked account from the form, with the first of its texts that is filled', async () => {
    await openWithBothAccounts()
    fireEvent.change(screen.getByLabelText('Text'), { target: { value: 'One price' } })

    expect(screen.getAllByRole('article')).toHaveLength(2)
    expect(screen.getAllByRole('article').every(article => article.textContent?.includes('One price'))).toBe(true)
    fireEvent.change(screen.getByLabelText('Text for Instagram'), { target: { value: 'Our story' } })
    const instagram = screen.getByRole('article', { name: 'Preview of the Instagram post' })
    expect(instagram.textContent).toContain('Our story')
    expect(instagram.textContent).not.toContain('One price')
    expect(screen.getAllByRole('article')[0]!.textContent).toContain('One price')
    expect(callOperation).not.toHaveBeenCalled()
  })

  it('keeps the other network when the person removes an account', async () => {
    await openWithBothAccounts()
    fireEvent.click(screen.getByLabelText('Druks'))
    expect(screen.getAllByRole('article')).toHaveLength(1)
    expect(screen.getByRole('article', { name: 'Preview of the Instagram post' })).toBeTruthy()
  })

  it('shows the picked picture before upload and uses the cover only for a video', async () => {
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = vi.fn((file: File) => `blob:${file.name}`)
      static revokeObjectURL = vi.fn()
    })
    const { unmount } = renderAt('/field_notes/notes/new', 'new_note', page)
    fireEvent.click(await screen.findByLabelText('Druks'))
    const cover = new File(['cover'], 'cover.jpg', { type: 'image/jpeg' })
    const picture = new File(['photo'], 'photo.jpg', { type: 'image/jpeg' })
    const video = new File(['clip'], 'clip.mp4', { type: 'video/mp4' })
    fireEvent.change(screen.getByLabelText('Cover'), { target: { files: [cover] } })
    expect(within(screen.getByRole('article')).queryByRole('img')).toBeNull()
    fireEvent.change(screen.getByLabelText('File'), { target: { files: [picture] } })
    expect(within(screen.getByRole('article')).getByRole('img').getAttribute('src')).toBe('blob:photo.jpg')
    fireEvent.change(screen.getByLabelText('File'), { target: { files: [video] } })
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:photo.jpg')
    const movie = within(screen.getByRole('article')).getByLabelText('clip.mp4')
    expect(movie.getAttribute('src')).toBe('blob:clip.mp4')
    expect(movie.getAttribute('poster')).toBe('blob:cover.jpg')
    unmount()
    const created = vi.mocked(URL.createObjectURL).mock.results.map(({ value }) => value).sort()
    expect(vi.mocked(URL.revokeObjectURL).mock.calls.flat().sort()).toEqual(created)
  })
})

describe('a declared page', () => {
  async function openHomeWithOneNote() {
    const memory = memoryLocation({ path: '/', record: true })
    memory.navigate('/field_notes')
    const client = new QueryClient()
    const message = { role: 'status', text: 'First note removed.' } as const
    const showMessage = vi.fn()
    const list = {
      block: 'link', label: 'Notes', page: 'list:note', arguments: {}, url: '', subject: null,
    } as const
    listApps.mockResolvedValue([{
      ...ROSTER[0],
      navigation: [['/field_notes/note', 'Notes']],
      pages: [
        { name: 'list:note', label: 'Notes', path: '/field_notes/note', parent: '', subjectType: '', order: 0 },
        { name: 'note', label: 'Overview', path: '/field_notes/note/{row_id}', parent: '', subjectType: 'note', order: 1 },
        { name: 'note.history', label: 'History', path: '/field_notes/note/{row_id}/history', parent: 'note', subjectType: '', order: 2 },
      ],
    }])
    readPage.mockImplementation(async (_app, path) => {
      if (!path) return {
        ...NOTES,
        listPlural: 'notes', listTotal: 1, listLayout: 'items',
        blocks: [{ block: 'table', title: '', columns: [{ label: 'Note', align: 'start' }],
          rows: [{ cells: [{ value: 'text', text: 'Draft', description: '', isTitle: true, image: null,
            link: { ...list, page: '', label: '', subject: { subjectApp: 'field_notes', subjectType: 'note', subjectId: '7' } } }],
            group: '', key: '7', detail: '' }], select: '', actions: [], empty: null }],
      }
      if (path === '/note/7') return { ...NOTES, title: 'Draft', parents: [list] }
      return NOTES
    })
    render(
      <QueryClientProvider client={client}>
        <Router hook={memory.hook}>
          <ActionMessageContext.Provider value={{ message, showMessage }}>
            <Switch>
              <Route path="/field_notes"><AppPage app="field_notes" page="" /></Route>
              <Route path="/field_notes/note"><AppPage app="field_notes" page="list:note" /></Route>
              <Route path="/field_notes/note/:row_id"><AppPage app="field_notes" page="note" /></Route>
            </Switch>
          </ActionMessageContext.Provider>
        </Router>
      </QueryClientProvider>,
    )

    await screen.findByRole('link', { name: 'Draft' })
    return { memory, message }
  }

  it('keeps the only note in its list and preserves the action message', async () => {
    const { memory, message } = await openHomeWithOneNote()
    expect(memory.history).toEqual(['/', '/field_notes'])
    expect(screen.getByText(message.text)).toBeTruthy()
  })

  it('keeps the history and list links on the only note', async () => {
    const { memory } = await openHomeWithOneNote()
    fireEvent.click(screen.getByRole('link', { name: 'Draft' }))
    await screen.findByRole('heading', { name: 'Draft' })
    expect(screen.getByRole('link', { name: 'History' }).getAttribute('href')).toBe('/field_notes/note/7/history')
    fireEvent.click(screen.getByRole('link', { name: 'Notes' }))
    await screen.findByRole('heading', { name: 'Notes' })
    expect(memory.history.at(-1)).toBe('/field_notes/note')
  })

  it('reads the landing page at the app root', async () => {
    renderAt('/field_notes', 'notes', NOTES)

    await waitFor(() => expect(screen.getByText('Notes')).toBeTruthy())
    expect(readPage).toHaveBeenCalledWith('field_notes', '')
    expect(screen.getByText('Every note this install captured.')).toBeTruthy()
    expect(screen.getByText('a jotted observation')).toBeTruthy()
  })

  it('keeps the draft in the header action dialog when the page refreshes', async () => {
    const noteList = (value: string): PageSnapshot => ({
      ...NOTES,
      controls: [
        {
          block: 'action',
          label: 'Write a note',
          operation: 'write_note',
          arguments: {},
          fields: [
            {
              field: 'text',
              name: 'body',
              label: 'Note',
              value,
              placeholder: '',
              helpText: '',
              isRequired: true,
            },
          ],
          tone: 'primary',
          confirm: '',
          refresh: 'page',
          link: null,
        },
      ],
    })
    const { container, queryClient } = renderAt('/field_notes', 'notes', noteList(''))

    const write = await screen.findByRole('button', { name: 'Write a note' })
    expect(container.querySelector('.dui-page-head .dui-dialog-trigger')?.textContent).toBe(
      'Write a note',
    )
    expect(screen.getByText('a jotted observation')).toBeTruthy()
    fireEvent.click(write)
    expect(screen.getByRole('dialog').hasAttribute('data-small')).toBe(true)
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Fan noise' } })

    readPage.mockResolvedValue({
      ...noteList('New default'),
      blocks: [{ block: 'text', text: 'Another note' }],
    })
    await act(() => queryClient.invalidateQueries({ queryKey: ['page', 'field_notes'] }))
    await screen.findByText('Another note')
    const dialog = within(screen.getByRole('dialog', { name: 'Write a note' }))
    expect(dialog.getByDisplayValue('Fan noise')).toBeTruthy()
  })

  it('draws a page control link as a button', async () => {
    const { container } = renderAt('/field_notes', 'notes', {
      ...NOTES,
      controls: [
        {
          block: 'link',
          label: 'Open composer',
          page: '',
          arguments: {},
          url: 'https://example.com/compose',
          subject: null,
        },
      ],
    })

    await waitFor(() =>
      expect(screen.getByRole('link', { name: 'Open composer (opens in a new tab)' })).toBeTruthy(),
    )
    const control = container.querySelector('.dui-page-head a.dui-action')
    expect(control?.textContent).toBe('Open composer')
    expect(control?.getAttribute('href')).toBe('https://example.com/compose')
  })

  it('applies the link tone to a header button and leaves a text link plain', async () => {
    const link = {
      block: 'link', label: 'Write a note', page: 'new_note', arguments: {}, url: '', subject: null, tone: 'primary',
    } as const
    renderAt('/field_notes', 'notes', {
      ...NOTES,
      controls: [link, { ...link, label: 'Cancel', page: 'notes', tone: 'default' }],
      blocks: [{ ...link, label: 'Open composer' }],
    })

    const write = await screen.findByRole('link', { name: 'Write a note' })
    expect(write.classList.contains('druks-button--primary')).toBe(true)
    expect(write.classList.contains('druks-button--compact')).toBe(false)
    const cancel = screen.getByRole('link', { name: 'Cancel' })
    expect(cancel.classList.contains('druks-button--primary')).toBe(false)
    const text = screen.getByRole('link', { name: 'Open composer' })
    expect(text.classList.contains('druks-button--primary')).toBe(false)
  })

  it.each([
    ['a'.repeat(28), false],
    ['b'.repeat(29), true],
    ['note '.repeat(16) + '1', true],
  ] as const)('uses the long title size for "%s" when needed', async (title, long) => {
    renderAt('/field_notes/notes/new', 'new_note', { ...NOTES, title })
    const heading = await screen.findByText(title)
    expect(heading.hasAttribute('data-long')).toBe(long)
    expect(heading.closest('.dui-page-narrow')).toBeTruthy()
  })

  it('reads a detail page at its own location', async () => {
    renderAt('/field_notes/notes/7', 'note', {
      title: 'Note 7',
      description: '',
      controls: [],
      blocks: [],
      follows: null,
    })

    await waitFor(() => expect(screen.getByText('Note 7')).toBeTruthy())
    expect(readPage).toHaveBeenCalledWith('field_notes', '/notes/7')
  })

  it('marks a pending read as busy until the app has supplied the title', async () => {
    readPage.mockReturnValueOnce(new Promise(() => {}))
    const { container } = renderAt('/field_notes', 'notes', NOTES)
    expect(await screen.findByText('Loading Field Notes')).toBeTruthy()
    expect(container.querySelector('[aria-busy="true"] .dui-skeleton-row')).toBeTruthy()
    await waitFor(() => expect(container.querySelector('h1[data-loading]')).toBeTruthy())
  })

  it('keeps the app name and offers the Inbox when an App file refuses access', async () => {
    listApps.mockResolvedValue([{ ...ROSTER[0], hasAppFile: true }])
    readPage.mockRejectedValue(new ApiError('Access denied', 403, 'Access denied'))
    const { hook } = memoryLocation({ path: '/field_notes' })
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <Router hook={hook}><AppPage app="field_notes" page="notes" /></Router>
      </QueryClientProvider>,
    )
    expect((await screen.findByRole('link', { name: 'Open Inbox' })).getAttribute('href')).toBe('/')
    expect(screen.getByRole('heading', { name: 'Field Notes' })).toBeTruthy()
    expect(screen.queryByText('Try again')).toBeNull()
  })

  it.each([
    [new Error('page function raised'), true],
    [new ApiError('Access denied', 403, 'Access denied'), false],
  ] as const)('shows a retry for %s and reserves the danger mark for a failed read', async (error, failed) => {
    listApps.mockResolvedValue(ROSTER)
    readPage.mockRejectedValue(error)
    const { hook } = memoryLocation({ path: '/field_notes' })
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <Router hook={hook}>
          <AppPage app="field_notes" page="notes" />
        </Router>
      </QueryClientProvider>,
    )

    await waitFor(() =>
      expect(screen.getByText(failed ? 'This page did not load' : 'You cannot see this')).toBeTruthy(),
    )
    expect(screen.getByText('Try again')).toBeTruthy()
    expect(screen.getByText(failed ? 'Druks could not read it. Try again.' : 'Ask an admin to add you to a team that uses Field Notes.')).toBeTruthy()
    expect(document.querySelector('.dui-empty-mark')?.hasAttribute('data-failed')).toBe(failed)
  })
})

describe('a page whose read fails', () => {
  it('keeps the page on screen when a later read fails', async () => {
    const { queryClient } = renderAt('/field_notes', 'notes', NOTES)
    await screen.findByText('a jotted observation')
    readPage.mockRejectedValue(new ApiError('Bad Gateway', 502, 'Bad Gateway'))
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: ['page', 'field_notes'] })
      // The page hears of the failed read on the next tick.
      await new Promise((resume) => setTimeout(resume))
    })

    expect(screen.getByText('a jotted observation')).toBeTruthy()
    expect(screen.queryByText(/did not load/)).toBeNull()
  })

  it('keeps the page and says that the save worked when the read after it fails', async () => {
    callOperation.mockClear().mockResolvedValue(undefined)
    renderAt('/field_notes', 'notes', {
      ...NOTES,
      controls: [{
        block: 'action', label: 'Clear', operation: 'write_note', arguments: {}, fields: [],
        tone: 'default', link: null, confirm: '', refresh: 'page',
      }],
    })
    const clear = await screen.findByRole('button', { name: 'Clear' })
    readPage.mockRejectedValue(new TypeError('Failed to fetch'))
    fireEvent.click(clear)

    expect(await screen.findByText(/saved, but the page did not refresh: Failed to fetch/)).toBeTruthy()
    expect(callOperation).toHaveBeenCalledTimes(1)
    expect(screen.getByText('a jotted observation')).toBeTruthy()
  })

  it('says that the page does not exist when a later read answers 404', async () => {
    const { queryClient } = renderAt('/field_notes/notes/7', 'note', NOTES)
    await screen.findByText('a jotted observation')
    readPage.mockRejectedValue(new ApiError('Druks has no note with the id 7.', 404, 'Druks has no note with the id 7.'))
    act(() => {
      void queryClient.invalidateQueries({ queryKey: ['page', 'field_notes'] })
    })

    expect(await screen.findByText('This page is not here')).toBeTruthy()
    expect(screen.getByText('It may have been removed, or you may not have access to it.')).toBeTruthy()
    expect(screen.queryByText('a jotted observation')).toBeNull()
    expect(screen.queryByText(/did not load/)).toBeNull()
  })

  it('says that the page does not exist when the id in its address is not a number', async () => {
    const detail = [{ loc: ['path', 'note_id'], msg: 'Input should be a valid integer', type: 'int_parsing' }]
    const body = JSON.stringify({ error: 'VALIDATION_ERROR', detail })
    listApps.mockResolvedValue(ROSTER)
    readPage.mockRejectedValue(new ApiError(`422 Unprocessable Content: ${body}`, 422, detail))
    const { hook } = memoryLocation({ path: '/field_notes/notes/abc' })
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Router hook={hook}>
          <AppPage app="field_notes" page="note" />
        </Router>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('This page is not here')).toBeTruthy()
    expect(screen.getByText('It may have been removed, or you may not have access to it.')).toBeTruthy()
    expect(screen.queryByText(/did not load/)).toBeNull()
    expect(screen.queryByText(/VALIDATION_ERROR/)).toBeNull()
  })
})

describe('tabs', () => {
  it('offers a phone picker at five tabs and keeps the selected count and destinations', async () => {
    const pages = ROSTER[0].pages
    const extra = ['drafts', 'open', 'closed'].map((name, index) => ({
      ...pages[0]!, name, label: name, path: `/field_notes/${name}`, parent: 'notes', order: index + 2,
    }))
    listApps.mockResolvedValueOnce([{ ...ROSTER[0], pages: [...pages, ...extra] }])
    renderAt('/field_notes/recent', 'recent_notes', { ...NOTES, tabCounts: { recent_notes: 0 } })
    const tabs = await screen.findByRole('navigation', { name: /page tabs/ })
    const picker = tabs.querySelector('details')!
    expect(picker.querySelector('summary')?.textContent).toContain('recent notes 0')
    expect(picker.querySelectorAll('a')).toHaveLength(5)
    expect(picker.querySelector('a[aria-current]')?.getAttribute('href')).toBe('/field_notes/recent')
    picker.open = true
    fireEvent.keyDown(picker, { key: 'Escape' })
    expect(picker.open).toBe(false)
    expect(document.activeElement).toBe(picker.querySelector('summary'))
  })

  it('keeps the count of all rows in the tab and in the table title on the second page, from one read', async () => {
    readPage.mockClear()
    renderAt('/field_notes/recent', 'recent_notes', {
      ...NOTES,
      tabCounts: { recent_notes: 62 },
      blocks: [{
        block: 'table',
        title: 'Recent notes',
        columns: [{ label: 'Note', align: 'start' }],
        rows: Array.from({ length: 62 }, (_, index) => ({
          cells: [{ value: 'text', text: `Note ${index + 1}`, description: '', link: null, image: null }],
          group: '',
          detail: '',
          key: '',
        })),
        empty: null,
        select: '',
        actions: [],
      }],
    })

    fireEvent.click(await screen.findByRole('button', { name: 'Next' }))
    expect(screen.getByText('11 to 20 of 62')).toBeTruthy()
    expect(screen.getByRole('heading', { name: 'Recent notes 62' })).toBeTruthy()
    expect(screen.getByRole('link', { current: 'page' }).textContent).toBe('recent notes 62')
    fireEvent.click(screen.getByRole('button', { name: 'Previous' }))
    expect(screen.getByText('Note 1')).toBeTruthy()
    expect(readPage).toHaveBeenCalledTimes(1)
  })

  it('shows the parent first, then its static children in declaration order', async () => {
    renderAt('/field_notes', 'notes', NOTES)

    const strip = await screen.findByRole('navigation', { name: /page tabs/ })
    const tabs = within(strip).getAllByRole('link').map((tab) => tab.textContent)
    expect(tabs).toEqual(['notes', 'recent notes'])
  })

  it('takes the current tab from the URL', async () => {
    renderAt('/field_notes/recent', 'recent_notes', {
      title: 'Recent notes',
      description: '',
      controls: [],
      blocks: [],
      follows: null,
    })

    const current = await screen.findByRole('link', { current: 'page' })
    expect(current.textContent).toBe('recent notes')
  })

  it('carries the route parameter into a detail page tab', async () => {
    renderAt('/field_notes/notes/7', 'note', {
      title: 'Note 7',
      description: '',
      controls: [],
      blocks: [],
      follows: null,
    })

    const strip = await screen.findByRole('navigation', { name: /page tabs/ })
    const hrefs = within(strip).getAllByRole('link').map((tab) => tab.getAttribute('href'))
    expect(hrefs).toEqual(['/field_notes/notes/7', '/field_notes/notes/7/history'])
  })

  it('leaves a page with no family without tabs', async () => {
    const { container } = renderAt('/field_notes/notes/new', 'new_note', {
      title: 'Write a note',
      description: '',
      controls: [],
      blocks: [],
      follows: null,
    })

    await waitFor(() => expect(screen.getByText('Write a note')).toBeTruthy())
    expect(container.querySelector('.dui-tabs')).toBeNull()
  })
})

describe('the parent link', () => {
  it('shows the row parents instead of the default back link', async () => {
    renderAt('/field_notes/notes/7', 'note', {
      ...NOTES,
      parents: [
        { block: 'link', label: 'Posts', page: 'notes', arguments: {}, url: '', subject: null },
        { block: 'link', label: 'Launch video', page: 'note', arguments: { note_id: '3' }, url: '', subject: null },
      ],
    })

    const path = await screen.findByRole('navigation', { name: 'App path' })
    expect(path.textContent).toBe('Posts / Launch video')
    expect(screen.queryByRole('link', { name: 'notes' })).toBeNull()
    expect(Array.from(path.querySelectorAll('a'), (link) => link.getAttribute('href'))).toEqual([
      '/field_notes', '/field_notes/notes/3',
    ])
  })

  it('puts the parents between the app and its settings when there is no column', async () => {
    renderAt('/field_notes/notes/7', 'note', {
      ...NOTES,
      parents: [{ block: 'link', label: 'Notes', page: 'notes', arguments: {}, url: '', subject: null }],
    }, {
      home: <a href="/field_notes">Field Notes</a>,
      controls: <a href="/apps/field_notes/settings" aria-label="Settings" />,
    })

    await screen.findByRole('link', { name: 'Notes' })
    const path = screen.getByRole('navigation', { name: 'App path' })
    expect(path.textContent).toBe('Field Notes / Notes')
    expect(within(path).getAllByRole('link').at(-1)).toBe(screen.getByRole('link', { name: 'Settings' }))
  })

  it('takes a parameterized detail page back to its longest declared prefix', async () => {
    renderAt('/field_notes/notes/7', 'note', {
      title: 'Note 7',
      description: '',
      controls: [],
      blocks: [],
      follows: null,
    })

    await waitFor(() => expect(screen.getByRole('link', { name: 'notes' })).toBeTruthy())
    expect(screen.getByRole('link', { name: 'notes' }).getAttribute('href')).toBe('/field_notes')
  })

  it('takes a parameterized child back to the page it was declared under', async () => {
    const { container } = renderAt('/field_notes/notes/7/runs/9', 'note_run', {
      title: 'Run 9',
      description: '',
      controls: [],
      blocks: [],
      follows: null,
    })

    await waitFor(() => expect(screen.getByRole('link', { name: 'note' })).toBeTruthy())
    expect(screen.getByRole('link', { name: 'note' }).getAttribute('href')).toBe(
      '/field_notes/notes/7',
    )
    expect(container.querySelector('.dui-tabs')).toBeNull()
  })

  it('stays off a static page', async () => {
    const { container } = renderAt('/field_notes', 'notes', NOTES)

    await waitFor(() => expect(screen.getByText('Notes')).toBeTruthy())
    expect(container.querySelector('.dui-parent')).toBeNull()
  })

  it('rereads the page when a filter changes and strips the parked decision from the read', async () => {
    const snapshot: PageSnapshot = {
      ...NOTES,
      filters: [
        {
          field: 'select',
          name: 'status',
          label: 'Status',
          helpText: '',
          isRequired: false,
          options: [
            { value: '', label: 'Any' },
            { value: 'todo', label: 'Todo' },
          ],
          value: '',
        },
      ],
    }
    renderAt('/field_notes?run=abc&parkedAt=x', 'notes', snapshot)

    await waitFor(() => expect(screen.getByLabelText('Status')).toBeTruthy())
    expect(readPage).toHaveBeenCalledWith('field_notes', '')

    fireEvent.change(screen.getByLabelText('Status'), { target: { value: 'todo' } })

    await waitFor(() => expect(readPage).toHaveBeenCalledWith('field_notes', '', 'status=todo'))
  })

  it('puts the numbers on top of a page above its filters', async () => {
    renderAt('/field_notes', 'notes', {
      ...NOTES,
      blocks: [{
        block: 'metrics', title: '',
        metrics: [{ label: 'Open notes', value: { value: 'number', number: 3, unit: '', tone: 'neutral' }, description: '' }],
      }],
      filters: [{ field: 'select', name: 'status', label: 'Status', helpText: '', isRequired: false, options: [{ value: '', label: 'Any' }], value: '' }],
    })
    const filter = await screen.findByLabelText('Status')
    const position = screen.getByText('Open notes').compareDocumentPosition(filter)
    expect(position & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('keeps the calendar and the focus on its arrow while the next month loads', async () => {
    const calendar = (month: string): PageSnapshot => ({ ...NOTES, blocks: [{ block: 'calendar', month, items: [] }] })
    renderAt('/field_notes', 'notes', calendar('2026-12-01'))
    const next = await screen.findByRole('link', { name: 'Next month' })
    let finishRead!: (page: PageSnapshot) => void
    readPage.mockReturnValueOnce(new Promise((resolve) => {
      finishRead = resolve
    }))
    next.focus()
    fireEvent.click(next)

    await waitFor(() => expect(readPage).toHaveBeenLastCalledWith('field_notes', '', 'month=2027-01-01'))
    expect(screen.getByRole('heading', { name: 'December 2026' })).toBeTruthy()
    await act(async () => finishRead(calendar('2027-01-01')))
    expect(await screen.findByRole('heading', { name: 'January 2027' })).toBeTruthy()
    expect(document.activeElement).toBe(next)
  })

  it('shows a radio filter as a segment and changes only its own value in the address', async () => {
    const view = {
      field: 'radio' as const, name: 'view', label: 'View', helpText: '', isRequired: false,
      options: [{ value: '', label: 'List' }, { value: 'calendar', label: 'Calendar' }],
      value: '',
    }
    renderAt('/field_notes?month=2026-12-01', 'notes', { ...NOTES, filters: [view] })
    const group = await screen.findByRole('radiogroup', { name: 'View' })
    expect(group.closest('.dui-filters')).toBeTruthy()
    readPage.mockResolvedValue({ ...NOTES, filters: [{ ...view, value: 'calendar' }] })
    fireEvent.click(within(group).getByRole('radio', { name: 'Calendar' }))
    await waitFor(() => expect(readPage).toHaveBeenCalledWith('field_notes', '', 'month=2026-12-01&view=calendar'))
    await screen.findByRole('radio', { name: 'Calendar', checked: true })
    readPage.mockClear().mockResolvedValue({ ...NOTES, filters: [view] })
    fireEvent.click(screen.getByRole('radio', { name: 'List' }))
    await waitFor(() => expect(readPage).toHaveBeenCalledWith('field_notes', '', 'month=2026-12-01'))
  })

  it('pins the chrome and fills the body when the page is a split', async () => {
    const { container } = renderAt('/field_notes', 'notes', {
      ...NOTES,
      blocks: [
        {
          block: 'columns',
          layout: 'split',
          blocks: [
            { block: 'text', text: 'threads' },
            { block: 'text', text: 'reading' },
          ],
        },
      ],
    })

    await waitFor(() => expect(screen.getByText('threads')).toBeTruthy())
    expect(container.querySelector('.dui-page-split')?.getAttribute('data-scroll')).toBe('internal')
    expect(container.querySelector('.page-shell-header')?.textContent).toContain('Notes')
    expect(container.querySelector('.dui-columns-split')).toBeTruthy()
  })

  it('does not pin the chrome when a split sits beside another block', async () => {
    const { container } = renderAt('/field_notes', 'notes', {
      ...NOTES,
      blocks: [
        { block: 'text', text: 'above' },
        {
          block: 'columns',
          layout: 'split',
          blocks: [
            { block: 'text', text: 'threads' },
            { block: 'text', text: 'reading' },
          ],
        },
      ],
    })

    await waitFor(() => expect(screen.getByText('threads')).toBeTruthy())
    expect(container.querySelector('.dui-page-split')).toBeNull()
    expect(container.querySelector('.dui-columns-split')).toBeTruthy()
  })
})

describe('a page snapshot the renderer cannot walk', () => {
  it('stays inside the app surface', async () => {
    const broken = { title: 'Notes', description: '', blocks: [{ block: 'section' }] }
    renderAt('/field_notes', 'notes', broken as unknown as PageSnapshot)

    await waitFor(() =>
      expect(screen.getByText('This page did not load')).toBeTruthy(),
    )
    expect(screen.getByText('Druks could not read it. Try again.')).toBeTruthy()
  })
})

describe('the tabs on a generated row', () => {
  it('leaves a single related list inline until Activity needs a tab', async () => {
    renderAt('/field_notes/notes/7', 'note', {
      ...NOTES, activityTab: '', tabCounts: { note_history: 0 },
    })
    await screen.findByText('a jotted observation')
    expect(screen.queryByText('note history')).toBeNull()
  })

  it('links the fourth related failure to its list on the same page', async () => {
    renderAt('/field_notes/notes/7', 'note', {
      ...NOTES, activityTab: '', tabCounts: { note_history: 4 },
      relatedMore: { block: 'link', url: '#list_replies', label: '1 more reply', page: '', arguments: {}, subject: null },
      blocks: [
        { block: 'list', title: '', items: ['One', 'Two', 'Three', 'Four'].map((text) => ({
          value: 'text', text, meta: 'Review', detail: 'No address.', description: '', link: null, image: null,
        })) },
        { block: 'section', title: 'Replies', name: 'list_replies', count: 4, blocks: [], controls: [], follows: null },
      ],
    })
    const more = await screen.findByRole('link', { name: '1 more reply' })
    expect(more.getAttribute('href')).toBe('#list_replies')
    expect(document.getElementById('list_replies')?.textContent).toContain('Replies')
    expect(screen.getAllByRole('listitem')).toHaveLength(3)
  })

  it('keeps a saved tab address and its zero count available', async () => {
    renderAt('/field_notes/notes/7/history', 'note_history', {
      ...NOTES, activityTab: '', tabCounts: { note_history: 0 },
    })
    const tab = await screen.findByRole('link', { name: 'note history 0' })
    expect(tab.getAttribute('aria-current')).toBe('page')
  })
})
