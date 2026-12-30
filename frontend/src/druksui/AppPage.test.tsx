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
    operations: [{ id: 'write_note', method: 'POST', path: '/api/field_notes/notes' }],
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

  // The shell writes edit=1 and reads no other value.
  it.each(['0', 'true'])('offers Edit for edit=%s', async (value) => {
    renderAt(`/field_notes/notes/7?edit=${value}`, 'note', note)
    const edit = await screen.findByRole('link', { name: 'Edit' })
    expect(edit.getAttribute('href')).toBe('/field_notes/notes/7?edit=1')
    expect(screen.queryByRole('textbox')).toBeNull()
  })
})

describe('the post preview on an add page', () => {
  const field = { helpText: '', isRequired: false }
  const call = { fields: { text: 'body', file: 'clip', cover: 'poster' }, time: 'planned_at' }
  const page = {
    ...NOTES,
    title: 'Add post',
    accountCalls: [
      { ...call, call: 'facebook_pages.publish_post', account: 'pages' },
      { ...call, call: 'facebook_pages.send_private_reply', account: 'pages' },
      { ...call, call: 'instagram.publish_post', account: 'profiles' },
    ],
    blocks: [{
      block: 'form', title: '', description: '', submit: 'button', layout: 'inplace', extraActions: [],
      fields: [
        { ...field, field: 'text_area', label: 'Text', name: 'body', value: '', placeholder: '', rows: 4 },
        { ...field, field: 'upload', label: 'File', name: 'clip', accept: '' },
        { ...field, field: 'upload', label: 'Cover', name: 'poster', accept: '' },
        {
          ...field, field: 'multi_select', label: 'Facebook Pages', name: 'pages', value: [],
          options: [{ value: '1', label: 'Druks' }],
        },
        {
          ...field, field: 'multi_select', label: 'Instagram', name: 'profiles', value: [],
          options: [{ value: '1', label: 'druks.ai' }, { value: '2', label: 'getdruks' }],
        },
        { ...field, field: 'date_time', label: 'Planned at', name: 'planned_at', value: null },
      ],
      action: {
        block: 'action', label: 'Add post', operation: 'write_note', arguments: {}, fields: [],
        tone: 'primary', confirm: '', refresh: 'page',
        link: { block: 'link', label: 'Notes', page: 'notes', arguments: {}, url: '', subject: null },
      },
    }],
  } satisfies PageSnapshot

  afterEach(() => vi.unstubAllGlobals())

  it('asks for an account until the person picks one', async () => {
    renderAt('/field_notes/notes/new', 'new_note', page)
    await screen.findByText('Pick an account to see the post.')
    expect(screen.queryByRole('tablist')).toBeNull()
  })

  it('uses the selected Page when the post goes to one account', async () => {
    renderAt('/field_notes/notes/new', 'new_note', {
      ...page,
      accountCalls: [{ call: 'facebook_pages.publish_post', account: 'page', fields: { text: 'message' }, time: null }],
      blocks: [{
        ...page.blocks[0]!,
        fields: [
          { ...field, field: 'text', label: 'Text', name: 'message', value: 'Hello', placeholder: '' },
          {
            ...field, field: 'select', label: 'Page', name: 'page', value: '1',
            options: [{ value: '1', label: 'North' }, { value: '2', label: 'South' }],
          },
        ],
      }],
    })
    fireEvent.change(await screen.findByRole('combobox'), { target: { value: '2' } })
    expect(screen.getByRole('tab').textContent).toBe('Facebook · South')
    expect(within(screen.getByRole('article')).getByText('Hello')).toBeTruthy()
  })

  it('keeps the open account until the person removes it, then opens the first in form order', async () => {
    renderAt('/field_notes/notes/new', 'new_note', page)
    const last = await screen.findByRole('checkbox', { name: 'getdruks' })
    fireEvent.click(last)
    fireEvent.click(screen.getByRole('checkbox', { name: 'Druks' }))
    fireEvent.click(screen.getByRole('checkbox', { name: 'druks.ai' }))
    expect(screen.getByRole('tab', { selected: true }).textContent).toBe('Instagram · getdruks')
    fireEvent.click(last)
    expect(screen.getAllByRole('tab').map((tab) => tab.textContent)).toEqual([
      'Facebook · Druks', 'Instagram · druks.ai',
    ])
    fireEvent.click(last)
    expect(screen.getByRole('tab', { selected: true }).textContent).toBe('Facebook · Druks')
  })

  it('moves focus and changes the network with the arrow keys', async () => {
    renderAt('/field_notes/notes/new', 'new_note', page)
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Druks' }))
    fireEvent.click(screen.getByRole('checkbox', { name: 'druks.ai' }))
    const facebook = screen.getByRole('tab', { name: 'Facebook · Druks' })
    const instagram = screen.getByRole('tab', { name: 'Instagram · druks.ai' })
    facebook.focus()
    fireEvent.keyDown(facebook, { key: 'ArrowRight' })
    expect(document.activeElement).toBe(instagram)
    expect(screen.getByRole('tabpanel', { name: 'Instagram · druks.ai' })).toBeTruthy()
    expect(screen.getByRole('article', { name: 'Preview of the Instagram post' })).toBeTruthy()
    fireEvent.keyDown(instagram, { key: 'ArrowLeft' })
    expect(document.activeElement).toBe(facebook)
    expect(screen.getByRole('tab', { selected: true })).toBe(facebook)
  })

  it('shows the text and the planned time as the person types', async () => {
    renderAt('/field_notes/notes/new', 'new_note', page)
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Druks' }))
    fireEvent.change(screen.getByLabelText('Text'), { target: { value: 'One price' } })
    fireEvent.change(screen.getByLabelText('Planned at'), { target: { value: '2027-01-05T09:00' } })
    const preview = within(screen.getByRole('article'))
    expect(preview.getByText('One price')).toBeTruthy()
    expect(preview.getByText('5 January at 09:00')).toBeTruthy()
  })

  it('shows the picked picture before upload and uses the cover only for a video', async () => {
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = vi.fn((file: File) => `blob:${file.name}`)
      static revokeObjectURL = vi.fn()
    })
    const { unmount } = renderAt('/field_notes/notes/new', 'new_note', page)
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Druks' }))
    expect(screen.getByText('Only for a video')).toBeTruthy()
    expect(screen.getByText('No file')).toBeTruthy()
    const cover = new File(['cover'], 'cover.jpg', { type: 'image/jpeg' })
    const picture = new File(['photo'], 'photo.jpg', { type: 'image/jpeg' })
    const video = new File(['clip'], 'clip.mp4', { type: 'video/mp4' })
    fireEvent.change(screen.getByLabelText('Cover'), { target: { files: [cover] } })
    const preview = within(screen.getByRole('article'))
    expect(preview.queryByRole('img')).toBeNull()
    fireEvent.change(screen.getByLabelText('File'), { target: { files: [picture] } })
    expect(preview.getByRole('img').getAttribute('src')).toBe('blob:photo.jpg')
    fireEvent.change(screen.getByLabelText('File'), { target: { files: [video] } })
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:photo.jpg')
    const movie = preview.getByLabelText('clip.mp4')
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
        blocks: [],
        redirect: { ...list, page: '', label: '', subject: { subjectType: 'note', subjectId: '7' } },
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

    await screen.findByRole('heading', { name: 'Draft' })
    return { memory, message, showMessage }
  }

  it('replaces the generated home with the only note and keeps the action message', async () => {
    const { memory, message, showMessage } = await openHomeWithOneNote()
    expect(memory.history).toEqual(['/', '/field_notes/note/7'])
    expect(showMessage).toHaveBeenCalledWith(message, '/field_notes/note/7')
  })

  it('keeps the history and list links on the only note', async () => {
    const { memory } = await openHomeWithOneNote()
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
    expect(write.classList.contains('druks-button--compact')).toBe(true)
    const cancel = screen.getByRole('link', { name: 'Cancel' })
    expect(cancel.classList.contains('druks-button--primary')).toBe(false)
    const text = screen.getByRole('link', { name: 'Open composer' })
    expect(text.classList.contains('druks-button--primary')).toBe(false)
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

  it('shows an app-scoped error with a retry, not a broken shell', async () => {
    listApps.mockResolvedValue(ROSTER)
    readPage.mockRejectedValue(new Error('page function raised'))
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
      expect(screen.getByText('Field Notes could not render this page')).toBeTruthy(),
    )
    expect(screen.getByText('try again')).toBeTruthy()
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
    expect(screen.queryByText(/could not render/)).toBeNull()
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

    expect(await screen.findByText('This page does not exist')).toBeTruthy()
    expect(screen.getByText('Druks has no note with the id 7.')).toBeTruthy()
    expect(screen.queryByText('a jotted observation')).toBeNull()
    expect(screen.queryByText(/could not render/)).toBeNull()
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

    expect(await screen.findByText('This page does not exist')).toBeTruthy()
    expect(screen.getByText('Someone deleted it, or the address has a wrong id.')).toBeTruthy()
    expect(screen.queryByText(/could not render/)).toBeNull()
    expect(screen.queryByText(/VALIDATION_ERROR/)).toBeNull()
  })
})

describe('tabs', () => {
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
    expect(group.closest('.dui-switches')).toBeTruthy()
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
      expect(screen.getByText('Field Notes could not render this page')).toBeTruthy(),
    )
    expect(screen.getByText('the page snapshot was not renderable')).toBeTruthy()
  })
})
