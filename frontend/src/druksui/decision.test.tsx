import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { Router } from 'wouter'
import { useLocationProperty } from 'wouter/use-browser-location'

import { api, ApiError } from '../api/client'
import { useSSE } from '../api/sse'
import type { Block, Gate, Link, PageSnapshot } from '../api/types'
import { ActionMessageProvider } from '../components/MessageBar'
import { AppPage } from './AppPage'
import { pageQueryKey } from './pages'

vi.mock('../api/client', async (original) => ({
  ...(await original<typeof import('../api/client')>()),
  api: {
    listApps: vi.fn(), readPage: vi.fn(), getGate: vi.fn(), answerGate: vi.fn(), artifact: vi.fn(), getRun: vi.fn(),
  },
}))
vi.mock('../api/sse', () => ({ useSSE: vi.fn() }))

const parkedAt = '2020-09-06T00:00:00.123456Z'
const run = 'run%?#é'
const gateControls = (id: string): Extract<Block, { block: 'gate_controls' }> => ({
  block: 'gate_controls',
  subject: { subjectApp: 'notes', subjectType: 'note', subjectId: 'a' },
  status: {
    state: 'parked',
    run: id,
    kind: 'field_notes.summarize',
    label: 'Summarize',
    canRetry: false,
    agent: null,
    gate: 'review',
    failure: null,
    reason: null,
    triggeredAt: null,
    accountUsername: null,
    phase: null,
    phaseEndsAt: null,
  },
})
const gate: Gate = {
  run,
  gate: 'review',
  parkedAt,
  ask: { presentation: 'in_app', controls: [{ id: 'approve', label: 'Approve', note_required: false }], questions: [] },
  artifact: null,
}

function mount(blocks: Block[], target = true, questionCount?: number) {
  const query = target ? `?${new URLSearchParams({ run, parkedAt })}` : ''
  window.history.replaceState(null, '', `/notes/items/a%2520b%2Fc%3F%23%C3%A9${query}`)
  vi.mocked(api.listApps).mockResolvedValue([
    {
      name: 'notes',
      icon: 'box',
      description: '',
      builtin: false,
      subjectTypes: ['note'],
      hasFrontend: false,
      hasAppFile: false,
      navigation: [],
      operations: [],
      pages: [
        {
          name: 'item', label: 'Item', path: '/notes/items/{id:path}',
          parent: '', order: 0, subjectType: 'note',
        },
      ],
    },
  ])
  vi.mocked(api.readPage).mockResolvedValue({
    title: 'Delivery confirmation', description: '', controls: [], follows: null, blocks, questionCount,
  })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <Router><ActionMessageProvider><AppPage app="notes" page="item" /></ActionMessageProvider></Router>
    </QueryClientProvider>,
  )
}

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  window.history.replaceState(null, '', '/')
})

it('opens the exact decision and decodes request identifiers only once', async () => {
  vi.mocked(api.getGate).mockResolvedValue(gate)
  mount([gateControls(run)])
  expect(await screen.findByRole('button', { name: 'Approve' })).toBeTruthy()
  expect(api.getGate).toHaveBeenCalledWith(run)
  expect(api.readPage).toHaveBeenCalledWith('notes', '/items/a%2520b%2Fc%3F%23%C3%A9')
})

it('does not expose a new round through an old decision link', async () => {
  vi.mocked(api.getGate).mockResolvedValue({ ...gate, parkedAt: '2020-09-07T00:00:00Z' })
  mount([gateControls(run)])
  expect((await screen.findByRole('alert')).textContent).toContain('has changed')
  expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull()
})

it.each<{ blocks: Block[] }>([
  { blocks: [] },
  { blocks: [gateControls('new-run')] },
])('does not substitute a missing decision with other controls: %j', async ({ blocks }) => {
  mount(blocks)
  expect((await screen.findByRole('alert')).textContent).toContain('unavailable')
  expect(api.getGate).not.toHaveBeenCalled()
  expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull()
})

it('does not report an answered decision as unavailable when its region rereads', async () => {
  const decision = (blocks: Block[]): Block => ({
    block: 'section', title: 'Decision', name: 'decision', controls: [],
    follows: { subjectApp: 'notes', subjectType: 'note', subjectId: 'a' }, blocks,
  })
  vi.mocked(api.getGate).mockResolvedValue(gate)
  vi.mocked(api.answerGate).mockImplementation(async () => {
    vi.mocked(api.getGate).mockRejectedValue(new ApiError('Closed', 409, null))
    return { run, parkedAt, result: 'answered', message: 'Answer sent for **Delivery confirmation**.' }
  })
  mount([decision([gateControls(run)])])
  fireEvent.click(await screen.findByRole('button', { name: 'Approve' }))
  expect((await screen.findByRole('status')).textContent).toBe('Answer sent for Delivery confirmation.')

  vi.mocked(api.readPage).mockResolvedValue({
    title: 'Delivery confirmation', description: '', controls: [], follows: null,
    blocks: [decision([{ block: 'text', text: 'No decision is waiting.' }])],
  })
  await act(async () => vi.mocked(useSSE).mock.calls.at(-1)?.[1].handlers.snapshot?.({}))

  expect(await screen.findByText('No decision is waiting.')).toBeTruthy()
  expect(screen.queryByRole('alert')).toBeNull()
  expect(screen.getByRole('status').textContent).toBe('Answer sent for Delivery confirmation.')
  // The page has no row, so the run that stays in the address is not a selection.
  expect(new URLSearchParams(window.location.search).has('parkedAt')).toBe(false)
  expect(api.getRun).not.toHaveBeenCalled()
})

it('does not report a decision as unavailable when its region rereads before the reply to the answer', async () => {
  const decision = (blocks: Block[]): Block => ({
    block: 'section', title: 'Decision', name: 'decision', controls: [],
    follows: { subjectApp: 'notes', subjectType: 'note', subjectId: 'a' }, blocks,
  })
  let reply!: () => void
  const replied = new Promise<void>((resolve) => {
    reply = resolve
  })
  vi.mocked(api.getGate).mockResolvedValue(gate)
  vi.mocked(api.answerGate).mockImplementation(async () => {
    await replied
    return { run, parkedAt, result: 'answered', message: 'Answer sent for **Delivery confirmation**.' }
  })
  mount([decision([gateControls(run)])])
  fireEvent.click(await screen.findByRole('button', { name: 'Approve' }))
  await waitFor(() => expect(api.answerGate).toHaveBeenCalled())

  vi.mocked(api.getGate).mockRejectedValue(new ApiError('Closed', 409, null))
  vi.mocked(api.readPage).mockResolvedValue({
    title: 'Delivery confirmation', description: '', controls: [], follows: null,
    blocks: [decision([{ block: 'text', text: 'No decision is waiting.' }])],
  })
  await act(async () => vi.mocked(useSSE).mock.calls.at(-1)?.[1].handlers.snapshot?.({}))
  expect(await screen.findByText('No decision is waiting.')).toBeTruthy()
  expect(screen.queryByRole('alert')).toBeNull()

  await act(async () => reply())
  expect((await screen.findByRole('status')).textContent).toBe('Answer sent for Delivery confirmation.')
})

it('shows the next question of the row after an answer', async () => {
  const decision = (id: string): Block => ({
    block: 'section', title: 'Decision', name: 'decision', controls: [],
    follows: { subjectApp: 'notes', subjectType: 'note', subjectId: 'a' }, blocks: [gateControls(id)],
  })
  vi.mocked(api.getGate).mockResolvedValue(gate)
  vi.mocked(api.answerGate).mockImplementation(async () => {
    vi.mocked(api.getGate).mockRejectedValue(new ApiError('Closed', 409, null))
    return { run, parkedAt, result: 'answered', message: 'Answer sent for **Delivery confirmation**.' }
  })
  mount([decision(run)], false)
  fireEvent.click(await screen.findByRole('button', { name: 'Approve' }))
  expect((await screen.findByRole('status')).textContent).toBe('Answer sent for Delivery confirmation.')

  // The next workflow of the row asks, and the read of its question has no reply yet.
  vi.mocked(api.getGate).mockReturnValue(new Promise(() => {}))
  vi.mocked(api.readPage).mockResolvedValue({
    title: 'Delivery confirmation', description: '', controls: [], follows: null, blocks: [decision('next-run')],
  })
  await act(async () => vi.mocked(useSSE).mock.calls.at(-1)?.[1].handlers.snapshot?.({}))

  expect(await screen.findByText('Reading the input request…')).toBeTruthy()
})

it('keeps direct app visits actionable', async () => {
  vi.mocked(api.getGate).mockResolvedValue(gate)
  mount([gateControls(run)], false)
  await waitFor(() => expect(screen.getByRole('button', { name: 'Approve' })).toBeTruthy())
})

const questionLinks: Link[] = ['post', 'reply'].map((subjectType) => ({
  block: 'link', label: '', page: '', arguments: {}, url: '', subject: { subjectApp: 'posts', subjectType, subjectId: '1' },
}))

const answeredPage: PageSnapshot = {
  title: 'Launch video', description: '', controls: [], follows: null, questionLinks: [],
  blocks: [{ block: 'text', text: 'Saved facts' }],
}

function rowPage(subjectType: string, rows = questionLinks): PageSnapshot {
  const subject = { subjectApp: 'posts', subjectType, subjectId: '1' }
  const controls = { ...gateControls(subjectType), subject }
  return {
    title: subjectType === 'post' ? 'Launch video' : 'Dana',
    description: '', controls: [], follows: null, questionLinks: rows,
    status: { value: 'subject_status', subject, working: 'Working', default: '', status: controls.status },
    blocks: [{
      block: 'section', name: 'row', title: '', controls: [], follows: null,
      blocks: [controls, { block: 'card', title: 'Details', description: '', controls: [], blocks: [] }],
    }],
  }
}

const editForm: Block = {
  block: 'form', title: '', description: '', submit: 'button', layout: 'inplace', extraActions: [],
  fields: [{
    field: 'text', name: 'title', label: 'Title', value: 'Launch video', placeholder: '', helpText: '',
    isRequired: false,
  }],
  action: {
    block: 'action', label: 'Save', operation: 'save', arguments: {}, fields: [], tone: 'primary',
    confirm: '', refresh: 'none', link: null,
  },
}

// The shell gives the router the query without its question mark.
const useShellSearch = () => useLocationProperty(() => window.location.search.slice(1))

const askControls = [{ id: 'continue', label: 'Continue', note_required: false }, { id: 'stop', label: 'Stop', note_required: false }]

function openRow(
  subjectType = 'post', search = '', rows?: Link[], message = 'Answer sent for **Launch video**.',
  ask: Pick<Gate['ask'], 'controls' | 'approves'> = {},
) {
  window.history.replaceState(null, '', `/posts/${subjectType}/1${search}`)
  vi.mocked(api.listApps).mockResolvedValue([])
  const listed = rows ?? (subjectType === 'post' ? questionLinks : questionLinks.slice(1))
  vi.mocked(api.readPage).mockImplementation(async (_app, path) => {
    const page = rowPage(path === '/post/1' ? 'post' : 'reply', listed)
    return { ...page, blocks: [...page.blocks, editForm] }
  })
  vi.mocked(api.getRun).mockImplementation(async (id) => ({
    subject: { app: 'posts', type: id, id: '1' },
    run: {
      id, app: 'posts', kind: 'posts.review', label: 'Review', retryFrom: null, state: 'parked', gate: 'ask',
      createdAt: parkedAt, updatedAt: parkedAt, accountUsername: 'op', agentCalls: [],
    },
    documents: [], texts: {}, steps: [],
  }))
  // The workflow takes an accepted answer, so the next read finds its gate closed.
  const answered = new Set<string>()
  vi.mocked(api.answerGate).mockImplementation(async (id, answer) => {
    answered.add(id)
    return { run: id, parkedAt: answer.parkedAt, result: 'answered', message }
  })
  vi.mocked(api.getGate).mockImplementation(async (id) => {
    if (answered.has(id)) throw new ApiError('Closed', 409, null)
    return {
      ...gate, run: id, gate: 'ask',
      ask: {
        presentation: 'in_app', label: id === 'post' ? 'Approve this post?' : 'Send the reply?',
        context: [{ block: 'text', text: 'The draft' }],
        controls: askControls,
        ...ask,
      },
    }
  })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <Router searchHook={useShellSearch}>
        <ActionMessageProvider><AppPage app="posts" page={subjectType} /></ActionMessageProvider>
      </Router>
    </QueryClientProvider>,
  )
  return client
}

it('shows the question, context, controls and time above the facts', async () => {
  openRow()
  const heading = await screen.findByRole('heading', { name: 'Approve this post?' })
  const card = heading.closest('section')!
  expect(within(card).getAllByText('Approve this post?')).toHaveLength(1)
  expect(within(card).getByText('The draft')).toBeTruthy()
  expect(within(card).getAllByRole('button').map((button) => button.textContent)).toEqual(['Continue', 'Stop'])
  expect(card.querySelector('time')?.getAttribute('datetime')).toBe(parkedAt)
  expect(card.querySelector('time')?.textContent).toBe('Asked Sun 6 Sep 2020')
  expect(card.nextElementSibling?.textContent).toBe('Details')
})

it('keeps the usual controls when a question passes to another person', async () => {
  openRow()
  await screen.findByText('1 of 2')
  vi.mocked(api.readPage).mockResolvedValue(rowPage('post', []))
  vi.mocked(api.getGate).mockResolvedValue({
    ...gate, run: 'post', parkedAt: '2020-09-07T00:00:00Z',
    ask: { ...gate.ask, label: 'Review for Bo', approver: 'bo' },
  })
  await act(async () => vi.mocked(useSSE).mock.calls.at(-1)?.[1].handlers.snapshot?.({}))

  await screen.findByRole('button', { name: 'Approve' })
  expect(screen.getByText('Review for Bo')).toBeTruthy()
  expect(screen.queryByRole('navigation', { name: 'Questions' })).toBeNull()
})

it('links the questions in both directions and stops at each end', async () => {
  openRow()
  await screen.findByText('1 of 2')
  expect(screen.getByRole('link', { name: 'Previous' }).getAttribute('aria-disabled')).toBe('true')
  const next = screen.getByRole('link', { name: 'Next' })
  expect(next.getAttribute('href')).toBe('/posts/reply/1')
  fireEvent.click(next)
  await screen.findByText('2 of 2')
  expect(screen.getByRole('link', { name: 'Next' }).getAttribute('aria-disabled')).toBe('true')
  fireEvent.click(screen.getByRole('link', { name: 'Previous' }))
  expect(await screen.findByRole('heading', { name: 'Approve this post?' })).toBeTruthy()
})

it.each([
  {
    subjectType: 'post', title: 'Launch video', path: '/reply/1', heading: 'Send the reply?',
    choice: 'Approve', sentence: '**Launch video** approved.', expected: 'Launch video approved.',
    page: rowPage('reply', questionLinks.slice(1)),
  },
  {
    subjectType: 'reply', title: 'Dana', path: '', heading: 'Overview',
    choice: 'Reject', sentence: '**Dana** rejected.', expected: 'Dana rejected.',
    page: { title: 'Overview', controls: [], description: '', follows: null, blocks: [] },
  },
])('reads the destination again and shows the answer after $choice', async ({
  subjectType, title, path, heading, page, choice, sentence, expected,
}) => {
  const client = openRow(subjectType, '', undefined, sentence, {
    approves: 'approval',
    controls: [{ id: 'continue', label: 'Approve', note_required: false }, { id: 'stop', label: 'Reject', note_required: false }],
  })
  const button = await screen.findByRole('button', { name: choice })
  const destinationKey = pageQueryKey('posts', path, '')
  client.setQueryData(destinationKey, { ...rowPage('post'), title: 'Cached question' })
  let finishRead!: (page: PageSnapshot) => void
  const destinationRead = new Promise<PageSnapshot>((resolve) => {
    finishRead = resolve
  })
  // Before it opens the next row, the page reads that the row still waits.
  vi.mocked(api.readPage).mockImplementation(
    async () => (window.location.pathname === `/posts${path}` ? destinationRead : page),
  )
  fireEvent.click(button)

  await waitFor(() => expect(window.location.pathname).toBe(`/posts${path}`))
  await waitFor(() => expect(api.readPage).toHaveBeenLastCalledWith('posts', path))
  expect(client.getQueryData(destinationKey)).toBeUndefined()
  expect(screen.queryByRole('heading', { name: /Cached question/ })).toBeNull()
  await act(async () => finishRead(page))
  await screen.findByRole('heading', { name: heading })
  if (path) expect(screen.getByText('1 of 1')).toBeTruthy()
  const message = screen.getByRole('status')
  expect(message.textContent).toBe(expected)
  expect(message.querySelector('strong')?.textContent).toBe(title)
})

it('opens the earlier row that still waits after the last question', async () => {
  openRow('reply', '', questionLinks, 'Answer sent for **Dana Whitfield**.')
  await screen.findByText('2 of 2')
  fireEvent.click(screen.getByRole('button', { name: 'Continue' }))

  await screen.findByRole('heading', { name: 'Approve this post?' })
  expect(window.location.pathname).toBe('/posts/post/1')
  expect(screen.getByRole('status').textContent).toBe('Answer sent for Dana Whitfield.')
})

it('sends the note of Request changes, says that changes are requested and opens the row that still waits', async () => {
  openRow('reply', '', questionLinks, 'Changes requested for **Dana Whitfield**.', {
    controls: [askControls[0]!, { id: 'request_changes', label: 'Request changes', note_required: true }, askControls[1]!],
  })
  fireEvent.click(await screen.findByRole('button', { name: 'Request changes' }))
  fireEvent.change(screen.getByRole('textbox', { name: 'What must change?' }), { target: { value: 'Name the film.' } })
  fireEvent.click(screen.getByRole('button', { name: 'Send request' }))

  await screen.findByRole('heading', { name: 'Approve this post?' })
  expect(api.answerGate).toHaveBeenCalledWith('reply', {
    parkedAt, control: 'request_changes', answers: {}, note: 'Name the film.',
  })
  expect(screen.getByRole('status').textContent).toBe('Changes requested for Dana Whitfield.')
})

it('opens no row whose question another person answered after the read of the list', async () => {
  openRow()
  const button = await screen.findByRole('button', { name: 'Continue' })
  vi.mocked(api.readPage).mockImplementation(async (_app, path) => {
    if (path === '/reply/1') return rowPage('reply', [])
    return { title: 'Overview', controls: [], description: '', follows: null, blocks: [] }
  })
  fireEvent.click(button)

  await screen.findByRole('heading', { name: 'Overview' })
  expect(window.location.pathname).toBe('/posts')
  expect(api.readPage).toHaveBeenCalledWith('posts', '/reply/1')
  expect(screen.getByRole('status').textContent).toBe('Answer sent for Launch video.')
})

it('keeps the form and the typed text when the answer comes during Edit', async () => {
  openRow('post', '?edit=1')
  const input = await screen.findByRole('textbox', { name: 'Title' })
  expect(screen.getByRole('link', { name: 'Cancel' })).toBeTruthy()
  fireEvent.change(input, { target: { value: 'Launch video, second cut' } })
  fireEvent.click(await screen.findByRole('button', { name: 'Continue' }))

  await waitFor(() => {
    const messages = screen.getAllByRole('status').map((message) => message.textContent)
    expect(messages).toContain('Answer sent for Launch video.')
  })
  expect(window.location.pathname).toBe('/posts/post/1')
  expect(window.location.search).toBe('?edit=1')
  expect((screen.getByRole('textbox', { name: 'Title' }) as HTMLInputElement).value).toBe('Launch video, second cut')
})

it('keeps a half-written request for changes on Edit and on Cancel', async () => {
  openRow('reply', '', questionLinks, '', {
    controls: [askControls[0]!, { id: 'request_changes', label: 'Request changes', note_required: true }, askControls[1]!],
  })
  fireEvent.click(await screen.findByRole('button', { name: 'Request changes' }))
  const request = screen.getByRole<HTMLTextAreaElement>('textbox', { name: 'What must change?' })
  fireEvent.change(request, { target: { value: 'Name the' } })

  await act(async () => { fireEvent.click(screen.getByRole('link', { name: 'Edit' })) })
  expect(screen.getByRole('textbox', { name: 'Title' })).toBeTruthy()
  expect(screen.getByRole('textbox', { name: 'What must change?' })).toBe(request)
  await act(async () => { fireEvent.click(screen.getByRole('link', { name: 'Cancel' })) })
  expect(screen.queryByRole('textbox', { name: 'Title' })).toBeNull()
  expect(screen.getByRole('textbox', { name: 'What must change?' })).toBe(request)
  expect(request.value).toBe('Name the')
})

it('stays on Edit and shows the message of the answer when the person opens Edit during the wait', async () => {
  openRow()
  const button = await screen.findByRole('button', { name: 'Continue' })
  let finishRead!: (page: PageSnapshot) => void
  vi.mocked(api.readPage).mockReturnValueOnce(new Promise((resolve) => {
    finishRead = resolve
  }))
  fireEvent.click(button)
  await waitFor(() => expect(api.readPage).toHaveBeenCalledWith('posts', '/reply/1'))

  await act(async () => { window.history.pushState(null, '', '?edit=1') })
  await screen.findByRole('heading', { name: /Launch video/ })
  await act(async () => finishRead(rowPage('reply', questionLinks.slice(1))))

  const message = (await screen.findByText('Launch video', { selector: '.message-bar strong' })).closest('.message-bar')
  expect(message?.textContent).toBe('Answer sent for Launch video.')
  expect(window.location.pathname).toBe('/posts/post/1')
  expect(window.location.search).toBe('?edit=1')
})

it('stays on the page that the person opened before Druks accepted the answer', async () => {
  openRow('reply')
  const button = await screen.findByRole('button', { name: 'Continue' })
  let accept!: () => void
  const accepted = new Promise<void>((resolve) => {
    accept = resolve
  })
  vi.mocked(api.answerGate).mockImplementation(async (id, answer) => {
    await accepted
    vi.mocked(api.getGate).mockRejectedValue(new ApiError('Closed', 409, null))
    return { run: id, parkedAt: answer.parkedAt, result: 'answered', message: 'Answer sent for **Dana**.' }
  })
  fireEvent.click(button)
  await waitFor(() => expect(api.answerGate).toHaveBeenCalled())
  await act(async () => { window.history.pushState(null, '', '/posts/post/1') })
  await screen.findByText('Approve this post?')

  await act(async () => accept())
  const readsOfTheAnsweredGate = () => vi.mocked(api.getGate).mock.calls.filter(([id]) => id === 'reply')
  await waitFor(() => expect(readsOfTheAnsweredGate()).toHaveLength(2))
  await act(async () => {})
  expect(window.location.pathname).toBe('/posts/post/1')
  expect(api.readPage).not.toHaveBeenCalledWith('posts', '')
})

it('reads the answered row without its card on Back', async () => {
  openRow('post', `?${new URLSearchParams({ run: 'post', parkedAt })}`)
  fireEvent.click(await screen.findByRole('button', { name: 'Continue' }))
  await screen.findByRole('heading', { name: 'Send the reply?' })

  vi.mocked(api.readPage).mockResolvedValue(answeredPage)
  vi.mocked(api.getGate).mockRejectedValue(new ApiError('Closed', 409, null))
  await act(async () => { window.history.back() })
  await screen.findByText('Saved facts')
  expect(window.location.pathname).toBe('/posts/post/1')
  expect(new URLSearchParams(window.location.search).has('parkedAt')).toBe(false)
  expect(screen.queryByRole('navigation', { name: 'Questions' })).toBeNull()
  expect(screen.queryByRole('alert')).toBeNull()
})

it.each([
  ['already_answered', 'This question has an answer already.'],
  [404, 'This input request has changed.'],
] as const)('stays and removes the closed question of a link after %s', async (result, text) => {
  openRow('post', `?${new URLSearchParams({ run: 'post', parkedAt })}`)
  const button = await screen.findByRole('button', { name: 'Continue' })
  vi.mocked(api.readPage).mockResolvedValue(answeredPage)
  vi.mocked(api.getGate).mockRejectedValue(new ApiError('Closed', 409, null))
  if (result === 404) {
    vi.mocked(api.answerGate).mockRejectedValue(new ApiError('Gone', result, null))
  } else {
    vi.mocked(api.answerGate).mockResolvedValue({
      run: 'post', parkedAt, result, message: 'This question has an answer already.',
    })
  }
  fireEvent.click(button)

  await screen.findByText('Saved facts')
  expect(screen.getByRole('alert').textContent).toBe(text)
  expect(screen.queryByRole('navigation', { name: 'Questions' })).toBeNull()
  expect(window.location.pathname).toBe('/posts/post/1')
  expect(api.getGate).toHaveBeenCalledTimes(2)
})

it('stays and shows the new question when Druks refuses the old round of a link with 409', async () => {
  openRow('post', `?${new URLSearchParams({ run: 'post', parkedAt })}`)
  const button = await screen.findByRole('button', { name: 'Continue' })
  expect(screen.getByRole('heading', { name: 'Review' }).nextElementSibling?.textContent).toBe('Waits for an answer')
  vi.mocked(api.answerGate).mockRejectedValue(new ApiError('Stale question', 409, null))
  vi.mocked(api.getGate).mockResolvedValue({
    ...gate, run: 'post', parkedAt: '2020-09-07T00:00:00Z',
    ask: { ...gate.ask, label: 'Approve the new draft?' },
  })
  fireEvent.click(button)

  await screen.findByRole('heading', { name: 'Approve the new draft?' })
  expect(screen.getByRole('button', { name: 'Approve' })).toBeTruthy()
  expect(screen.getByRole('alert').textContent).toBe('This input request has changed.')
  expect(window.location.pathname).toBe('/posts/post/1')
  expect(api.readPage).toHaveBeenCalledTimes(2)
})

it('keeps the only filled button on the short question beside a failed run', async () => {
  vi.mocked(api.getGate).mockResolvedValue(gate)
  const failed = gateControls('failed')
  failed.status = { ...failed.status, gate: null, state: 'failed', canRetry: true }
  mount([failed, {
    block: 'list', title: '', items: [{
      value: 'text', text: 'Parcel', meta: 'Delivery', question: run, askedAt: parkedAt,
      detail: 'Send the parcel?', image: null, link: null, description: '',
    }],
  }], false, 1)
  const approve = await screen.findByRole('button', { name: 'Approve' })
  expect(screen.getByRole('heading', { name: 'Send the parcel?' })).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Summarize again' })).toBeTruthy()
  expect(Array.from(document.querySelectorAll('.druks-button--primary'))).toEqual([approve])
})
