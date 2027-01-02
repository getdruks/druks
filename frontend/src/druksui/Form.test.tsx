import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Route, Router, Switch } from 'wouter'
import { memoryLocation } from 'wouter/memory-location'

import { ApiError, api } from '../api/client'
import type { Action, App, Block, CardBlock, Field, Operation, PageEntry, PageSnapshot } from '../api/types'
import { Page } from '../components/Page'
import { ActionMessageProvider } from '../components/MessageBar'
import { AppPage } from './AppPage'
import { Blocks } from './Blocks'
import { pageQueryKey, PagesContext } from './pages'

vi.mock('../api/client', async () => {
  const real = await vi.importActual<typeof import('../api/client')>('../api/client')
  return {
    ApiError: real.ApiError,
    api: { callOperation: vi.fn(), readPage: vi.fn(), upload: vi.fn(), listApps: vi.fn() },
  }
})
// A zone with summer time, so that a typed time takes the offset of its own date.
vi.mock('../lib/preferences', async () => ({
  ...(await vi.importActual<typeof import('../lib/preferences')>('../lib/preferences')),
  useTimezone: () => 'America/New_York',
}))

const callOperation = vi.mocked(api.callOperation)
const upload = vi.mocked(api.upload)
const readPage = vi.mocked(api.readPage)
const listApps = vi.mocked(api.listApps)

const PAGES: PageEntry[] = [
  {
    name: 'notes',
    label: 'notes',
    path: '/field_notes',
    parent: '',
    subjectType: '',
    order: 0,
  },
]
const OPERATIONS: Operation[] = [
  { id: 'start_digest', method: 'POST', path: '/api/apps/field_notes/actions/workflows/digest/start' },
  { id: 'write_note', method: 'POST', path: '/api/apps/field_notes/notes' },
  { id: 'edit_note', method: 'PATCH', path: '/api/apps/field_notes/actions/records/note/{row_id}/edit' },
  { id: 'clear_gist', method: 'POST', path: '/api/apps/field_notes/notes/{note_id}/gist' },
  { id: 'summarize', method: 'POST', path: '/api/apps/field_notes/notes/{note_id}/summary' },
]

beforeEach(() => {
  callOperation.mockResolvedValue(undefined)
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL = vi.fn(() => 'blob:photo')
    static revokeObjectURL = vi.fn()
  })
})
afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  vi.unstubAllGlobals()
})

function renderBlocks(blocks: Block[], editHref?: string, manifest = false) {
  const location = memoryLocation({ path: '/field_notes/notes/new', record: true })
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const rendered = render(<Blocks blocks={blocks} />, {
    wrapper: ({ children }) => (
      <QueryClientProvider client={queryClient}>
        <Router hook={location.hook} searchHook={location.searchHook}>
          <ActionMessageProvider>
            <PagesContext.Provider value={{ app: 'field_notes', pages: PAGES, operations: OPERATIONS, editHref, manifest }}>
              <Page>{children}</Page>
            </PagesContext.Provider>
          </ActionMessageProvider>
        </Router>
      </QueryClientProvider>
    ),
  })
  return { ...rendered, queryClient, location }
}

function dialogAction(label: string) {
  return within(screen.getByRole('dialog', { name: label })).getByRole('button', { name: label })
}

const ROSTER: App[] = [
  {
    name: 'field_notes',
    icon: 'notebook',
    description: '',
    builtin: false,
    subjectTypes: [],
    hasFrontend: false,
    hasAppFile: false,
    navigation: [],
    pages: [...PAGES, {
      name: 'new_note',
      label: 'new note',
      path: '/field_notes/notes/new',
      parent: '',
      subjectType: '',
      order: 0,
    }],
    operations: OPERATIONS,
  },
]

function notePage(fields: Field[]): PageSnapshot {
  return { title: 'New note', description: '', controls: [], blocks: [form(fields)], follows: null }
}

function renderPage(path = '/field_notes/notes/new') {
  listApps.mockResolvedValue(ROSTER)
  const memory = memoryLocation({ path, record: true })
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const rendered = render(
    <QueryClientProvider client={queryClient}>
      <Router hook={memory.hook} searchHook={memory.searchHook}>
        <ActionMessageProvider>
          <Switch>
            <Route key="notes" path="/field_notes"><AppPage app="field_notes" page="notes" /></Route>
            <Route key="new_note" path="/field_notes/notes/new"><AppPage app="field_notes" page="new_note" /></Route>
          </Switch>
        </ActionMessageProvider>
      </Router>
    </QueryClientProvider>,
  )
  return { ...rendered, memory, queryClient }
}

function action(overrides: Partial<Action> = {}): Action {
  return {
    block: 'action',
    label: 'Save',
    operation: 'write_note',
    arguments: {},
    fields: [],
    tone: 'primary',
    confirm: '',
    refresh: 'page',
    link: null,
    ...overrides,
  }
}

function form(
  fields: Field[],
  sends = action(),
  extras: {
    submit?: 'button' | 'change'
    layout?: 'stack' | 'prose' | 'row' | 'inplace'
    extraActions?: Action[]
  } = {},
): Extract<Block, { block: 'form' }> {
  return {
    block: 'form',
    title: 'New note',
    description: 'What did you see?',
    fields,
    action: sends,
    extraActions: [],
    submit: 'button',
    layout: 'stack',
    ...extras,
  }
}

const BODY = {
  field: 'text',
  name: 'body',
  label: 'Note',
  value: '',
  placeholder: 'Fan noise.',
  helpText: 'One line is enough.',
  isRequired: false,
} satisfies Field

const REQUIRED_BODY: Field = { ...BODY, isRequired: true }
const AUTHOR = { ...BODY, name: 'author', label: 'Author', value: 'Ana' }

const PHOTO: Field = {
  field: 'upload',
  name: 'photo',
  label: 'Photo',
  accept: 'image/*',
  helpText: '',
  isRequired: false,
}

const PHOTOS: Field = {
  field: 'multi_upload',
  name: 'photos',
  label: 'Photos',
  accept: 'image/*',
  helpText: 'Pictures of the shop.',
  isRequired: false,
}

const SHOPFRONT = new File(['front'], 'shopfront.jpg', { type: 'image/jpeg' })
const INTERIOR = new File(['inside'], 'interior.jpg', { type: 'image/jpeg' })

const SECRET: Field = {
  field: 'secret',
  name: 'token',
  label: 'Access token',
  helpText: 'From your account settings.',
  isRequired: false,
}

const REPOS: Field = {
  field: 'multi_select',
  name: 'repos',
  label: 'Repositories',
  options: [
    { value: 'acme/api', label: 'acme/api' },
    { value: 'acme/web', label: 'acme/web' },
    { value: 'beta/docs', label: 'beta/docs' },
  ],
  value: [],
  helpText: '',
  isRequired: false,
  isSearchable: true,
}

describe('the page menu', () => {
  const page: PageSnapshot = {
    ...notePage([]),
    blocks: [],
    controls: [{
      block: 'menu',
      label: 'Start',
      controls: [
        action({ label: 'Clear gist', operation: 'clear_gist', arguments: { note_id: 7 }, tone: 'danger' }),
        action({ label: 'Summarize', operation: 'summarize', arguments: { note_id: 7 }, fields: [BODY] }),
      ],
    }],
  }

  it('marks only Clear gist as a danger action in the menu', async () => {
    readPage.mockResolvedValue(page)
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Start' }))
    expect(screen.getByRole('menuitem', { name: 'Clear gist' }).dataset.tone).toBe('danger')
    expect(screen.getByRole('menuitem', { name: 'Summarize' }).dataset.tone).not.toBe('danger')
  })

  it('opens with Enter, moves with the arrows and returns focus on Escape', async () => {
    readPage.mockResolvedValue(page)
    renderPage()
    const start = await screen.findByRole('button', { name: 'Start' })
    fireEvent.keyDown(start, { key: 'Enter' })
    const menu = screen.getByRole('menu', { name: 'Start' })
    const items = within(menu).getAllByRole('menuitem')
    expect(items.map((item) => item.textContent)).toEqual(['Clear gist', 'Summarize'])
    expect(document.activeElement).toBe(items[0])
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowDown' })
    expect(document.activeElement).toBe(items[1])
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowUp' })
    expect(document.activeElement).toBe(items[0])
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' })
    expect(screen.queryByRole('menu')).toBeNull()
    expect(document.activeElement).toBe(start)
  })

  it('says that Start opens a menu and whether the menu is open, and closes it on Tab', async () => {
    readPage.mockResolvedValue(page)
    renderPage()
    const start = await screen.findByRole('button', { name: 'Start' })
    expect(start.getAttribute('aria-haspopup')).toBe('menu')
    expect(start.getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(start)
    expect(start.getAttribute('aria-expanded')).toBe('true')
    fireEvent.keyDown(screen.getByRole('menuitem', { name: 'Summarize' }), { key: 'Tab' })
    expect(screen.queryByRole('menu')).toBeNull()
    expect(start.getAttribute('aria-expanded')).toBe('false')
    expect(document.activeElement).toBe(start)
  })

  it('moves from an action to a link of the menu with the arrows', async () => {
    readPage.mockResolvedValue({
      ...notePage([]),
      controls: [{
        block: 'menu',
        label: 'Notes',
        controls: [
          action({ label: 'Clear gist', operation: 'clear_gist', arguments: { note_id: 7 } }),
          { block: 'link', label: 'Recent', page: 'notes', arguments: {}, url: '', subject: null },
        ],
      }],
    })
    renderPage()
    fireEvent.keyDown(await screen.findByRole('button', { name: 'Notes' }), { key: 'Enter' })
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowDown' })
    expect(document.activeElement).toBe(screen.getByRole('menuitem', { name: 'Recent' }))
  })

  it('starts an item without inputs as soon as the person selects it', async () => {
    readPage.mockResolvedValue(page)
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Start' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Clear gist' }))
    await waitFor(() => expect(callOperation).toHaveBeenCalledWith(
      'POST', '/api/apps/field_notes/notes/7/gist', {},
    ))
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('marks an item whose operation the app lacks, and returns the focus after a question', async () => {
    readPage.mockResolvedValue({
      ...notePage([]),
      controls: [{
        block: 'menu',
        label: 'Start',
        controls: [
          action({ label: 'Clear gist', operation: 'clear_gist', arguments: { note_id: 7 }, confirm: 'Clear the gist?' }),
          action({ label: 'Publish', operation: 'publish' }),
        ],
      }],
    })
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Start' }))
    const broken = screen.getByRole('menuitem', { name: 'Publish' })
    expect(broken.getAttribute('aria-disabled')).toBe('true')
    fireEvent.click(broken)
    expect(callOperation).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('menuitem', { name: 'Clear gist' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Back' }))
    const start = await screen.findByRole('button', { name: 'Start' })
    await waitFor(() => expect(document.activeElement).toBe(start))
  })

  it('sends the row and its inputs when the person submits the dialog', async () => {
    readPage.mockResolvedValue(page)
    renderPage()
    const start = await screen.findByRole('button', { name: 'Start' })
    fireEvent.click(start)
    fireEvent.click(screen.getByRole('menuitem', { name: 'Summarize' }))
    const dialog = within(screen.getByRole('dialog', { name: 'Summarize' }))
    expect(screen.queryByRole('menu')).toBeNull()
    fireEvent.change(dialog.getByLabelText('Note'), { target: { value: 'Fan noise' } })
    expect(callOperation).not.toHaveBeenCalled()
    fireEvent.click(dialog.getByRole('button', { name: 'Summarize' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(callOperation).toHaveBeenCalledWith(
      'POST', '/api/apps/field_notes/notes/7/summary', { body: 'Fan noise' },
    )
    expect(document.activeElement).toBe(start)
  })

  it('opens a link in the menu without calling an operation', async () => {
    readPage.mockResolvedValue({
      ...notePage([]),
      controls: [{
        block: 'menu',
        label: 'Notes',
        controls: [
          { block: 'link', label: 'Recent', page: 'notes', arguments: { limit: '3' }, url: '', subject: null },
        ],
      }],
    })
    const { memory } = renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Notes' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Recent' }))
    expect(memory.history.at(-1)).toBe('/field_notes?limit=3')
    expect(callOperation).not.toHaveBeenCalled()
  })
})

describe('a form on a cached page', () => {
  const path = '/field_notes/notes/new?mode=draft'
  const key = pageQueryKey('field_notes', '/notes/new', 'mode=draft')

  function draft(value: string): PageSnapshot {
    return {
      ...notePage([]),
      blocks: [{
        block: 'columns', layout: 'sidebar', blocks: [
          { block: 'stack', gap: 'medium', blocks: [form([{ ...BODY, value }])] },
          { block: 'text', text: 'Details' },
        ],
      }],
    }
  }

  async function openCachedDraft(cached: PageSnapshot) {
    readPage.mockResolvedValueOnce(notePage([]))
    const { memory, queryClient } = renderPage('/field_notes')
    await screen.findByText('Save')
    queryClient.setQueryData(key, cached)
    act(() => memory.navigate(path))
    expect(screen.getByText('Loading Field Notes')).toBeTruthy()
    expect(screen.queryByLabelText(/Note/)).toBeNull()
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
  }

  it('waits for the saved values of a nested form before showing its inputs', async () => {
    readPage.mockResolvedValue(draft('Latest draft'))
    await openCachedDraft(draft('Old draft'))
    expect(await screen.findByDisplayValue('Latest draft')).toBeTruthy()
    expect(readPage).toHaveBeenLastCalledWith('field_notes', '/notes/new', 'mode=draft')
  })

  it.each([
    { ...BODY, field: 'checkbox', value: false },
    { ...BODY, field: 'number', value: 0, minimum: null, maximum: null, step: null },
    { ...REQUIRED_BODY, field: 'select', value: '', options: [{ label: 'Fan', value: 'fan' }] },
  ] satisfies Field[])('waits for the initial value of a $field field', async (field) => {
    readPage.mockResolvedValue(draft('Latest draft'))
    await openCachedDraft(notePage([field]))
    await screen.findByDisplayValue('Latest draft')
  })

  it('offers a retry when it cannot read the saved values', async () => {
    readPage.mockRejectedValue(new Error('Read failed'))
    await openCachedDraft(draft('Old draft'))
    await screen.findByText('This page did not load', {}, { timeout: 3000 })
    expect(screen.queryByLabelText('Note')).toBeNull()
    readPage.mockResolvedValue(draft('Latest draft'))
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByDisplayValue('Latest draft')).toBeTruthy()
  })

  it('keeps the text, focus and scroll of an add form while the page refreshes', async () => {
    const add = {
      ...notePage([BODY, PHOTO, PHOTOS, SECRET]),
      filters: [{ ...BODY, name: 'author', label: 'Author', value: 'Ana' }],
    }
    readPage.mockResolvedValueOnce(notePage([])).mockResolvedValue({ ...add, title: 'Fresh notes' })
    const { memory, queryClient } = renderPage('/field_notes')
    await screen.findByText('Save')
    queryClient.setQueryData(pageQueryKey('field_notes', '/notes/new', 'author=Ana'), add)
    act(() => memory.navigate('/field_notes/notes/new?author=Ana'))
    const input = screen.getByLabelText('Note')
    const page = input.closest('.page-shell')!
    page.scrollTop = 90
    input.focus()
    fireEvent.change(input, { target: { value: 'Fan noise' } })
    await screen.findByRole('heading', { name: 'Fresh notes' })
    expect(screen.getByDisplayValue('Fan noise')).toBe(input)
    expect(document.activeElement).toBe(input)
    expect(input.closest('.page-shell')?.scrollTop).toBe(90)
  })
})

describe('a form under blocks that come and go', () => {
  function card(title: string): CardBlock {
    return { block: 'card', title, description: '', blocks: [], controls: [] }
  }

  function comments(thread: CardBlock[]): Block {
    return {
      block: 'section',
      title: 'Comments',
      name: 'comments',
      controls: [],
      follows: null,
      blocks: [...thread, form([BODY])],
    }
  }

  it.each([
    { change: 'a card comes above it', before: [form([BODY])], after: [card('What happened'), form([BODY])] },
    { change: 'the card above it goes', before: [card('What happened'), form([BODY])], after: [form([BODY])] },
    {
      change: 'a second comment comes above it',
      before: [comments([card('First')])],
      after: [comments([card('First'), card('Second')])],
    },
  ])('keeps the typed text when $change', ({ before, after }) => {
    const { rerender } = renderBlocks(before)
    const input = screen.getByLabelText(/Note/)
    fireEvent.change(input, { target: { value: 'Fan noise' } })

    rerender(<Blocks blocks={after} />)

    expect(screen.getByDisplayValue('Fan noise')).toBe(input)
  })
})

// A long text measures itself while nobody edits, and jsdom has no ResizeObserver.
function stubResizeObserver() {
  vi.stubGlobal('ResizeObserver', class {
    observe() {}
    disconnect() {}
  })
}

describe('one in-place form for reading and editing', () => {
  const heldFile = { id: '7', name: 'rack.png', contentType: 'image/png', size: 512, url: '/api/files/7' }

  beforeEach(stubResizeObserver)
  afterEach(() => {
    vi.restoreAllMocks()
  })

  function noteWithForm(fields: Field[], save = action()): PageSnapshot {
    return { ...notePage([]), blocks: [form(fields, save, { layout: 'inplace' })] }
  }

  it('shows all fields of an add form in one card in field order', () => {
    const add = action({
      link: { block: 'link', label: 'Notes', page: 'notes', arguments: {}, url: '', subject: null },
    })
    const page = noteWithForm([
      { ...BODY, name: 'name', label: 'Name' },
      { ...BODY, field: 'text_area', label: 'Text', isMarkdown: true, rows: 4 },
      PHOTO,
      { ...PHOTO, name: 'cover', label: 'Cover' },
      { ...REPOS, options: [], isSearchable: false },
      { ...REPOS, name: 'teams', label: 'Teams', options: [], isSearchable: false },
      { ...BODY, field: 'date_time', name: 'start', label: 'Start', value: null },
      { ...BODY, field: 'date_time', name: 'end', label: 'End', value: null },
    ], add)
    renderBlocks(page.blocks)

    const card = within(screen.getByRole('region', { name: 'New note' }))
    const labels = ['Name', 'Text · Markdown', 'Photo', 'Cover', 'Repositories', 'Teams', 'Start', 'End']
    expect(card.getAllByLabelText(/./)).toEqual(labels.map((label) => card.getByLabelText(label)))
  })

  it('shows the short fields as facts in one card without inputs or required marks', async () => {
    readPage.mockResolvedValue(noteWithForm([
      { ...AUTHOR, isRequired: true },
      { ...BODY, field: 'date_time', name: 'due', label: 'Due', value: '2020-12-07T09:30:00Z' },
      { ...BODY, field: 'number', name: 'count', label: 'Count', value: 0, minimum: null, maximum: null, step: null },
      { ...BODY, field: 'checkbox', name: 'notify', label: 'Notify', value: false },
      BODY,
    ]))
    const { container } = renderPage()

    await screen.findByText('Ana')
    expect(container.querySelectorAll('.dui-card')).toHaveLength(1)
    expect(Array.from(container.querySelectorAll('.dui-fact dt'), (label) => label.textContent))
      .toEqual(['Author', 'Due', 'Count', 'Notify', 'Note'])
    expect(Array.from(container.querySelectorAll('.dui-fact dd'), (cell) => cell.textContent))
      .toEqual(['Ana', 'Mon 7 Dec 2020, 09:30', '0', 'No', ''])
    expect(container.querySelector('input, textarea, select, .dui-field-required')).toBeNull()
  })

  it('shows a near day and a date in the next year without a countdown', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-12-16T18:55:00Z'))
    try {
      readPage.mockResolvedValue(noteWithForm([
        { ...BODY, field: 'date_time', name: 'due', label: 'Due', value: '2026-12-17T09:00:00Z' },
        { ...BODY, field: 'date_time', name: 'review', label: 'Review', value: '2027-01-03T18:55:00Z' },
      ]))
      const { container } = renderPage()

      await screen.findByText('Tomorrow, 09:00')
      expect(Array.from(container.querySelectorAll('dd'), (cell) => cell.textContent))
        .toEqual(['Tomorrow, 09:00', 'Sun 3 Jan 2027, 18:55'])
    } finally {
      vi.useRealTimers()
    }
  })

  it('shows the chosen labels of a select, a radio group and a multi-select', async () => {
    const options = [{ label: 'First', value: 'a' }, { label: 'Second', value: 'b' }, { label: 'Last', value: 'c' }]
    readPage.mockResolvedValue(noteWithForm([
      { ...BODY, field: 'select', options, value: 'b' },
      { ...AUTHOR, field: 'radio', options, value: 'a' },
      { ...REPOS, field: 'multi_select', options, value: ['a', 'c'] },
    ]))
    const { container } = renderPage()

    await screen.findByText('First, Last')
    expect(Array.from(container.querySelectorAll('dd'), (cell) => cell.textContent))
      .toEqual(['Second', 'First', 'First, Last'])
    expect(container.querySelector('input, select')).toBeNull()
  })

  it('shows a saved value that no option names as it is', async () => {
    const options = [{ label: 'North', value: '101' }]
    readPage.mockResolvedValue(noteWithForm([
      { ...BODY, field: 'select', options, value: '102' },
      { ...REPOS, field: 'multi_select', options, value: ['101', '103'] },
    ]))
    const { container } = renderPage()

    await screen.findByText('North, 103')
    expect(Array.from(container.querySelectorAll('dd'), (cell) => cell.textContent))
      .toEqual(['102', 'North, 103'])
  })

  it('folds Markdown and plain text in separate cards and keeps plain line breaks', async () => {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      .mockReturnValue(new DOMRect(0, 0, 500, 300))
    const value = '**Fan noise**\nRack 3'
    readPage.mockResolvedValue(noteWithForm([
      { ...BODY, field: 'text_area', rows: 4, value, isMarkdown: true },
      AUTHOR,
      { ...BODY, field: 'text_area', name: 'copy', label: 'Copy', rows: 4, value },
    ]))
    const { container } = renderPage()

    const markdown = await screen.findByText('Fan noise', { selector: 'strong' })
    expect(markdown.closest('.dui-card')?.querySelector('.dui-card-title')?.textContent).toBe('Note')
    const cards = container.querySelectorAll('.dui-card')
    expect(cards[1]?.textContent).toContain('Ana')
    expect(cards[2]?.querySelector('.dui-card-title')?.textContent).toBe('Copy')
    expect(cards[2]?.querySelector('.dui-text')?.textContent).toBe(value)
    expect(screen.getAllByRole('button', { name: 'Show more' })).toHaveLength(2)
    expect(screen.queryByRole('textbox')).toBeNull()
  })

  it('omits empty long text, uploads and secrets and keeps the file summary on the page', async () => {
    const file = { id: '7', name: 'rack.png', contentType: 'image/png', size: 512, url: '/files/7' }
    const page = noteWithForm([{ ...BODY, field: 'text_area', rows: 3 }, PHOTO, PHOTOS, SECRET])
    page.blocks.push({ block: 'files', title: 'Attachment', files: [file] })
    readPage.mockResolvedValue(page)
    const { container } = renderPage()

    const attachment = await screen.findByRole('link', { name: file.name })
    expect(attachment.getAttribute('href')).toBe(file.url)
    expect(screen.getByText('512 B')).toBeTruthy()
    expect(container.querySelector('.dui-card, input, textarea')).toBeNull()
    expect(screen.queryByText('Access token')).toBeNull()
  })

  it('shows the values in each row under their column labels', async () => {
    readPage.mockResolvedValue(noteWithForm([{
      field: 'rows', name: 'lines', label: 'Lines', helpText: '', isRequired: false,
      fields: [AUTHOR, { ...BODY, field: 'checkbox', value: false }, SECRET], isMany: true, maxRows: null,
      value: [{ author: 'Bo', body: true }, { author: 'Sam', body: false }],
    }]))
    renderPage()

    const table = within(await screen.findByRole('table'))
    expect(table.getAllByRole('columnheader').map((header) => header.textContent)).toEqual(['Author', 'Note'])
    expect(table.getAllByRole('cell').map((cell) => cell.textContent)).toEqual(['Bo', 'Yes', 'Sam', 'No'])
  })

  it('keeps the draft when the same page sends new values during Edit', async () => {
    readPage.mockResolvedValue(noteWithForm([AUTHOR]))
    const { queryClient } = renderPage()
    fireEvent.click(await screen.findByRole('link', { name: 'Edit' }))
    const input = await screen.findByLabelText<HTMLInputElement>('Author')
    fireEvent.change(input, { target: { value: 'Draft' } })
    queryClient.setQueryData(pageQueryKey('field_notes', '/notes/new', ''), {
      ...noteWithForm([{ ...AUTHOR, value: 'Bo' }]), title: 'Changed note',
    })

    await screen.findByRole('heading', { name: 'Changed note' })
    expect(screen.getByDisplayValue('Draft')).toBe(input)
  })

  it('returns to the same query after Save and shows the new value and message', async () => {
    readPage.mockResolvedValueOnce(noteWithForm([AUTHOR]))
      .mockResolvedValue(noteWithForm([{ ...AUTHOR, value: 'Bo' }]))
    callOperation.mockResolvedValueOnce({ message: 'Note saved.' })
    const { memory } = renderPage('/field_notes/notes/new?tag=a%26b&edit=1')
    fireEvent.change(await screen.findByLabelText('Author'), { target: { value: 'Bo' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await screen.findByText('Bo')
    expect(memory.history.at(-1)).toBe('/field_notes/notes/new?tag=a%26b')
    expect(screen.getByRole('status').textContent).toBe('Note saved.')
    expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', { author: 'Bo' })
  })

  it('keeps what the person typed in another form of the page after Save', async () => {
    const page = noteWithForm([AUTHOR])
    readPage.mockResolvedValue({ ...page, blocks: [...page.blocks, form([BODY], action({ label: 'Add' }))] })
    renderPage('/field_notes/notes/new?edit=1')
    const note = await screen.findByLabelText('Note')
    fireEvent.change(note, { target: { value: 'Half of a' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await screen.findByRole('link', { name: 'Edit' })
    expect(screen.getByDisplayValue('Half of a')).toBe(note)
  })

  it('opens the inputs at once when the action has a link, and opens that link after Save', async () => {
    const link = { block: 'link', label: 'Notes', page: 'notes', arguments: {}, url: '', subject: null } as const
    readPage.mockResolvedValueOnce(noteWithForm([AUTHOR], action({ link })))
      .mockResolvedValue({ ...notePage([]), title: 'Notes', blocks: [] })
    const { memory } = renderPage()
    const author = await screen.findByLabelText('Author')
    expect(screen.queryByRole('link', { name: 'Edit' })).toBeNull()
    expect(screen.queryByRole('link', { name: 'Cancel' })).toBeNull()
    fireEvent.change(author, { target: { value: 'Bo' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await screen.findByRole('heading', { name: 'Notes' })
    expect(memory.history.at(-1)).toBe('/field_notes')
  })

  it('shows a fact in its place before and after Edit and does not send it', async () => {
    const source = { label: 'Source', value: { value: 'text', text: 'Inbox', description: '', link: null, image: null } } as const
    readPage.mockResolvedValue({
      ...notePage([]),
      blocks: [{ ...form([], action(), { layout: 'inplace' }), fields: [source, AUTHOR] }],
    })
    const { container } = renderPage()

    await screen.findByText('Inbox')
    expect(container.querySelector('.dui-form-shared > .dui-card-title')?.textContent).toBe('New note')
    expect(Array.from(container.querySelectorAll('.dui-fact dt'), (label) => label.textContent))
      .toEqual(['Source', 'Author'])
    fireEvent.click(screen.getByRole('link', { name: 'Edit' }))

    await screen.findByLabelText('Author')
    const shared = container.querySelector('.dui-form-shared')!
    expect(Array.from(shared.querySelectorAll('.dui-fact dt, .dui-field-label'), (label) => label.textContent))
      .toEqual(['Source', 'Author'])
    expect(within(shared as HTMLElement).getByText('Inbox')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', { author: 'Ana' }))
  })

  it('shows the chosen option as its link while nobody edits', async () => {
    const link = { block: 'link', label: '', page: 'notes', arguments: {}, url: '', subject: null } as const
    readPage.mockResolvedValue(noteWithForm([{
      ...BODY, field: 'select', value: 'b',
      options: [{ label: 'First', value: 'a' }, { label: 'Second', value: 'b', link }],
    }]))
    renderPage()

    const chosen = await screen.findByRole('link', { name: 'Second' })
    expect(chosen.getAttribute('href')).toBe('/field_notes')
    expect(screen.queryByRole('combobox')).toBeNull()
  })

  it('shows the picture that an upload holds, and its name with Remove during Edit', async () => {
    readPage.mockResolvedValue(noteWithForm([{ ...PHOTO, value: heldFile }]))
    const { container } = renderPage()

    const picture = await screen.findByRole('img', { name: 'rack.png' })
    expect(picture.getAttribute('src')).toBe(heldFile.url)
    expect(picture.closest('.dui-card')?.querySelector('.dui-card-title')?.textContent).toBe('Photo')
    expect(container.querySelector('input')).toBeNull()
    fireEvent.click(screen.getByRole('link', { name: 'Edit' }))

    // The click must not replace this tab, which holds the unsaved edits.
    const link = await screen.findByRole('link', { name: 'rack.png (opens in a new tab)' })
    expect(link.getAttribute('href')).toBe(heldFile.url)
    expect(link.getAttribute('target')).toBe('_blank')
    expect(screen.getByRole('img', { name: heldFile.name }).getAttribute('src')).toBe(heldFile.url)
    expect(screen.getByText('512 B')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Remove rack.png' }).textContent).toBe('Remove')
    expect(screen.getByLabelText('Photo').getAttribute('type')).toBe('file')
  })

  it('opens the document that an upload holds in a new tab', () => {
    const datasheet = { ...heldFile, name: 'rack.pdf', contentType: 'application/pdf', url: '/api/files/8' }
    const { container } = renderBlocks(
      [form([{ ...PHOTO, accept: '', value: datasheet }], action(), { layout: 'inplace' })],
      '/field_notes/notes/new?edit=1',
    )

    const link = screen.getByRole('link', { name: 'rack.pdf (opens in a new tab)' })
    expect(link.getAttribute('href')).toBe(datasheet.url)
    expect(link.getAttribute('target')).toBe('_blank')
    expect(container.querySelector('input')).toBeNull()
  })

  it('accepts a stored file in a required field without sending it again', async () => {
    renderBlocks([form([{ ...PHOTO, value: heldFile, isRequired: true }, AUTHOR], action(), { layout: 'inplace' })])
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', { author: 'Ana' }))
    expect(upload).not.toHaveBeenCalled()
  })

  it('sends null for the file that the person removed from an upload', async () => {
    renderBlocks([form([{ ...PHOTO, value: heldFile }, AUTHOR], action(), { layout: 'inplace' })])
    fireEvent.click(screen.getByRole('button', { name: 'Remove rack.png' }))
    expect(screen.queryByRole('link', { name: 'rack.png' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalledWith(
      'POST', '/api/apps/field_notes/notes', { author: 'Ana', photo: null },
    ))
  })

  it('sends the id of the file that replaces the one that an upload holds', async () => {
    upload.mockResolvedValueOnce({ ...heldFile, id: '8', name: SHOPFRONT.name })
    renderBlocks([form([{ ...PHOTO, value: heldFile }], action(), { layout: 'inplace' })])
    fireEvent.change(screen.getByLabelText('Photo'), { target: { files: [SHOPFRONT] } })
    expect(screen.queryByRole('link', { name: 'rack.png' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', { photo: '8' }))
  })

  it('clears the stored file when the person removes its replacement', async () => {
    renderBlocks([form([{ ...PHOTO, value: heldFile }])])
    fireEvent.change(screen.getByLabelText('Photo'), { target: { files: [SHOPFRONT] } })
    fireEvent.click(screen.getByRole('button', { name: 'Remove shopfront.jpg' }))

    expect(screen.getByText('No file')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', { photo: null }))
    expect(upload).not.toHaveBeenCalled()
  })

  it('sends the files that a multi-upload still holds, then the new files', async () => {
    const secondFile = { ...heldFile, id: '8', name: 'fan.png', url: '/api/files/8' }
    upload.mockResolvedValueOnce({ ...heldFile, id: '9', name: SHOPFRONT.name })
    renderBlocks([form([{ ...PHOTOS, value: [heldFile, secondFile] }], action(), { layout: 'inplace' })])
    fireEvent.change(screen.getByLabelText('Photos'), { target: { files: [SHOPFRONT] } })
    fireEvent.click(screen.getByRole('button', { name: 'Remove rack.png' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalledWith(
      'POST', '/api/apps/field_notes/notes', { photos: ['8', '9'] },
    ))
  })
})

describe('in-place editing of a generated row', () => {
  const editNote = action({ operation: 'edit_note', arguments: { row_id: '7' } })
  // One page serves both states. The address says whether the person edits.
  function rowPage(value: string, extraActions: Action[] = []): PageSnapshot {
    return {
      ...notePage([]),
      blocks: [
        form(
          [{ ...BODY, field: 'text_area', value, isMarkdown: true, rows: 4 }],
          editNote,
          { layout: 'inplace', extraActions },
        ),
      ],
    }
  }
  const note = rowPage('Fan noise')

  beforeEach(stubResizeObserver)

  it('opens a filled Markdown input under its card title', async () => {
    readPage.mockResolvedValue(note)
    renderPage()
    fireEvent.click(await screen.findByRole('link', { name: 'Edit' }))
    const input = await screen.findByDisplayValue('Fan noise')
    const title = input.closest('.dui-card')!.querySelector('.dui-card-title')!
    expect(title.querySelector('label')?.textContent).toBe('Note')
    expect(title.querySelector('span')?.textContent).toBe('Markdown')
  })

  it('stacks short fields in one card and gives each long text and file its own card', () => {
    const { container } = renderBlocks([form([
      { ...BODY, field: 'text_area', name: 'detail', label: 'Description', rows: 4 },
      BODY,
      PHOTO,
      { ...BODY, name: 'author', label: 'Author' },
      PHOTOS,
    ], action(), { layout: 'inplace' })])
    const cards = Array.from(container.querySelectorAll('.dui-card'))
    const labels = cards.map((card) => Array.from(card.querySelectorAll('label[for]'), (label) => label.textContent))
    expect(labels).toEqual([['Description'], ['Note', 'Author'], ['Photo'], ['Photos']])
    expect(screen.getByLabelText('Note').closest('.dui-form-row')).toBeNull()
  })

  it('opens the filled editor again on reload', async () => {
    readPage.mockResolvedValue(note)
    const { memory, unmount } = renderPage()
    fireEvent.click(await screen.findByRole('link', { name: 'Edit' }))
    await screen.findByDisplayValue('Fan noise')
    unmount()
    renderPage(memory.history.at(-1))
    expect(await screen.findByDisplayValue('Fan noise')).toBeTruthy()
  })

  it('sends the body from the header, leaves Edit and shows the saved row', async () => {
    readPage.mockResolvedValueOnce(note).mockResolvedValueOnce(note).mockResolvedValue(rowPage('Fan fixed'))
    callOperation.mockResolvedValueOnce({ message: '**Rack 3** saved.' })
    const { memory } = renderPage()
    fireEvent.click(await screen.findByRole('link', { name: 'Edit' }))
    fireEvent.change(await screen.findByLabelText('Note'), { target: { value: 'Fan fixed' } })
    const save = screen.getByRole('button', { name: 'Save' })
    expect(save.closest('.dui-page-head')).toBeTruthy()
    fireEvent.click(save)
    await screen.findByText('Fan fixed')
    expect(callOperation).toHaveBeenCalledWith('PATCH', '/api/apps/field_notes/actions/records/note/7/edit', {
      body: 'Fan fixed',
    })
    expect(memory.history.at(-1)).toBe('/field_notes/notes/new')
    const bar = screen.getByRole('status')
    expect(bar.textContent).toBe('Rack 3 saved.')
    expect(bar.querySelector('strong')?.textContent).toBe('Rack 3')
  })

  it('sends only the cleared field after a refresh changes another field', async () => {
    const body = { ...BODY, value: 'Fan noise' }
    const { rerender } = renderBlocks([form([body, AUTHOR], editNote, { layout: 'inplace' })])
    fireEvent.change(screen.getByLabelText('Note'), { target: { value: '' } })
    rerender(
      <Blocks blocks={[form([body, { ...AUTHOR, value: 'Sam' }], editNote, { layout: 'inplace' })]} />,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalledWith(
      'PATCH', '/api/apps/field_notes/actions/records/note/7/edit', { body: '' },
    ))
  })

  it('saves an unchanged row with an empty body, leaves Edit and shows the message', async () => {
    readPage.mockResolvedValue(note)
    callOperation.mockResolvedValueOnce({ message: '**Rack 3** saved.' })
    const { memory } = renderPage('/field_notes/notes/new?edit=1')

    fireEvent.click(await screen.findByRole('button', { name: 'Save' }))

    await screen.findByRole('link', { name: 'Edit' })
    expect(callOperation).toHaveBeenCalledWith('PATCH', '/api/apps/field_notes/actions/records/note/7/edit', {})
    expect(memory.history.at(-1)).toBe('/field_notes/notes/new')
    expect(screen.getByRole('status').textContent).toBe('Rack 3 saved.')
  })

  it('leaves out a list that the person restores to its starting value, and files that they did not choose', async () => {
    renderBlocks([form([
      { ...BODY, field: 'text_area', isList: true, rows: 3, value: 'Fan\nPump' },
      PHOTOS,
    ], editNote, { layout: 'inplace' })])
    const list = screen.getByLabelText('Note')
    fireEvent.change(list, { target: { value: 'Fan' } })
    fireEvent.change(list, { target: { value: 'Fan\nPump' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalledWith(
      'PATCH', '/api/apps/field_notes/actions/records/note/7/edit', {},
    ))
  })

  it('sends every field when the operation is a POST', async () => {
    const saveNote = action({ operation: 'summarize', arguments: { note_id: 7 } })
    renderBlocks([form([BODY, AUTHOR], saveNote, { layout: 'inplace' })])
    fireEvent.change(screen.getByLabelText('Note'), { target: { value: 'Fan noise' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalledWith(
      'POST', '/api/apps/field_notes/notes/7/summary', { body: 'Fan noise', author: 'Ana' },
    ))
  })

  it('sends every field from another button whose operation is a POST, beside a PATCH', async () => {
    const summarize = action({ label: 'Summarize', operation: 'summarize', arguments: { note_id: 7 } })
    renderBlocks([form([BODY, AUTHOR], editNote, { layout: 'inplace', extraActions: [summarize] })])
    fireEvent.click(screen.getByRole('button', { name: 'Summarize' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalledWith(
      'POST', '/api/apps/field_notes/notes/7/summary', { body: '', author: 'Ana' },
    ))
  })

  it('keeps the typed value after the server refuses Save', async () => {
    readPage.mockResolvedValue(note)
    callOperation.mockRejectedValueOnce(new ApiError('Invalid', 422, 'Choose another name.'))
    renderPage('/field_notes/notes/new?edit=1')
    fireEvent.change(await screen.findByLabelText('Note'), { target: { value: 'Draft' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await screen.findByText('Choose another name.')
    expect(screen.getByDisplayValue('Draft')).toBeTruthy()
  })

  it('ties Save in the header to the form of the inputs, and the refusal of a field to its input', async () => {
    readPage.mockResolvedValue(note)
    callOperation.mockRejectedValueOnce(
      new ApiError('validation', 422, [{ loc: ['body', 'body'], msg: 'Give a note.' }]),
    )
    renderPage('/field_notes/notes/new?edit=1')
    const input = await screen.findByLabelText<HTMLTextAreaElement>('Note')
    const save = screen.getByRole<HTMLButtonElement>('button', { name: 'Save' })
    expect(save.closest('form')).toBeNull()
    expect(save.form).toBe(input.form)
    fireEvent.click(save)

    const refusal = await screen.findByText('Give a note.')
    expect(refusal.getAttribute('role')).toBe('alert')
    expect(input.getAttribute('aria-invalid')).toBe('true')
    expect(input.getAttribute('aria-describedby')?.split(' ')).toContain(refusal.id)
  })

  it('offers Start again after Remove asked and the person pressed Cancel', async () => {
    const start = action({ label: 'Start review', operation: 'summarize', arguments: { note_id: 7 } })
    const remove = action({
      label: 'Remove note',
      operation: 'clear_gist',
      arguments: { note_id: 7 },
      tone: 'danger',
      confirm: 'Remove the note?',
    })
    readPage.mockResolvedValue({ ...rowPage('Fan noise', [remove]), controls: [start] })
    renderPage()
    fireEvent.click(await screen.findByRole('link', { name: 'Edit' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Remove note' }))
    await screen.findByText('Remove the note?')
    fireEvent.click(screen.getByRole('link', { name: 'Cancel' }))

    const startButton = await screen.findByRole('button', { name: 'Start review' })
    expect(screen.queryByText('Remove the note?')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Back' })).toBeNull()
    fireEvent.click(startButton)
    await waitFor(() => expect(callOperation).toHaveBeenCalledTimes(1))
    expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes/7/summary', {})
  })

  it('closes the refusal of Save on Cancel', async () => {
    readPage.mockResolvedValue(note)
    callOperation.mockRejectedValueOnce(new ApiError('Invalid', 422, 'Choose another name.'))
    renderPage('/field_notes/notes/new?edit=1')
    fireEvent.change(await screen.findByLabelText('Note'), { target: { value: 'Draft' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await screen.findByText('Choose another name.')
    fireEvent.click(screen.getByRole('link', { name: 'Cancel' }))

    await screen.findByText('Fan noise')
    expect(screen.queryByText('Choose another name.')).toBeNull()
  })

  it('discards the draft on Cancel and shows the original value', async () => {
    readPage.mockResolvedValue(note)
    const { memory } = renderPage()
    fireEvent.click(await screen.findByRole('link', { name: 'Edit' }))
    fireEvent.change(await screen.findByLabelText('Note'), { target: { value: 'Draft' } })
    fireEvent.click(screen.getByRole('link', { name: 'Cancel' }))
    await screen.findByText('Fan noise')
    expect(memory.history.at(-1)).toBe('/field_notes/notes/new')
    expect(callOperation).not.toHaveBeenCalled()
  })

  it('keeps the form while filtering and removes Save immediately on Cancel', async () => {
    readPage.mockResolvedValue({ ...note, filters: [{ ...BODY, name: 'author', label: 'Author' }] })
    renderPage('/field_notes/notes/new?edit=1')
    const author = await screen.findByLabelText('Author')
    fireEvent.change(author, { target: { value: 'Ana' } })
    expect(screen.getByLabelText('Author')).toBe(author)
    fireEvent.click(screen.getByRole('link', { name: 'Cancel' }))
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
    await screen.findByText('Fan noise')
  })

  it('starts a second edit at once with the values from Save, and sends no edit in a read', async () => {
    readPage.mockResolvedValueOnce(note).mockResolvedValueOnce(note).mockResolvedValue(rowPage('Fan fixed'))
    renderPage()
    fireEvent.click(await screen.findByRole('link', { name: 'Edit' }))
    fireEvent.change(await screen.findByLabelText('Note'), { target: { value: 'Fan fixed' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    fireEvent.click(await screen.findByRole('link', { name: 'Edit' }))
    expect(screen.getByDisplayValue('Fan fixed')).toBeTruthy()
    expect(readPage).not.toHaveBeenCalledWith('field_notes', '/notes/new', 'edit=1')
  })

  it('keeps an empty note on screen on Edit and fills its input from the read that Edit starts', async () => {
    readPage.mockResolvedValueOnce(rowPage('')).mockResolvedValue(note)
    renderPage()
    fireEvent.click(await screen.findByRole('link', { name: 'Edit' }))
    expect(screen.queryByText('Loading Field Notes')).toBeNull()
    const input = screen.getByLabelText<HTMLTextAreaElement>('Note')
    expect(input.value).toBe('')
    await waitFor(() => expect(input.value).toBe('Fan noise'))
  })

  it('keeps the form on screen when the read that Edit starts fails', async () => {
    readPage.mockResolvedValueOnce(note).mockRejectedValue(new Error('Read failed'))
    renderPage()
    fireEvent.click(await screen.findByRole('link', { name: 'Edit' }))
    // The first read of the page, then the three tries of the read that Edit starts.
    await waitFor(() => expect(readPage).toHaveBeenCalledTimes(4), { timeout: 3000 })
    await act(async () => {})
    expect(screen.getByDisplayValue('Fan noise')).toBeTruthy()
    expect(screen.queryByText('Read failed')).toBeNull()
  })

  it('shows the other action of the form before Cancel in the header, and Save after it', async () => {
    readPage.mockResolvedValue(rowPage('Fan noise', [action({ label: 'Remove note', tone: 'danger' })]))
    const { container } = renderPage('/field_notes/notes/new?edit=1')
    await screen.findByRole('button', { name: 'Remove note' })
    const controls = container.querySelectorAll('.dui-page-actions a, .dui-page-actions button')
    expect(Array.from(controls, (control) => control.textContent)).toEqual(['Remove note', 'Cancel', 'Save'])
  })

  it('sends no value of a multi-select when the person takes a check back', async () => {
    renderBlocks([form([{ ...REPOS, value: ['acme/api', 'beta/docs'] }], editNote, { layout: 'inplace' })])
    const first = screen.getByLabelText('acme/api')
    fireEvent.click(first)
    fireEvent.click(first)
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalledWith(
      'PATCH', '/api/apps/field_notes/actions/records/note/7/edit', {},
    ))
  })

  it('shows a danger action in the header as quiet text and asks before sending', async () => {
    readPage.mockResolvedValue(
      rowPage('Fan noise', [action({ label: 'Remove note', tone: 'danger', confirm: 'Remove this note?' })]),
    )
    renderPage('/field_notes/notes/new?edit=1')
    const remove = await screen.findByRole('button', { name: 'Remove note' })
    expect(remove.classList.contains('druks-button--quiet')).toBe(true)
    expect(remove.classList.contains('druks-button--danger')).toBe(true)
    fireEvent.click(remove)
    expect(screen.getByText('Remove this note?')).toBeTruthy()
    expect(callOperation).not.toHaveBeenCalled()
  })

  it('puts both actions of a section form in the page header', async () => {
    readPage.mockResolvedValue({
      ...notePage([]),
      blocks: [{
        block: 'section', name: 'notes', title: 'Notes', controls: [], follows: null,
        blocks: [form([BODY], action(), { layout: 'inplace', extraActions: [action({ label: 'Copy' })] })],
      }],
    })
    renderPage('/field_notes/notes/new?edit=1')
    const copy = await screen.findByRole('button', { name: 'Copy' })
    expect(copy.closest('.dui-page-head')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Save' }).closest('.dui-page-head')).toBeTruthy()
    const note = screen.getByLabelText('Note')
    expect(note.closest('[data-region="notes"]')).toBeTruthy()
    fireEvent.change(note, { target: { value: 'Fan noise' } })
    fireEvent.click(copy)
    await waitFor(() => expect(callOperation).toHaveBeenCalledWith(
      'POST', '/api/apps/field_notes/notes', { body: 'Fan noise' },
    ))
  })
})

describe('fields', () => {
  it('renders every V1 field', () => {
    renderBlocks([
      form([
        REQUIRED_BODY,
        {
          field: 'text_area',
          name: 'detail',
          label: 'Detail',
          value: '',
          placeholder: '',
          helpText: '',
          isRequired: false,
          rows: 3,
        },
        {
          field: 'number',
          name: 'budget',
          label: 'Budget',
          value: null,
          minimum: 0,
          maximum: 10,
          step: 1,
          helpText: '',
          isRequired: false,
        },
        {
          field: 'select',
          name: 'severity',
          label: 'Severity',
          options: [{ value: 'low', label: 'Low' }],
          value: 'low',
          helpText: '',
          isRequired: false,
        },
        {
          field: 'multi_select',
          name: 'tags',
          label: 'Tags',
          options: [{ value: 'rack', label: 'Rack' }],
          value: [],
          helpText: '',
          isRequired: false,
        },
        {
          field: 'radio',
          name: 'decision',
          label: 'Decision',
          options: [{ value: 'approve', label: 'Approve' }],
          value: '',
          helpText: '',
          isRequired: false,
        },
        {
          field: 'checkbox',
          name: 'notify',
          label: 'Notify the owner',
          value: false,
          helpText: '',
          isRequired: false,
        },
      ]),
    ])

    expect(screen.getByLabelText(/Note/)).toBeTruthy()
    expect((screen.getByLabelText(/Note/) as HTMLInputElement).required).toBe(true)
    expect(screen.getByLabelText(/Detail/)).toBeTruthy()
    expect((screen.getByLabelText(/Budget/) as HTMLInputElement).max).toBe('10')
    expect(screen.getByRole('combobox')).toBeTruthy()
    expect(screen.getByRole('group', { name: 'Tags' })).toBeTruthy()
    expect(screen.getByRole('radiogroup', { name: 'Decision' })).toBeTruthy()
    expect(screen.getByLabelText(/Notify the owner/)).toBeTruthy()
    expect(screen.getByText('One line is enough.')).toBeTruthy()
  })

  it('names a field it does not know', () => {
    renderBlocks([form([{ field: 'colour', name: 'c', label: 'C' } as unknown as Field])])

    expect(screen.getByRole('alert').textContent).toContain('colour')
  })
})

describe('submitting a form', () => {
  it('puts a section action in its heading', () => {
    const { container } = renderBlocks([
      {
        block: 'section',
        title: 'Notes',
        name: 'notes',
        controls: [action({ label: 'Write a note', fields: [BODY] })],
        follows: null,
        blocks: [{ block: 'text', text: 'One note.' }],
      },
    ])

    expect(container.querySelector('.dui-section-head .dui-dialog-trigger')?.textContent).toBe(
      'Write a note',
    )
    expect(screen.getByText('One note.')).toBeTruthy()
  })

  it('returns focus to the button when the person cancels the dialog', () => {
    const showModal = vi.spyOn(HTMLDialogElement.prototype, 'showModal')
    const close = vi.spyOn(HTMLDialogElement.prototype, 'close')
    renderBlocks([action({ label: 'Write a note', fields: [BODY] })])
    const trigger = screen.getByRole('button', { name: 'Write a note' })

    fireEvent.click(trigger)

    expect(showModal).toHaveBeenCalledOnce()
    expect(screen.getByRole('dialog', { name: 'Write a note' })).toBeTruthy()
    expect(document.activeElement).toBe(screen.getByLabelText(/Note/))
    fireEvent.change(screen.getByLabelText('Note'), { target: { value: 'Draft' } })
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(close).toHaveBeenCalledOnce()
    expect(screen.queryByRole('dialog', { name: 'Write a note' })).toBeNull()
    expect(document.activeElement).toBe(trigger)
  })

  it('keeps a padding press inside the collector and closes from the backdrop', () => {
    renderBlocks([action({ label: 'Write a note', fields: [BODY] })])
    fireEvent.click(screen.getByRole('button', { name: 'Write a note' }))
    const dialog = screen.getByRole('dialog', { name: 'Write a note' }) as HTMLDialogElement
    vi.spyOn(dialog, 'getBoundingClientRect').mockReturnValue({
      left: 0,
      top: 0,
      right: 240,
      bottom: 320,
      width: 240,
      height: 320,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    })

    fireEvent.click(dialog, { clientX: 12, clientY: 12 })
    expect(screen.getByRole('dialog', { name: 'Write a note' })).toBeTruthy()

    fireEvent.click(dialog, { clientX: -1, clientY: -1 })
    expect(screen.queryByRole('dialog', { name: 'Write a note' })).toBeNull()
  })

  it('sends the dialog values and closes the dialog after success', async () => {
    renderBlocks([
      action({
        label: 'Write a note',
        arguments: { source: 'dashboard' },
        fields: [BODY],
        refresh: 'none',
      }),
    ])
    fireEvent.click(screen.getByRole('button', { name: 'Write a note' }))
    fireEvent.change(screen.getByLabelText(/Note/), { target: { value: 'Fan noise.' } })

    fireEvent.click(dialogAction('Write a note'))

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', {
      source: 'dashboard',
      body: 'Fan noise.',
    })
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Write a note' })).toBeNull())
  })

  it.each(['Cancel', 'Write a note'])('opens the dialog with an empty field after %s', async (button) => {
    renderBlocks([action({ label: 'Write a note', fields: [BODY], refresh: 'none' })])
    const trigger = screen.getByRole('button', { name: 'Write a note' })
    fireEvent.click(trigger)
    const dialog = within(screen.getByRole('dialog', { name: 'Write a note' }))
    fireEvent.change(dialog.getByLabelText('Note'), { target: { value: 'Draft' } })
    fireEvent.click(dialog.getByRole('button', { name: button }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

    fireEvent.click(trigger)
    expect(screen.getByLabelText('Note')).toHaveProperty('value', '')
  })

  it('keeps action field errors in the dialog', async () => {
    callOperation.mockRejectedValueOnce(
      new ApiError('validation', 422, [{ loc: ['body', 'body'], msg: 'Field required' }]),
    )
    renderBlocks([action({ label: 'Write a note', fields: [BODY], refresh: 'none' })])
    fireEvent.click(screen.getByRole('button', { name: 'Write a note' }))

    fireEvent.click(dialogAction('Write a note'))

    await waitFor(() => expect(screen.getByText('Field required')).toBeTruthy())
    expect(screen.getByRole('dialog', { name: 'Write a note' })).toBeTruthy()
  })

  it('shows success on the page after a retry in the dialog', async () => {
    callOperation.mockRejectedValueOnce(new ApiError('Conflict', 409, 'This note exists.'))
    renderBlocks([action({ fields: [BODY], refresh: 'none' })])
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    fireEvent.click(dialogAction('Save'))

    const dialog = screen.getByRole('dialog', { name: 'Save' })
    expect((await within(dialog).findByRole('alert')).textContent).toBe('This note exists.')
    fireEvent.change(within(dialog).getByLabelText(/Note/), { target: { value: 'New note' } })
    fireEvent.click(dialogAction('Save'))

    const bar = await screen.findByRole('status')
    expect(bar.textContent).toBe('Save done.')
    expect(bar.closest('dialog')).toBeNull()
  })

  it('disables dialog dismissal while the action runs', async () => {
    let release = () => {}
    callOperation.mockReturnValueOnce(
      new Promise((resolve) => {
        release = () => resolve(undefined)
      }),
    )
    renderBlocks([action({ label: 'Write a note', fields: [BODY], refresh: 'none' })])
    fireEvent.click(screen.getByRole('button', { name: 'Write a note' }))

    fireEvent.click(dialogAction('Write a note'))

    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Cancel' }).hasAttribute('disabled')).toBe(true),
    )
    expect(
      screen.getByRole('button', { name: 'Close Write a note' }).hasAttribute('disabled'),
    ).toBe(true)
    release()
    await waitFor(() => expect(callOperation).toHaveBeenCalledTimes(1))
  })

  it('sends the action arguments and all field values when adding a note', async () => {
    renderBlocks([form([BODY, AUTHOR], action({ arguments: { source: 'dashboard' }, refresh: 'none' }))])

    fireEvent.change(screen.getByLabelText(/Note/), { target: { value: 'Fan noise.' } })
    fireEvent.click(screen.getByText('Save'))

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', {
      source: 'dashboard',
      body: 'Fan noise.',
      author: 'Ana',
    })
  })

  it('sends the same fields from an extra form action', async () => {
    renderBlocks([
      form([BODY], action({ refresh: 'none' }), {
        extraActions: [
          action({
            label: 'Clear the gist',
            operation: 'clear_gist',
            arguments: { note_id: 7 },
            refresh: 'none',
          }),
        ],
      }),
    ])

    fireEvent.change(screen.getByLabelText(/Note/), { target: { value: 'Fan noise.' } })
    fireEvent.click(screen.getByRole('button', { name: 'Clear the gist' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes/7/gist', {
      body: 'Fan noise.',
    })
    expect(await screen.findByText('Clear the gist done.')).toBeTruthy()
  })

  it('clears a field error from an extra action when Save then succeeds', async () => {
    callOperation.mockRejectedValueOnce(
      new ApiError('validation', 422, [{ loc: ['body', 'body'], msg: 'Field required' }]),
    )
    renderBlocks([
      form([BODY], action({ refresh: 'none' }), {
        extraActions: [
          action({
            label: 'Clear the gist',
            operation: 'clear_gist',
            arguments: { note_id: 7 },
            refresh: 'none',
          }),
        ],
      }),
    ])

    fireEvent.click(screen.getByRole('button', { name: 'Clear the gist' }))
    await waitFor(() => expect(screen.getByText('Field required')).toBeTruthy())

    fireEvent.change(screen.getByLabelText(/Note/), { target: { value: 'Fan noise.' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(screen.queryByText('Field required')).toBeNull())
    expect(screen.getByText('Save done.')).toBeTruthy()
  })

  it('does not send a second form action while the first is pending', async () => {
    let release = () => {}
    callOperation.mockReturnValueOnce(
      new Promise((resolve) => {
        release = () => resolve(undefined)
      }),
    )
    renderBlocks([
      form([BODY], action({ refresh: 'none' }), {
        extraActions: [action({ label: 'Clear the gist', operation: 'clear_gist', refresh: 'none' })],
      }),
    ])

    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Clear the gist' }).hasAttribute('disabled')).toBe(
        true,
      ),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Clear the gist' }))
    release()
    await waitFor(() => expect(callOperation).toHaveBeenCalledTimes(1))
  })

  it('sends a live form when a text field blurs, with no Save button', async () => {
    renderBlocks([
      form([BODY], action({ refresh: 'none' }), { submit: 'change', layout: 'prose' }),
    ])

    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
    fireEvent.change(screen.getByLabelText(/Note/), { target: { value: 'Fan noise.' } })
    fireEvent.blur(screen.getByLabelText(/Note/))

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', {
      body: 'Fan noise.',
    })
  })

  it('sends a value that the person goes back to from a live form, and no other field', async () => {
    const editNote = action({ operation: 'edit_note', arguments: { row_id: '7' }, refresh: 'none' })
    renderBlocks([form([BODY, AUTHOR], editNote, { submit: 'change' })])
    const author = screen.getByLabelText('Author')
    for (const name of ['Sam', 'Ana']) {
      fireEvent.change(author, { target: { value: name } })
      await act(async () => { fireEvent.blur(author) })
    }

    const path = '/api/apps/field_notes/actions/records/note/7/edit'
    expect(callOperation.mock.calls).toEqual([['PATCH', path, { author: 'Sam' }], ['PATCH', path, { author: 'Ana' }]])
  })

  it('shows no bar after a live form succeeds', async () => {
    callOperation.mockResolvedValueOnce({ message: 'Draft saved.' })
    renderBlocks([form([BODY], action({ refresh: 'none' }), { submit: 'change' })])
    const note = screen.getByLabelText(/Note/)
    fireEvent.change(note, { target: { value: 'Draft' } })
    await act(async () => { fireEvent.blur(note) })

    expect(callOperation).toHaveBeenCalledOnce()
    expect(screen.queryByRole('status')).toBeNull()
  })

  it('shows a live form refusal above the page title', async () => {
    callOperation.mockRejectedValueOnce(new ApiError('Conflict', 409, 'This note is locked.'))
    readPage.mockResolvedValue({
      ...notePage([]),
      blocks: [form([BODY], action(), { submit: 'change' })],
    })
    renderPage()
    const note = await screen.findByLabelText(/Note/)
    fireEvent.change(note, { target: { value: 'Draft' } })
    fireEvent.blur(note)

    const bar = await screen.findByRole('alert')
    expect(bar.textContent).toBe('This note is locked.')
    const title = screen.getByRole('heading', { level: 1 })
    expect(bar.compareDocumentPosition(title) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('draws the title of a prose form as a text area that holds one line', async () => {
    renderBlocks([
      form([BODY], action({ refresh: 'none' }), { submit: 'change', layout: 'prose' }),
    ])
    const title = screen.getByLabelText(/Note/)

    expect(title.tagName).toBe('TEXTAREA')
    fireEvent.change(title, { target: { value: 'Fan\nnoise.' } })
    fireEvent.blur(title)

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', {
      body: 'Fan noise.',
    })
  })

  it('sends a prose form on Enter in its title, and adds no line', async () => {
    renderBlocks([form([BODY], action({ refresh: 'none' }), { layout: 'prose' })])
    const title = screen.getByLabelText(/Note/)

    fireEvent.change(title, { target: { value: 'Fan noise.' } })
    const added = fireEvent.keyDown(title, { key: 'Enter' })

    expect(added).toBe(false)
    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', {
      body: 'Fan noise.',
    })
  })

  it('does not send a live form that nobody changed', () => {
    renderBlocks([
      form([BODY], action({ refresh: 'none' }), { submit: 'change', layout: 'prose' }),
    ])

    fireEvent.blur(screen.getByLabelText(/Note/))
    expect(callOperation).not.toHaveBeenCalled()
  })

  it('sends an edit back to the value the page started with', async () => {
    renderBlocks([
      form([BODY], action({ refresh: 'none' }), { submit: 'change', layout: 'prose' }),
    ])
    const note = screen.getByLabelText(/Note/)

    fireEvent.change(note, { target: { value: 'Fan noise.' } })
    fireEvent.blur(note)
    await waitFor(() => expect(callOperation).toHaveBeenCalledTimes(1))
    await act(() => new Promise((settle) => setTimeout(settle, 0)))
    fireEvent.change(note, { target: { value: '' } })
    fireEvent.blur(note)

    await waitFor(() => expect(callOperation).toHaveBeenCalledTimes(2))
    expect(callOperation).toHaveBeenLastCalledWith('POST', '/api/apps/field_notes/notes', { body: '' })
  })

  it('sends a live select as soon as it changes', async () => {
    renderBlocks([
      form(
        [
          {
            field: 'select',
            name: 'severity',
            label: 'Severity',
            options: [
              { value: 'low', label: 'Low' },
              { value: 'high', label: 'High' },
            ],
            value: 'low',
            helpText: '',
            isRequired: false,
          },
        ],
        action({ refresh: 'none' }),
        { submit: 'change', layout: 'row' },
      ),
    ])

    fireEvent.change(screen.getByLabelText(/Severity/), { target: { value: 'high' } })

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', {
      severity: 'high',
    })
  })

  it('nests grouped select options in optgroups', () => {
    renderBlocks([
      form(
        [
          {
            field: 'select',
            name: 'repo_id',
            label: 'Repo',
            options: [
              { value: '12', label: 'acme/app', group: 'Acme' },
              { value: '13', label: 'acme/docs', group: 'Acme' },
              { value: '14', label: 'beta/api', group: 'Beta' },
            ],
            value: '',
            helpText: '',
            isRequired: true,
          },
        ],
        action({ refresh: 'none' }),
      ),
    ])

    const acme = screen.getByRole('group', { name: 'Acme' })
    expect(acme.querySelector('[value="12"]')?.textContent).toBe('acme/app')
    expect(acme.querySelector('[value="13"]')?.textContent).toBe('acme/docs')
    expect(screen.getByRole('group', { name: 'Beta' }).querySelector('[value="14"]')?.textContent).toBe(
      'beta/api',
    )
  })

  it('submits a required select’s first option when the page left the value empty', async () => {
    renderBlocks([
      form(
        [
          {
            field: 'select',
            name: 'repo_id',
            label: 'Repo',
            options: [
              { value: '12', label: 'chaosk/boxes-n-such', group: 'BOX' },
              { value: '13', label: 'acme/app', group: 'Acme' },
            ],
            value: '',
            helpText: '',
            isRequired: true,
          },
        ],
        action({ refresh: 'none' }),
      ),
    ])

    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', {
      repo_id: '12',
    })
  })

  it('narrows a searchable multi-select in place and sends a hidden choice too', async () => {
    renderBlocks([form([{ ...REPOS, value: ['beta/docs'] }], action({ refresh: 'none' }))])

    fireEvent.change(screen.getByLabelText('Search Repositories'), { target: { value: 'WEB' } })
    const shown = within(screen.getByRole('group', { name: 'Repositories' }))
    expect(shown.getAllByRole('checkbox').map((box) => (box as HTMLInputElement).value)).toEqual([
      'acme/web',
    ])
    fireEvent.click(shown.getByLabelText('acme/web'))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', {
      repos: ['acme/web', 'beta/docs'],
    })
  })

  it('says no match only once a search hides every option', () => {
    renderBlocks([form([{ ...REPOS, options: [] }])])

    expect(screen.queryByText('No match.')).toBeNull()
    fireEvent.change(screen.getByLabelText('Search Repositories'), { target: { value: 'zzz' } })
    expect(screen.getByText('No match.')).toBeTruthy()
  })

  it('clears a multi-select search when its dialog is canceled', () => {
    renderBlocks([action({ label: 'Choose', fields: [REPOS] })])

    fireEvent.click(screen.getByRole('button', { name: 'Choose' }))
    fireEvent.change(screen.getByLabelText('Search Repositories'), { target: { value: 'web' } })
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    fireEvent.click(screen.getByRole('button', { name: 'Choose' }))

    expect((screen.getByLabelText('Search Repositories') as HTMLInputElement).value).toBe('')
    const shown = within(screen.getByRole('group', { name: 'Repositories' }))
    expect(shown.getAllByRole('checkbox')).toHaveLength(3)
  })

  it('renders a markdown text area as formatted text and submits markdown source', async () => {
    renderBlocks([
      form(
        [
          {
            field: 'text_area',
            name: 'body',
            label: 'Description',
            value: '**bold gist**',
            placeholder: '',
            helpText: '',
            isRequired: false,
            rows: 8,
            isMarkdown: true,
          },
        ],
        action({ refresh: 'none' }),
      ),
    ])

    const box = await screen.findByRole('textbox', { name: 'Description' })
    expect(box.getAttribute('contenteditable')).toBe('true')
    expect(screen.queryByRole('tab', { name: 'Preview' })).toBeNull()
    await waitFor(() => expect(screen.getByText('bold gist').tagName).toBe('STRONG'))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    const body = (callOperation.mock.calls[0]?.[2] as { body: string }).body
    expect(body.trim()).toBe('**bold gist**')
  })

  it('shows a time in the zone of the person and sends a typed time in UTC', async () => {
    renderBlocks([
      form(
        [
          {
            field: 'date_time',
            name: 'due',
            label: 'Due',
            value: '2026-12-07T09:30:00Z',
            helpText: '',
            isRequired: false,
          },
        ],
        action({ refresh: 'none' }),
      ),
    ])

    const input = screen.getByLabelText<HTMLInputElement>('Due')
    expect(input.value).toBe('2026-12-07T04:30')
    // New York moves to summer time at 2:00 that night, between the first guess and the time.
    fireEvent.change(input, { target: { value: '2026-03-08T05:00' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation.mock.calls[0]?.[2]).toEqual({ due: '2026-03-08T09:00:00.000Z' })
  })

  it('sends a list text area as its lines, trimmed, with no blank line', async () => {
    renderBlocks([
      form(
        [
          {
            field: 'text_area',
            name: 'tags',
            label: 'Tags',
            value: 'fast',
            placeholder: '',
            helpText: '',
            isRequired: false,
            rows: 4,
            isList: true,
          },
        ],
        action({ refresh: 'none' }),
      ),
    ])

    const box = screen.getByLabelText<HTMLTextAreaElement>('Tags')
    expect(box.value).toBe('fast')
    fireEvent.change(box, { target: { value: ' fast \n\n small \n' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation.mock.calls[0]?.[2]).toEqual({ tags: ['fast', 'small'] })
  })

  const CRATES: Field = {
    field: 'rows',
    name: 'crates',
    label: 'Crates',
    helpText: '',
    isRequired: false,
    value: [{ size: 2, note: null }],
    maxRows: 2,
    isMany: true,
    fields: [
      { field: 'number', name: 'size', label: 'Size', helpText: '', isRequired: true, value: null, minimum: null, maximum: null, step: null },
      { field: 'text', name: 'note', label: 'Note', helpText: '', isRequired: false, value: '', placeholder: '' },
    ],
  }

  it('sends the rows of a rows field as a list of objects, an empty cell as null', async () => {
    renderBlocks([form([CRATES], action({ refresh: 'none' }))])

    expect(screen.getByLabelText<HTMLInputElement>('Size, row 1').value).toBe('2')
    fireEvent.click(screen.getByRole('button', { name: 'Add row' }))
    expect(screen.queryByRole('button', { name: 'Add row' })).toBeNull()
    fireEvent.change(screen.getByLabelText('Size, row 2'), { target: { value: '5' } })
    fireEvent.change(screen.getByLabelText('Note, row 2'), { target: { value: 'top' } })
    fireEvent.change(screen.getByLabelText('Note, row 2'), { target: { value: '' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation.mock.calls[0]?.[2]).toEqual({
      crates: [{ size: 2, note: null }, { size: 5, note: null }],
    })
  })

  it('removes a row of a rows field', async () => {
    renderBlocks([form([CRATES], action({ refresh: 'none' }))])

    fireEvent.click(screen.getByRole('button', { name: 'Remove row 1' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation.mock.calls[0]?.[2]).toEqual({ crates: [] })
  })

  it('sends the one row of a rows field that is not many as an object, and none as null', async () => {
    const brief: Field = { ...CRATES, name: 'brief', label: 'Brief', value: [], maxRows: null, isMany: false }
    renderBlocks([form([brief], action({ refresh: 'none' }))])

    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(callOperation).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByRole('button', { name: 'Add row' }))
    expect(screen.queryByRole('button', { name: 'Add row' })).toBeNull()
    fireEvent.change(screen.getByLabelText('Size, row 1'), { target: { value: '3' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalledTimes(2))
    expect(callOperation.mock.calls.map((call) => call[2])).toEqual([
      { brief: null },
      { brief: { size: 3, note: null } },
    ])
  })

  it('shows an error in a row under its rows field, with the row and the label of the column', async () => {
    callOperation.mockRejectedValueOnce(
      new ApiError('validation', 422, [
        { loc: ['body', 'crates', 0, 'size', 'int'], msg: 'Input should be a valid integer' },
      ]),
    )
    const { container } = renderBlocks([form([CRATES], action({ refresh: 'none' }))])

    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(await within(container.querySelector('form')!).findByRole('alert')).toHaveProperty(
      'textContent',
      'Row 1, Size: Input should be a valid integer',
    )
  })

  it('shows an error in the one row of a rows field that is not many with the label of the column', async () => {
    callOperation.mockRejectedValueOnce(
      new ApiError('validation', 422, [{ loc: ['body', 'brief', 'size'], msg: 'Field required' }]),
    )
    const brief: Field = { ...CRATES, name: 'brief', label: 'Brief', value: [], maxRows: null, isMany: false }
    const { container } = renderBlocks([form([brief], action({ refresh: 'none' }))])

    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(await within(container.querySelector('form')!).findByRole('alert')).toHaveProperty(
      'textContent',
      'Size: Field required',
    )
  })

  it('fills the path from the payload and sends what is left as the body', async () => {
    renderBlocks([
      form(
        [BODY],
        action({ operation: 'clear_gist', arguments: { note_id: 7 }, refresh: 'none' }),
      ),
    ])

    fireEvent.click(screen.getByText('Save'))

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes/7/gist', {
      body: '',
    })
  })

  it('shows a pending state and refuses a second press', async () => {
    let release = () => {}
    callOperation.mockReturnValueOnce(
      new Promise((resolve) => {
        release = () => resolve(undefined)
      }),
    )
    renderBlocks([form([BODY], action({ refresh: 'none' }))])

    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Save' }).getAttribute('aria-busy')).toBe('true'),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(callOperation).toHaveBeenCalledTimes(1)
    release()
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Save' }).getAttribute('aria-busy')).toBe('false'),
    )
  })

  it('names refused manifest fields and explains their limits without the server names', async () => {
    callOperation.mockRejectedValueOnce(new ApiError('validation', 422, [
      { loc: ['body', 'body'], type: 'string_too_long', ctx: { max_length: 40 } },
      { loc: ['body', 'deal_value'], type: 'greater_than_equal' },
    ]))
    renderBlocks([form([BODY, {
      ...BODY, name: 'deal_value', label: 'Value', field: 'number', minimum: 0, maximum: 100, step: null, value: 3,
    }], action({ refresh: 'none' }))], undefined, true)
    fireEvent.click(screen.getByText('Save'))
    expect(await screen.findByText('2 fields need a change: Note and Value')).toBeTruthy()
    expect(screen.getByText('Use 40 characters or fewer.')).toBeTruthy()
    expect(screen.getByText('Give a number from 0 to 100.')).toBeTruthy()
  })

  it('puts a server validation error on the field it belongs to', async () => {
    callOperation.mockRejectedValueOnce(
      new ApiError('validation', 422, [{ loc: ['body', 'body'], msg: 'Field required' }]),
    )
    renderBlocks([form([BODY], action({ refresh: 'none' }))])

    fireEvent.click(screen.getByText('Save'))

    await waitFor(() => expect(screen.getByText('Field required')).toBeTruthy())
    expect(screen.getByText('Save')).toBeTruthy()
  })

  it('shows the correction above the title and keeps the edit', async () => {
    callOperation.mockRejectedValueOnce(
      new ApiError('validation', 422, [{ loc: ['body', 'body'], msg: 'Use a shorter note.' }]),
    )
    readPage.mockResolvedValue(notePage([BODY]))
    renderPage()
    const note = await screen.findByLabelText(/Note/)
    fireEvent.change(note, { target: { value: 'A long note' } })
    fireEvent.click(screen.getByText('Save'))

    const reason = await screen.findByText('Correct the field that is marked.')
    const bar = reason.closest('[role="alert"]')!
    const title = screen.getByRole('heading', { level: 1 })
    expect(bar.compareDocumentPosition(title) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(note.getAttribute('aria-describedby')?.split(' ')).toContain(screen.getByText('Use a shorter note.').id)
    expect(note).toHaveProperty('value', 'A long note')
  })

  it('shows only the reasons with no field in the bar', async () => {
    callOperation.mockRejectedValueOnce(new ApiError('validation', 422, [
      { loc: ['body', 'body'], msg: 'Use a shorter note.' },
      { loc: ['body', 'list'], msg: 'The list is full' },
      { loc: ['body', 'source'], msg: 'Field required' },
    ]))
    readPage.mockResolvedValue(notePage([BODY]))
    renderPage()
    fireEvent.click(await screen.findByText('Save'))
    const reason = await screen.findByText('list: The list is full; source: Field required')
    expect(reason.closest('[role="alert"]')).toBeTruthy()
    expect(reason.closest('form')).toBeNull()
    expect(screen.getByText('Use a shorter note.')).toBeTruthy()
  })

  it('shows a failure the operator can read when it belongs to no field', async () => {
    callOperation.mockRejectedValueOnce(new ApiError('the note service is down', 503, 'down'))
    renderBlocks([form([BODY], action({ refresh: 'none' }))])

    fireEvent.click(screen.getByText('Save'))

    expect(await screen.findByText('down')).toBeTruthy()
  })

  it('keeps the row on the page when an action fails', async () => {
    callOperation.mockRejectedValueOnce(new ApiError('Conflict', 409, 'This note exists.'))
    readPage.mockResolvedValue({
      ...notePage([]),
      controls: [action()],
      blocks: [{ block: 'text', text: 'First note' }],
    })
    renderPage()
    await screen.findByText('First note')
    fireEvent.click(screen.getByText('Save'))

    expect((await screen.findByRole('alert')).textContent).toBe('This note exists.')
    expect(screen.getByText('First note')).toBeTruthy()
    expect(readPage).toHaveBeenCalledTimes(1)
  })

  it('leaves the typed value in place when the submit fails', async () => {
    callOperation.mockRejectedValueOnce(new ApiError('the note service is down', 503, 'down'))
    renderBlocks([form([BODY], action({ refresh: 'none' }))])
    fireEvent.change(screen.getByLabelText(/Note/), { target: { value: 'fix me and retry' } })

    fireEvent.click(screen.getByText('Save'))

    expect(await screen.findByText('down')).toBeTruthy()
    expect((screen.getByLabelText(/Note/) as HTMLInputElement).value).toBe('fix me and retry')
  })
})

describe('what an action does next', () => {
  it('runs an action without fields when the operator presses it', async () => {
    renderBlocks([action({ label: 'Refresh', refresh: 'none' })])

    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalledTimes(1))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('refreshes the open page after an action and reads another filter only once on return', async () => {
    const page = { ...notePage([BODY]), filters: [{ ...BODY, name: 'author', label: 'Author' }] }
    readPage
      .mockResolvedValueOnce({ ...page, title: 'All notes' })
      .mockResolvedValueOnce({ ...page, title: 'Notes by Ana' })
      .mockResolvedValueOnce({ ...page, title: 'One more by Ana' })
      .mockResolvedValue({ ...page, title: 'All notes updated' })
    const { memory } = renderPage()
    fireEvent.change(await screen.findByLabelText('Author'), { target: { value: 'Ana' } })
    await screen.findByText('Notes by Ana')
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await screen.findByText('One more by Ana')

    act(() => memory.navigate('/field_notes/notes/new'))
    expect(screen.getByText('All notes')).toBeTruthy()
    await screen.findByText('All notes updated')
    expect(readPage).toHaveBeenCalledTimes(4)
  })

  it('shows what the refreshed declaration carries after a successful submit', async () => {
    readPage
      .mockResolvedValueOnce(notePage([{ ...BODY, value: 'first draft' }]))
      .mockResolvedValue(notePage([{ ...BODY, value: 'server truth' }]))
    renderPage()

    await waitFor(() =>
      expect((screen.getByLabelText(/Note/) as HTMLInputElement).value).toBe('first draft'),
    )
    fireEvent.change(screen.getByLabelText(/Note/), { target: { value: 'operator typed' } })
    fireEvent.click(screen.getByText('Save'))

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    await waitFor(() =>
      expect((screen.getByLabelText(/Note/) as HTMLInputElement).value).toBe('server truth'),
    )
  })

  it('navigates to the link it carries without refreshing the source page', async () => {
    const { location, queryClient } = renderBlocks([
      form(
        [BODY],
        action({
          refresh: 'page',
          link: { block: 'link', label: 'Notes', page: 'notes', arguments: {}, url: '', subject: null },
        }),
      ),
    ])
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')

    fireEvent.click(screen.getByText('Save'))

    await waitFor(() => expect(location.history.at(-1)).toBe('/field_notes'))
    expect(invalidate).not.toHaveBeenCalled()
  })

  it('opens no link when the person left the page before the reply', async () => {
    let finishSave!: () => void
    callOperation.mockReturnValueOnce(new Promise((resolve) => {
      finishSave = () => resolve(undefined)
    }))
    const { location } = renderBlocks([
      form(
        [BODY],
        action({ link: { block: 'link', label: 'Notes', page: 'notes', arguments: {}, url: '', subject: null } }),
      ),
    ])
    fireEvent.click(screen.getByText('Save'))
    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    // The person opens Chat while Druks saves.
    window.history.pushState(null, '', '/chat')
    await act(async () => finishSave())
    await waitFor(() => expect((screen.getByText('Save') as HTMLButtonElement).disabled).toBe(false))
    window.history.replaceState(null, '', '/')

    expect(location.history.at(-1)).toBe('/field_notes/notes/new')
  })

  it('keeps the saved row in bold above the page without a timeout', async () => {
    callOperation.mockResolvedValueOnce({ id: 7, message: '**First note** saved.' })
    readPage.mockResolvedValue({ ...notePage([]), blocks: [action({ refresh: 'none' })] })
    renderPage()
    const save = await screen.findByText('Save')
    vi.useFakeTimers()
    try {
      await act(async () => { fireEvent.click(save) })
      act(() => { vi.advanceTimersByTime(4000) })
    } finally {
      vi.useRealTimers()
    }
    const bar = screen.getByRole('status')
    expect(bar.textContent).toBe('First note saved.')
    expect(bar.querySelector('strong')?.textContent).toBe('First note')
    expect(bar.parentElement?.firstElementChild).toBe(bar)
  })

  it('keeps a closed message off the page after a reload', async () => {
    readPage.mockResolvedValue(notePage([BODY]))
    const { unmount, memory } = renderPage()
    fireEvent.click(await screen.findByText('Save'))
    fireEvent.click(await screen.findByRole('button', { name: 'Close the message' }))
    expect(screen.queryByRole('status')).toBeNull()
    unmount()
    renderPage(memory.history.at(-1))
    await screen.findByText('Save')
    expect(screen.queryByRole('status')).toBeNull()
  })

  it('opens the run from the message after a start with no form', async () => {
    callOperation.mockResolvedValueOnce({ id: 'new/run', message: '“Build a digest” started.' })
    readPage.mockResolvedValue({
      ...notePage([]), overview: true, blocks: [],
      controls: [action({ label: 'Build a digest', operation: 'start_digest' })],
    })
    renderPage('/field_notes')
    fireEvent.click(await screen.findByText('Build a digest'))
    const bar = await screen.findByRole('status')
    expect(bar.textContent).toContain('“Build a digest” started.')
    expect(within(bar).getByRole('link', { name: 'Open' }).getAttribute('href')).toBe('/runs/new%2Frun')
  })

  it('replaces the message when a different control succeeds', async () => {
    callOperation.mockResolvedValueOnce({ message: 'A copy is ready.' })
    readPage.mockResolvedValue({
      ...notePage([BODY]),
      controls: [action({ label: 'Copy', refresh: 'none' })],
    })
    renderPage()
    fireEvent.click(await screen.findByText('Copy'))
    expect((await screen.findByRole('status')).textContent).toBe('A copy is ready.')
    fireEvent.click(screen.getByText('Save'))
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe('Save done.'))
  })

  it('clears the message when the person leaves the page', async () => {
    const { location } = renderBlocks([action({ refresh: 'none' })])
    fireEvent.click(screen.getByText('Save'))
    expect((await screen.findByRole('status')).textContent).toBe('Save done.')

    act(() => location.navigate('/field_notes'))
    act(() => location.navigate('/field_notes/notes/new'))
    expect(screen.queryByRole('status')).toBeNull()
  })

  it('opens the cached list with the new row and its message', async () => {
    const list: PageSnapshot = {
      title: 'Notes', description: '', follows: null, blocks: [],
      controls: [{ block: 'link', label: 'Add note', page: 'new_note', arguments: {}, url: '', subject: null }],
    }
    const link = { block: 'link', label: 'Notes', page: 'notes', arguments: {}, url: '', subject: null } as const
    const add = { ...notePage([]), blocks: [form([BODY, AUTHOR], action({ link }), { layout: 'inplace' })] }
    readPage
      .mockResolvedValueOnce(list)
      .mockResolvedValueOnce(add)
      .mockResolvedValue({ ...list, blocks: [{ block: 'text', text: 'New entry' }] })
    callOperation.mockResolvedValueOnce({ message: '**New entry** added.' })
    const { memory } = renderPage('/field_notes')
    fireEvent.click(await screen.findByText('Add note'))
    fireEvent.change(await screen.findByLabelText(/Note/), { target: { value: 'New entry' } })
    fireEvent.click(screen.getByText('Save'))

    await screen.findByRole('heading', { name: 'Notes' })
    expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', {
      body: 'New entry',
      author: 'Ana',
    })
    expect((await screen.findByRole('status')).textContent).toBe('New entry added.')
    expect(screen.getAllByText('New entry')).toHaveLength(2)
    expect(memory.history.at(-1)).toBe('/field_notes')
  })

  it('keeps the remove message when the link gives the app address', async () => {
    const remove = action({
      label: 'Remove',
      link: { block: 'link', label: '', page: '', arguments: {}, url: '/field_notes', subject: null },
    })
    readPage
      .mockResolvedValueOnce({ ...notePage([]), controls: [remove] })
      .mockResolvedValue({ title: 'Notes', description: '', controls: [], blocks: [], follows: null })
    callOperation.mockResolvedValueOnce({ message: '**First note** removed.' })
    const { memory } = renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Remove' }))

    await screen.findByRole('heading', { name: 'Notes' })
    expect(memory.history.at(-1)).toBe('/field_notes')
    expect(screen.getByRole('status').textContent).toBe('First note removed.')
  })

  it('reads the page and swaps only the region it sits in', async () => {
    const region: Block = {
      block: 'section',
      title: 'Decision',
      name: 'decision',
      controls: [],
      follows: null,
      blocks: [
        {
          block: 'card',
          title: '',
          description: '',
          blocks: [],
          controls: [action({ label: 'Clear', refresh: 'region' })],
        },
      ],
    }
    const readPage = vi.mocked(api.readPage)
    const refreshedRegion: Block = { ...region, blocks: [{ block: 'text', text: 'Cleared' }] }
    readPage.mockResolvedValue({
      title: 'x',
      description: '',
      controls: [],
      blocks: [{ block: 'text', text: 'Fresh outside text' }, refreshedRegion],
      follows: null,
    })
    const outside: Block = { block: 'text', text: 'Original outside text' }
    const { queryClient } = renderBlocks([outside, region])
    const key = ['page', 'field_notes', '/notes/new', '']
    const previous: PageSnapshot = {
      title: 'Original page', description: '', controls: [], blocks: [outside, region], follows: null,
    }
    queryClient.setQueryData(key, previous)

    fireEvent.click(screen.getByText('Clear'))

    await waitFor(() => expect(queryClient.getQueryData(key)).toEqual({
      ...previous, blocks: [outside, refreshedRegion],
    }))
    expect(readPage).toHaveBeenCalledWith('field_notes', '/notes/new')
  })

  it('stays put when it says to', async () => {
    const { queryClient } = renderBlocks([form([BODY], action({ refresh: 'none' }))])
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')

    fireEvent.click(screen.getByText('Save'))

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(invalidate).not.toHaveBeenCalled()
  })

  it('asks first when the action says to, and sends nothing on a refusal', async () => {
    renderBlocks([
      {
        block: 'card',
        title: '',
        description: '',
        blocks: [],
        controls: [action({ label: 'Clear the gist', confirm: 'Clear it?', tone: 'danger' })],
      },
    ])

    fireEvent.click(screen.getByRole('button', { name: 'Clear the gist' }))

    expect(screen.getByText('Clear it?')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    expect(callOperation).not.toHaveBeenCalled()
    expect(screen.queryByText('Clear it?')).toBeNull()
  })

  it('sends once the operator answers the question in the page', async () => {
    renderBlocks([
      {
        block: 'card',
        title: '',
        description: '',
        blocks: [],
        controls: [action({ label: 'Clear the gist', confirm: 'Clear it?', tone: 'danger' })],
      },
    ])

    fireEvent.click(screen.getByRole('button', { name: 'Clear the gist' }))
    fireEvent.click(screen.getByRole('button', { name: 'Clear the gist' }))

    await waitFor(() => expect(callOperation).toHaveBeenCalledTimes(1))
  })

  it('leaves the browser to navigate somewhere outside the app', async () => {
    const assign = vi.fn()
    vi.stubGlobal('location', { ...window.location, assign })
    renderBlocks([
      form(
        [BODY],
        action({
          link: {
            block: 'link',
            label: 'Status',
            page: '',
            arguments: {},
            url: 'https://example.com',
            subject: null,
          },
        }),
      ),
    ])

    fireEvent.click(screen.getByText('Save'))

    await waitFor(() => expect(assign).toHaveBeenCalledWith('https://example.com'))
  })

  it('leaves the browser to navigate to a url the operation answers with', async () => {
    const assign = vi.fn()
    vi.stubGlobal('location', { ...window.location, assign })
    callOperation.mockResolvedValueOnce({ url: 'https://example.com/compose' })
    renderBlocks([form([BODY], action({ refresh: 'none' }))])

    fireEvent.click(screen.getByText('Save'))

    await waitFor(() => expect(assign).toHaveBeenCalledWith('https://example.com/compose'))
  })

  it('stays when the operation answers with a row that has a url', async () => {
    const assign = vi.fn()
    vi.stubGlobal('location', { ...window.location, assign })
    callOperation.mockResolvedValueOnce({ id: 7, url: 'https://example.com/notes/7' })
    renderBlocks([form([BODY], action({ refresh: 'none' }))])

    fireEvent.click(screen.getByText('Save'))

    expect(await screen.findByText('Save done.')).toBeTruthy()
    expect(assign).not.toHaveBeenCalled()
  })

  it('says so rather than calling a path it cannot fill', async () => {
    renderBlocks([form([BODY], action({ operation: 'clear_gist', refresh: 'none' }))])

    fireEvent.click(screen.getByText('Save'))

    await waitFor(() =>
      expect(screen.getByText('this action carries no value for note_id')).toBeTruthy(),
    )
    expect(callOperation).not.toHaveBeenCalled()
  })

  it('starts a refreshed form over when its fields change', () => {
    const { rerender } = renderBlocks([form([BODY], action({ refresh: 'none' }))])
    fireEvent.change(screen.getByLabelText(/Note/), { target: { value: 'typed' } })
    expect((screen.getByLabelText(/Note/) as HTMLInputElement).value).toBe('typed')

    rerender(<Blocks blocks={[form([{ ...BODY, name: 'summary', label: 'Summary' }], action())]} />)

    expect((screen.getByLabelText(/Summary/) as HTMLInputElement).value).toBe('')
  })

  it('keeps a half-filled value across an unsolicited same-shape refresh', () => {
    const { rerender } = renderBlocks([form([BODY], action({ refresh: 'none' }))])
    fireEvent.change(screen.getByLabelText(/Note/), { target: { value: 'half typed' } })

    rerender(<Blocks blocks={[form([{ ...BODY, value: 'a background value' }], action())]} />)

    expect((screen.getByLabelText(/Note/) as HTMLInputElement).value).toBe('half typed')
  })

  it('shows and sends the new values of the fields that the person did not change', async () => {
    const tags = { ...BODY, field: 'text_area', name: 'tags', label: 'Tags', value: 'fast', rows: 4, isList: true } satisfies Field
    const save = action({ refresh: 'none' })
    const { rerender } = renderBlocks([form([BODY, AUTHOR, tags], save)])
    fireEvent.change(screen.getByLabelText(/Note/), { target: { value: 'half typed' } })

    rerender(<Blocks blocks={[form([BODY, { ...AUTHOR, value: 'Sam' }, { ...tags, value: 'fast\nsmall' }], save)]} />)

    expect((screen.getByLabelText(/Tags/) as HTMLTextAreaElement).value).toBe('fast\nsmall')
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation.mock.calls[0]?.[2]).toEqual({
      body: 'half typed', author: 'Sam', tags: ['fast', 'small'],
    })
  })

  it('shows the new declared value when a same-shape refresh arrives after a successful submit with no own refresh', async () => {
    const { rerender } = renderBlocks([form([BODY], action({ refresh: 'none' }))])
    fireEvent.change(screen.getByLabelText(/Note/), { target: { value: 'operator typed' } })
    fireEvent.click(screen.getByText('Save'))
    await waitFor(() => expect(callOperation).toHaveBeenCalled())

    rerender(
      <Blocks blocks={[form([{ ...BODY, value: 'background declared' }], action({ refresh: 'none' }))]} />,
    )

    expect((screen.getByLabelText(/Note/) as HTMLInputElement).value).toBe('background declared')
  })

  it('keeps the control down when the write landed but the refresh did not', async () => {
    vi.mocked(api.readPage).mockRejectedValue(new Error('page function raised'))
    const region: Block = {
      block: 'section',
      title: '',
      name: 'decision',
      controls: [],
      follows: null,
      blocks: [
        {
          block: 'card',
          title: '',
          description: '',
          blocks: [],
          controls: [action({ label: 'Clear', refresh: 'region' })],
        },
      ],
    }
    renderBlocks([region])

    fireEvent.click(screen.getByText('Clear'))

    await waitFor(() => expect(screen.getByText(/saved, but the page did not refresh/)).toBeTruthy())
    expect(callOperation).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('button', { name: 'Clear' }).hasAttribute('disabled')).toBe(true)
    expect(screen.getByRole('button', { name: 'Clear' }).getAttribute('aria-busy')).toBe('false')
  })

  it('lets the operator close after the write landed and the refresh failed', async () => {
    vi.mocked(api.readPage).mockRejectedValue(new Error('page function raised'))
    renderBlocks([
      {
        block: 'section',
        title: 'Notes',
        name: 'notes',
        controls: [
          action({
            label: 'Write a note',
            fields: [BODY],
            refresh: 'region',
          }),
        ],
        follows: null,
        blocks: [],
      },
    ])
    fireEvent.click(screen.getByRole('button', { name: 'Write a note' }))
    fireEvent.click(dialogAction('Write a note'))

    await waitFor(() => expect(screen.getByText(/saved, but the page did not refresh/)).toBeTruthy())
    expect(dialogAction('Write a note').hasAttribute('disabled')).toBe(true)
    const close = screen.getByRole('button', { name: 'Close Write a note' })
    expect(close.hasAttribute('disabled')).toBe(false)

    fireEvent.click(close)
    expect(screen.queryByRole('dialog', { name: 'Write a note' })).toBeNull()
    expect(callOperation).toHaveBeenCalledTimes(1)
  })

  it('shows a danger action as one', () => {
    const { container } = renderBlocks([
      {
        block: 'card',
        title: '',
        description: '',
        blocks: [],
        controls: [action({ label: 'Clear the gist', tone: 'danger' })],
      },
    ])

    expect(container.querySelector('.druks-button--danger')).toBeTruthy()
  })

  it('shows an action naming no known operation as broken', () => {
    const { container } = renderBlocks([
      {
        block: 'card',
        title: '',
        description: '',
        blocks: [],
        controls: [action({ label: 'Ghost', operation: 'nowhere' })],
      },
    ])

    expect(container.querySelector('.dui-action-broken')).toBeTruthy()
    expect(screen.getByText('Ghost').tagName).toBe('SPAN')
  })
})

describe('a secret field', () => {
  it('renders a masked input kept from the password manager, with its metadata', () => {
    renderBlocks([form([{ ...SECRET, isRequired: true }])])

    const input = screen.getByLabelText(/Access token/) as HTMLInputElement
    expect(input.type).toBe('password')
    expect(input.getAttribute('autocomplete')).toBe('new-password')
    expect(input.getAttribute('data-1p-ignore')).toBe('')
    expect(input.getAttribute('data-lpignore')).toBe('true')
    expect(input.required).toBe(true)
    expect(screen.getByText('From your account settings.')).toBeTruthy()
  })

  it('submits the secret under its name and is empty after a successful submit', async () => {
    renderBlocks([form([SECRET], action({ refresh: 'none' }))])
    fireEvent.change(screen.getByLabelText(/Access token/), { target: { value: 'sk-live-abc123' } })

    fireEvent.click(screen.getByText('Save'))

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', {
      token: 'sk-live-abc123',
    })
    await waitFor(() =>
      expect((screen.getByLabelText(/Access token/) as HTMLInputElement).value).toBe(''),
    )
  })

  it('redacts a refusal that names the secret field, showing neither message nor secret', async () => {
    callOperation.mockRejectedValueOnce(
      new ApiError('validation', 422, [
        { loc: ['body', 'token'], msg: 'Value error, sk-live-abc123 is not a valid token' },
      ]),
    )
    renderBlocks([form([BODY, SECRET], action({ refresh: 'none' }))])
    fireEvent.change(screen.getByLabelText(/Access token/), { target: { value: 'sk-live-abc123' } })

    fireEvent.click(screen.getByText('Save'))

    await waitFor(() => expect(screen.getByText('This value is not valid.')).toBeTruthy())
    expect(screen.queryByText(/is not a valid token/)).toBeNull()
    expect(screen.queryByText(/sk-live-abc123/)).toBeNull()
  })

  it('redacts a refusal naming no field to a fixed form message when a secret is present', async () => {
    callOperation.mockRejectedValueOnce(
      new ApiError('validation', 422, [
        { loc: ['body'], msg: 'Value error, token sk-live-abc123 was rejected' },
      ]),
    )
    renderBlocks([form([SECRET], action({ refresh: 'none' }))])

    fireEvent.click(screen.getByText('Save'))

    await waitFor(() =>
      expect(screen.getByText('Some of what you entered is not valid.')).toBeTruthy(),
    )
    expect(screen.queryByText(/sk-live-abc123/)).toBeNull()
  })

  it('redacts a string-detail refusal to a fixed form message when a secret is present', async () => {
    // The repo's normal app-route failure is HTTPException(status, "detail"): a
    // plain string, not the array that Pydantic ships. The form must redact it too.
    const said = 'token sk-live-abc123 was rejected by the provider'
    callOperation.mockRejectedValueOnce(new ApiError(said, 400, said))
    renderBlocks([form([SECRET], action({ refresh: 'none' }))])
    fireEvent.change(screen.getByLabelText(/Access token/), { target: { value: 'sk-live-abc123' } })

    fireEvent.click(screen.getByText('Save'))

    await waitFor(() =>
      expect(screen.getByText('Some of what you entered is not valid.')).toBeTruthy(),
    )
    expect(screen.queryByText(/was rejected by the provider/)).toBeNull()
    expect(screen.queryByText(/sk-live-abc123/)).toBeNull()
  })

  it('says what went wrong when a secret form never reached the server', async () => {
    // No response came, so no server words can echo the secret back. A redaction
    // here sends the operator to revoke a credential that is fine.
    callOperation.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    renderBlocks([form([SECRET], action({ refresh: 'none' }))])
    fireEvent.change(screen.getByLabelText(/Access token/), { target: { value: 'sk-live-abc123' } })

    fireEvent.click(screen.getByText('Save'))

    await waitFor(() => expect(screen.getByText('Failed to fetch')).toBeTruthy())
    expect(screen.queryByText('Some of what you entered is not valid.')).toBeNull()
  })

  it('keeps the server words for a non-secret field even when the form holds a secret', async () => {
    callOperation.mockRejectedValueOnce(
      new ApiError('validation', 422, [
        { loc: ['body', 'budget'], msg: 'Input should be greater than 0' },
      ]),
    )
    const budget: Field = {
      field: 'number',
      name: 'budget',
      label: 'Budget',
      value: null,
      minimum: 0,
      maximum: null,
      step: null,
      helpText: '',
      isRequired: false,
    }
    renderBlocks([form([budget, SECRET], action({ refresh: 'none' }))])

    fireEvent.click(screen.getByText('Save'))

    await waitFor(() => expect(screen.getByText('Input should be greater than 0')).toBeTruthy())
  })

  it('keeps the server words for an unmatched refusal when the form holds no secret', async () => {
    callOperation.mockRejectedValueOnce(
      new ApiError('validation', 422, [{ loc: ['body', 'nowhere'], msg: 'model level: incoherent' }]),
    )
    renderBlocks([form([BODY], action({ refresh: 'none' }))])

    fireEvent.click(screen.getByText('Save'))

    await waitFor(() => expect(screen.getByText(/model level: incoherent/)).toBeTruthy())
  })
})

describe('an upload field', () => {
  function pick(container: HTMLElement, file: File) {
    const input = container.querySelector<HTMLInputElement>('input[type="file"]')!
    fireEvent.change(input, { target: { files: [file] } })
  }

  it('opens the picker with the field filter to choose or replace a file', () => {
    const { container } = renderBlocks([form([PHOTO])])
    const input = screen.getByLabelText('Photo Choose a file') as HTMLInputElement
    const pickerClick = vi.fn()
    input.addEventListener('click', pickerClick)

    expect(input.accept).toBe('image/*')
    fireEvent.click(screen.getByText('Choose a file'))
    expect(pickerClick).toHaveBeenCalledOnce()
    pick(container, SHOPFRONT)
    fireEvent.click(screen.getByText('Replace'))
    expect(pickerClick).toHaveBeenCalledTimes(2)
  })

  it('shows the same picture again after Remove and releases each picture URL', () => {
    const { container, unmount } = renderBlocks([form([PHOTO])])
    const input = screen.getByLabelText('Photo') as HTMLInputElement
    pick(container, SHOPFRONT)
    // jsdom does not set the input value when the test supplies a file list.
    Object.defineProperty(input, 'value', { value: SHOPFRONT.name, writable: true })
    expect(screen.getByRole('img', { name: SHOPFRONT.name }).getAttribute('src')).toBe('blob:photo')
    expect(screen.getByText('5 B')).toBeTruthy()
    expect(upload).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Remove shopfront.jpg' }))

    expect(screen.queryByRole('img')).toBeNull()
    expect(screen.getByText('No file')).toBeTruthy()
    expect(input.value).toBe('')
    expect(document.activeElement).toBe(input)
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:photo')
    pick(container, SHOPFRONT)
    expect(screen.getByRole('img', { name: SHOPFRONT.name })).toBeTruthy()
    unmount()
    expect(URL.revokeObjectURL).toHaveBeenCalledTimes(2)
  })

  it('submits the file dropped on a required row even when the picker filters it out', async () => {
    const file = new File(['report'], 'report.txt', { type: 'text/plain' })
    upload.mockResolvedValueOnce({
      id: 'report', name: file.name, size: file.size, contentType: file.type, url: '/api/files/report',
    })
    renderBlocks([form([{ ...PHOTO, isRequired: true }])])
    fireEvent.drop(screen.getByText('No file'), { dataTransfer: { files: [file] } })

    expect(screen.getByText(file.name)).toBeTruthy()
    expect(screen.queryByRole('img')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', { photo: 'report' }))
    expect(upload).toHaveBeenCalledWith('field_notes', file)
  })

  it('stores the file first and submits what it is called', async () => {
    upload.mockResolvedValue({
      id: 'file-7',
      name: 'shopfront.jpg',
      contentType: 'image/jpeg',
      size: 12,
      url: '/api/files/file-7',
    })
    const { container } = renderBlocks([form([PHOTO])])
    const chosen = new File(['jpeg bytes'], 'shopfront.jpg', { type: 'image/jpeg' })
    pick(container, chosen)

    fireEvent.submit(container.querySelector('form')!)

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(upload).toHaveBeenCalledWith('field_notes', chosen)
    expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', {
      photo: 'file-7',
    })
  })

  it('leaves out an upload with no file, so an edit keeps the file that it holds', async () => {
    const { container } = renderBlocks([form([REQUIRED_BODY, PHOTO])])
    fireEvent.change(screen.getByLabelText(/Note/), { target: { value: 'Fan noise.' } })

    fireEvent.submit(container.querySelector('form')!)

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    expect(upload).not.toHaveBeenCalled()
    expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', {
      body: 'Fan noise.',
    })
  })

  it('has no selected file after a successful submit', async () => {
    upload.mockResolvedValue({
      id: 'file-7',
      name: 'shopfront.jpg',
      contentType: 'image/jpeg',
      size: 12,
      url: '/api/files/file-7',
    })
    const { container } = renderBlocks([form([PHOTO], action({ refresh: 'none' }))])
    pick(container, new File(['jpeg bytes'], 'shopfront.jpg', { type: 'image/jpeg' }))
    expect(container.querySelector<HTMLInputElement>('input[type="file"]')!.files).toHaveLength(1)

    fireEvent.submit(container.querySelector('form')!)

    await waitFor(() => expect(callOperation).toHaveBeenCalled())
    await waitFor(() =>
      expect(container.querySelector<HTMLInputElement>('input[type="file"]')!.files).toHaveLength(0),
    )
  })

  it('puts a refused file on its own field and writes nothing', async () => {
    upload.mockRejectedValue(
      new ApiError('That file is larger than 25 MB. Choose a smaller one.', 413, null),
    )
    const { container } = renderBlocks([form([PHOTO])])
    pick(container, new File(['jpeg bytes'], 'huge.jpg', { type: 'image/jpeg' }))

    const formElement = container.querySelector('form')!
    fireEvent.submit(formElement)

    await waitFor(() =>
      expect(within(formElement).getByRole('alert').textContent).toContain('larger than 25 MB'),
    )
    expect(callOperation).not.toHaveBeenCalled()
    const input = screen.getByLabelText('Photo')
    expect(input.getAttribute('aria-describedby')).toBe(within(formElement).getByRole('alert').id)
    expect(input.getAttribute('aria-invalid')).toBe('true')
  })
})

describe('a multi-upload field', () => {
  beforeEach(() => {
    upload.mockImplementation(async (_app, file) => ({
      id: `id-${file.name}`,
      name: file.name,
      contentType: file.type,
      size: file.size,
      url: `/api/files/id-${file.name}`,
    }))
  })

  it.each(['form', 'action'])('submits all file ids after every upload (%s)', async (owner) => {
    const sends = action({ refresh: 'none' })
    const { container } = renderBlocks([
      owner === 'form' ? form([PHOTOS], sends) : { ...sends, fields: [PHOTOS] },
    ])
    if (owner === 'action') fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    const input = screen.getByLabelText('Photos') as HTMLInputElement
    expect(input.multiple).toBe(true)
    expect(input.accept).toBe('image/*')
    fireEvent.change(input, { target: { files: [SHOPFRONT, INTERIOR] } })
    expect(screen.getByText('shopfront.jpg')).toBeTruthy()
    expect(screen.getByText('interior.jpg')).toBeTruthy()
    expect(upload).not.toHaveBeenCalled()

    fireEvent.submit(container.querySelector('form')!)

    await waitFor(() =>
      expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', {
        photos: ['id-shopfront.jpg', 'id-interior.jpg'],
      }),
    )
    expect(upload).toHaveBeenNthCalledWith(1, 'field_notes', SHOPFRONT)
    expect(upload).toHaveBeenNthCalledWith(2, 'field_notes', INTERIOR)
    if (owner === 'action') {
      await waitFor(() => expect(container.querySelector('dialog')).toBeNull())
      fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    }
    await waitFor(() => expect(screen.queryByText('shopfront.jpg')).toBeNull())
    expect(screen.queryByText('interior.jpg')).toBeNull()
    expect((screen.getByLabelText('Photos') as HTMLInputElement).files).toHaveLength(0)
  })

  it('removes one selected file before upload', async () => {
    const { container } = renderBlocks([form([PHOTOS], action({ refresh: 'none' }))])
    fireEvent.change(screen.getByLabelText('Photos'), { target: { files: [SHOPFRONT, INTERIOR] } })

    fireEvent.click(screen.getByRole('button', { name: 'Remove shopfront.jpg' }))
    expect(screen.queryByText('shopfront.jpg')).toBeNull()
    fireEvent.submit(container.querySelector('form')!)

    await waitFor(() =>
      expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', {
        photos: ['id-interior.jpg'],
      }),
    )
    expect(upload).toHaveBeenCalledTimes(1)
    expect(upload).toHaveBeenCalledWith('field_notes', INTERIOR)
  })

  it('submits an empty optional field as a list', async () => {
    const { container } = renderBlocks([form([PHOTOS], action({ refresh: 'none' }))])

    fireEvent.submit(container.querySelector('form')!)

    await waitFor(() =>
      expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', {
        photos: [],
      }),
    )
    expect(upload).not.toHaveBeenCalled()
  })

  it('requires at least one file after the last selected file is removed', async () => {
    const { container } = renderBlocks([form([{ ...PHOTOS, isRequired: true }])])
    const input = screen.getByLabelText(/Photos/) as HTMLInputElement
    expect(input.checkValidity()).toBe(false)
    fireEvent.change(input, { target: { files: [SHOPFRONT] } })
    expect(input.checkValidity()).toBe(true)

    fireEvent.click(screen.getByRole('button', { name: 'Remove shopfront.jpg' }))
    expect(input.checkValidity()).toBe(false)
    const formElement = container.querySelector('form')!
    fireEvent.submit(formElement)

    await waitFor(() =>
      expect(within(formElement).getByRole('alert').textContent).toBe('Choose at least one file.'),
    )
    expect(upload).not.toHaveBeenCalled()
    expect(callOperation).not.toHaveBeenCalled()
  })

  it('keeps the selection on cancel and replaces it on another selection', () => {
    renderBlocks([form([PHOTOS])])
    const input = screen.getByLabelText('Photos')
    fireEvent.change(input, { target: { files: [SHOPFRONT] } })
    fireEvent.change(input, { target: { files: [] } })
    expect(screen.getByText('shopfront.jpg')).toBeTruthy()

    fireEvent.change(input, { target: { files: [INTERIOR] } })

    expect(screen.queryByText('shopfront.jpg')).toBeNull()
    expect(screen.getByText('interior.jpg')).toBeTruthy()
  })

  it.each(['form', 'action'])('blocks a partial list in a %s and permits correction', async (owner) => {
    upload
      .mockResolvedValueOnce({
        id: 'id-shopfront.jpg',
        name: SHOPFRONT.name,
        contentType: SHOPFRONT.type,
        size: SHOPFRONT.size,
        url: '/api/files/id-shopfront.jpg',
      })
      .mockRejectedValueOnce(
        new ApiError('That file is larger than 25 MB. Choose a smaller one.', 413, null),
      )
    const sends = action({ refresh: 'none' })
    const { container } = renderBlocks([
      owner === 'form' ? form([PHOTOS], sends) : { ...sends, fields: [PHOTOS] },
    ])
    if (owner === 'action') fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    const input = screen.getByLabelText('Photos')
    fireEvent.change(input, { target: { files: [SHOPFRONT, INTERIOR] } })

    const formElement = container.querySelector('form')!
    fireEvent.submit(formElement)

    const error = await within(formElement).findByRole('alert')
    expect(error.textContent).toContain('larger than 25 MB')
    expect(input.getAttribute('aria-invalid')).toBe('true')
    expect(input.getAttribute('aria-describedby')?.split(' ')).toContain(error.id)
    expect(callOperation).not.toHaveBeenCalled()
    expect(screen.getByText('shopfront.jpg')).toBeTruthy()
    expect(screen.getByText('interior.jpg')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Remove interior.jpg' }))
    fireEvent.submit(formElement)
    await waitFor(() =>
      expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', {
        photos: ['id-shopfront.jpg'],
      }),
    )
  })

  it('waits for the last upload before it calls the operation', async () => {
    let finish = () => {}
    upload
      .mockResolvedValueOnce({
        id: 'file-1',
        name: SHOPFRONT.name,
        contentType: SHOPFRONT.type,
        size: SHOPFRONT.size,
        url: '/api/files/file-1',
      })
      .mockImplementationOnce(() =>
        new Promise((resolve) => {
          finish = () => resolve({
            id: 'file-2',
            name: INTERIOR.name,
            contentType: INTERIOR.type,
            size: INTERIOR.size,
            url: '/api/files/file-2',
          })
        }),
      )
    const { container } = renderBlocks([form([PHOTOS], action({ refresh: 'none' }))])
    fireEvent.change(screen.getByLabelText('Photos'), { target: { files: [SHOPFRONT, INTERIOR] } })
    fireEvent.submit(container.querySelector('form')!)
    await waitFor(() => expect(upload).toHaveBeenCalledTimes(2))
    expect(callOperation).not.toHaveBeenCalled()
    expect((screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement).disabled).toBe(true)

    finish()

    await waitFor(() =>
      expect(callOperation).toHaveBeenCalledWith('POST', '/api/apps/field_notes/notes', {
        photos: ['file-1', 'file-2'],
      }),
    )
  })

  it('clears the native picker when an action dialog is canceled', () => {
    renderBlocks([action({ fields: [PHOTOS] })])
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    fireEvent.change(screen.getByLabelText('Photos'), { target: { files: [SHOPFRONT, INTERIOR] } })

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(screen.queryByText('shopfront.jpg')).toBeNull()
    expect(screen.queryByText('interior.jpg')).toBeNull()
    expect((screen.getByLabelText('Photos') as HTMLInputElement).files).toHaveLength(0)
    expect(upload).not.toHaveBeenCalled()
    expect(callOperation).not.toHaveBeenCalled()
  })
})

describe('forms of an App file', () => {
  function add(fields: Field[], inputs = {}, blocks: PageSnapshot['blocks'] = []) {
    const button = action({ icon: 'plus', label: 'Add note', fields })
    readPage.mockResolvedValue({
      ...notePage([]), controls: [button], blocks,
      forms: { write_note: { kind: 'add', title: 'Add note', inputs } },
    })
    return renderPage()
  }

  it('marks empty fields together, keeps a refused draft when a refresh removes the button and asks before discarding it', async () => {
    const { queryClient } = add([REQUIRED_BODY, AUTHOR], { body: { maxLength: 4 } })
    const trigger = await screen.findByRole('button', { name: 'Add note' })
    expect(trigger.querySelector('svg')).toBeTruthy()
    fireEvent.click(trigger)
    const note = screen.getByLabelText('Note required')
    fireEvent.click(dialogAction('Add note'))
    expect(screen.getByRole('alert').textContent).toBe('1 field needs a value: Note')
    expect(note.getAttribute('aria-invalid')).toBe('true')
    fireEvent.change(note, { target: { value: 'Wait here' } })
    fireEvent.click(dialogAction('Add note'))
    expect(screen.getByText('Use 4 characters or fewer.')).toBeTruthy()
    expect(screen.getByRole('alert').textContent).toBe('1 field needs a change: Note')
    expect(callOperation).not.toHaveBeenCalled()
    readPage.mockResolvedValue({ ...notePage([]), blocks: [] })
    await act(() => queryClient.invalidateQueries({ queryKey: ['page'] }))
    await waitFor(() => expect(trigger.isConnected).toBe(false))
    fireEvent.click(screen.getByText('Cancel'))
    fireEvent.click(screen.getByText('Keep editing'))
    expect(screen.getByLabelText('Note required')).toHaveProperty('value', 'Wait here')
    fireEvent.click(screen.getByText('Cancel'))
    fireEvent.click(screen.getByText('Discard'))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('keeps the form open when the question about its draft closes', async () => {
    add([BODY, AUTHOR])
    fireEvent.click(await screen.findByRole('button', { name: 'Add note' }))
    fireEvent.change(screen.getByLabelText('Note'), { target: { value: 'Wait here' } })
    fireEvent.click(screen.getByText('Cancel'))
    const question = screen.getByText('Discard what you typed?').closest('dialog')!
    const escape = new Event('cancel', { cancelable: true })
    act(() => { question.dispatchEvent(escape) })
    expect(escape.defaultPrevented).toBe(false)
    act(() => { question.dispatchEvent(new Event('close')) })
    expect(screen.queryByText('Discard what you typed?')).toBeNull()
    expect(screen.getByLabelText('Note')).toHaveProperty('value', 'Wait here')
  })

  it('opens a long start on its own page and returns to the original page', async () => {
    readPage.mockResolvedValue({
      ...notePage([]), controls: [action({ operation: 'start_digest', label: 'Start now', fields: [BODY] })], blocks: [],
      forms: { start_digest: { kind: 'start', page: true, title: 'Write digest', description: 'For the team.', inputs: {} } },
    })
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Start now' }))
    expect(await screen.findByRole('heading', { name: 'Write digest' })).toBeTruthy()
    expect(screen.queryByRole('dialog')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(await screen.findByRole('button', { name: 'Start now' })).toBeTruthy()
  })

  it('keeps the original instant of a row input and converts a new time in the reader’s zone', async () => {
    const time = { ...BODY, field: 'date_time' as const, name: 'due', label: 'Due', value: '2027-01-08T09:30:33Z' }
    readPage.mockResolvedValue({
      ...notePage([]), controls: [action({ operation: 'start_digest', label: 'Start now', fields: [time, AUTHOR] })], blocks: [],
      forms: { start_digest: { kind: 'start', title: 'Send', inputs: { due: { fromRow: true } } } },
    })
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Start now' }))
    expect(screen.getByLabelText('Due')).toHaveProperty('value', '2027-01-08T04:30')
    callOperation.mockRejectedValueOnce(new ApiError('Try again.', 422, 'Try again.'))
    fireEvent.click(dialogAction('Send'))
    await screen.findByRole('alert')
    expect(callOperation.mock.calls[0]![2]).not.toHaveProperty('due')
    fireEvent.change(screen.getByLabelText('Due'), { target: { value: '2027-03-14T02:30' } })
    fireEvent.click(dialogAction('Send'))
    expect(screen.getByText(/this time does not exist/)).toBeTruthy()
    fireEvent.change(screen.getByLabelText('Due'), { target: { value: '2027-03-14T03:30' } })
    fireEvent.click(dialogAction('Send'))
    await waitFor(() => expect(callOperation).toHaveBeenCalledTimes(2))
    expect(callOperation.mock.calls[1]![2]).toHaveProperty('due', '2027-03-14T07:30:00.000Z')
  })

  it('keeps needed and optional accounts visible and distinguishes a personal connection from an install', async () => {
    const account = { ...BODY, field: 'select' as const, options: [] }
    add([{ ...account, label: 'Page', isRequired: true }, { ...account, label: 'Mailbox', name: 'mailbox' }], {
      body: { service: 'Facebook', install: true }, mailbox: { service: 'Mail', connect: '/api/connect' },
    }, [{ block: 'callout', title: 'Facebook is not connected', text: 'Install Facebook.', tone: 'warning', controls: [] }])
    await screen.findByText('Install Facebook.')
    fireEvent.click(await screen.findByRole('button', { name: 'Add note' }))
    expect(screen.queryByText('Install Facebook.')).toBeNull()
    expect(screen.getByText('Facebook is not connected').closest('dialog')).toBeTruthy()
    expect(screen.getByText('Ask an admin to connect Facebook.')).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Connect Mail' }).getAttribute('href')).toBe('/api/connect')
    expect(screen.getAllByText('Not connected')).toHaveLength(2)
    expect(dialogAction('Add note')).toHaveProperty('disabled', true)
  })

  it('shows the row, column and correction for a refused cell', async () => {
    add([{ ...BODY, field: 'rows', isMany: true, maxRows: 2, value: [], fields: [REQUIRED_BODY] }],
      { body: { rowLabel: 'Line' } })
    fireEvent.click(await screen.findByRole('button', { name: 'Add note' }))
    fireEvent.click(screen.getByText('+ Add one'))
    fireEvent.click(dialogAction('Add note'))
    expect(screen.getByRole('alert').textContent).toBe('1 field needs a value: Line 1: Note')
    expect(screen.getByText('Fill this in.')).toBeTruthy()
  })

  it('lets a different linked row satisfy a missing workflow need', async () => {
    const options = ['Ana', 'Kai'].map(label => ({ label, value: label, group: '', link: null }))
    const fields = [{ ...AUTHOR, field: 'select' as const, options }]
    readPage.mockResolvedValue({
      ...notePage([]), controls: [action({ operation: 'start_digest', label: 'Start now', fields })], blocks: [],
      forms: { start_digest: { kind: 'start', title: 'Send', inputs: {} } },
    })
    callOperation.mockRejectedValueOnce(new ApiError('Missing email', 422, [{
      msg: '“Send” needs the email of the author.', edit: { label: 'Edit author', url: '/field_notes?edit=1' },
    }]))
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Start now' }))
    fireEvent.click(dialogAction('Send'))
    expect(await screen.findByRole('link', { name: 'Edit author' })).toBeTruthy()
    expect(dialogAction('Send')).toHaveProperty('disabled', true)
    fireEvent.change(screen.getByLabelText('Author'), { target: { value: 'Kai' } })
    fireEvent.click(dialogAction('Send'))
    await waitFor(() => expect(callOperation).toHaveBeenCalledTimes(2))
    expect(callOperation.mock.calls[1]![2]).toEqual({ author: 'Kai' })
  })

  it('opens a fold on refusal and keeps all the values of a list of dates', async () => {
    const fields: Field[] = [
      ...Array.from({ length: 10 }, (_, n) => ({ ...BODY, name: 'line' + n, label: 'Line ' + n })),
      { ...BODY, field: 'text_area', name: 'visits', label: 'Visits', value: '2027-01-08T09:30:00Z\n2027-07-14T05:30:00Z',
        isList: true, isMarkdown: false, rows: 3 },
    ]
    add(fields, { visits: { type: 'time', many: true } })
    fireEvent.click(await screen.findByRole('button', { name: 'Add note' }))
    const fold = screen.getByText('Text and lists').closest('details')!
    expect(fold.open).toBe(false)
    expect(screen.getByLabelText('Visits 1')).toHaveProperty('value', '2027-01-08T04:30')
    expect(screen.getByLabelText('Visits 2')).toHaveProperty('value', '2027-07-14T01:30')
    callOperation.mockRejectedValueOnce(new ApiError('Validation', 422, [{ loc: ['body', 'line0'], msg: 'Use a name.' }]))
    fireEvent.click(dialogAction('Add note'))
    await waitFor(() => expect(fold.open).toBe(true))
    expect(screen.getByRole('alert').textContent).toContain('Line 0')
  })
})
