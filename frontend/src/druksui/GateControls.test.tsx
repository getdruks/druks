import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { api, ApiError } from '../api/client'
import type { Gate } from '../api/types'
import { ActionMessageContext } from '../lib/shell'
import { GateControls } from './GateControls'
import { PagesContext } from './pages'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  api: { getGate: vi.fn(), answerGate: vi.fn(), artifact: vi.fn() },
}))

const getGate = vi.mocked(api.getGate)
const answerGate = vi.mocked(api.answerGate)

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  window.history.replaceState(null, '', '/')
})

const GATE: Gate = {
  run: 'run-6f0a',
  gate: 'review_plan',
  parkedAt: '2026-08-29T09:14:02Z',
  ask: {
    presentation: 'in_app',
    controls: [{ id: 'approve', label: 'Approve', note_required: false }, { id: 'request_changes', label: 'Request changes', note_required: false }],
    questions: [
      {
        id: 'scope',
        prompt: 'Is the scope right?',
        options: [
          { id: 'yes', label: 'Yes', recommended: true },
          { id: 'no', label: 'No', recommended: false },
        ],
      },
    ],
    context: 'The plan covers three files.',
    reply_fields: ['action', 'answers', 'note'],
  },
  artifact: null,
}

const CLOSED = new ApiError('Run run-6f0a is not parked on a gate.', 409, null)
const SENT = { role: 'status', text: 'Answer sent for **Plan**.' }
const REPLACED = new ApiError('A newer run replaced this run.', 409, null, 'GATE_NOT_OPEN')

/** Render the controls in a shell whose message bar is a spy, and return the spy. */
function renderControls({ expected, onAnswer, client }: {
  expected?: string
  onAnswer?: () => void
  client?: QueryClient
} = {}) {
  const showMessage = vi.fn()
  render(
    <QueryClientProvider client={client ?? new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ActionMessageContext.Provider value={{ message: null, showMessage }}>
        <GateControls run={GATE.run} expected={expected} onAnswer={onAnswer} />
      </ActionMessageContext.Provider>
    </QueryClientProvider>,
  )
  return showMessage
}

/** Druks accepts the answer, and the workflow takes it before the next read of the gate. */
function mockAcceptedAnswer() {
  answerGate.mockImplementation(async (run, { parkedAt }) => {
    getGate.mockRejectedValue(CLOSED)
    return { run, parkedAt, result: 'answered', message: 'Answer sent for **Plan**.' }
  })
}

describe('GateControls', () => {
  it('derives its questions, options, and controls from the parked run', async () => {
    getGate.mockResolvedValue(GATE)
    renderControls()

    await waitFor(() => expect(screen.getByText('Is the scope right?')).toBeTruthy())
    expect(getGate).toHaveBeenCalledWith('run-6f0a')
    expect(screen.getByText('The plan covers three files.')).toBeTruthy()
    expect(screen.getByText('recommended')).toBeTruthy()
    expect(screen.getByText('Approve')).toBeTruthy()
    expect(screen.getByText('Request changes')).toBeTruthy()
  })

  it('answers through the gate route and echoes parkedAt', async () => {
    getGate.mockResolvedValue(GATE)
    mockAcceptedAnswer()
    renderControls()

    await waitFor(() => expect(screen.getByText('Approve')).toBeTruthy())
    fireEvent.click(screen.getAllByRole('radio')[0]!)
    fireEvent.click(screen.getByText('Approve'))

    await waitFor(() => expect(answerGate).toHaveBeenCalled())
    expect(answerGate).toHaveBeenCalledWith('run-6f0a', {
      parkedAt: '2026-08-29T09:14:02Z',
      control: 'approve',
      answers: { scope: 'yes' },
      note: '',
    })
  })

  it('shows the error of an answer that the server could not take, and keeps the question', async () => {
    getGate.mockResolvedValue(GATE)
    answerGate.mockRejectedValue(new ApiError('Druks is not available now.', 503, null))
    renderControls()

    await waitFor(() => expect(screen.getByText('Approve')).toBeTruthy())
    fireEvent.click(screen.getByText('Approve'))

    await waitFor(() => expect(screen.getByText('Druks is not available now.')).toBeTruthy())
    expect(screen.getByText('Approve')).toBeTruthy()
  })

  it('says so when the run is no longer waiting', async () => {
    getGate.mockRejectedValue(new ApiError('Run run-6f0a is not parked', 409, null))
    renderControls()

    expect(await screen.findByText('This question has an answer already')).toBeTruthy()
    expect(screen.queryByText('Approve')).toBeNull()
    getGate.mockResolvedValue(GATE)
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('Approve')).toBeTruthy()
  })

  it('says that a newer run replaced the run when that closed the request', async () => {
    getGate.mockRejectedValue(REPLACED)
    renderControls()

    expect(await screen.findByText('A newer run replaced this run.')).toBeTruthy()
  })

  it('rejects an owner link for a different request round', async () => {
    getGate.mockResolvedValue(GATE)
    renderControls({ expected: '2026-08-29T09:14:02.000001Z' })
    expect(await screen.findByText(/This question has changed/)).toBeTruthy()
    expect(screen.queryByText('Approve')).toBeNull()
    expect(answerGate).not.toHaveBeenCalled()
  })

  it.each([
    [`?run=${GATE.run}&parkedAt=${GATE.parkedAt}`, `?run=${GATE.run}`],
    [`?parkedAt=${GATE.parkedAt}`, ''],
  ])('drops an answered round from the address %s and says so at the address it keeps', async (search, kept) => {
    getGate.mockResolvedValue(GATE)
    mockAcceptedAnswer()
    window.history.replaceState(null, '', `/notes${search}`)
    const showMessage = renderControls({ expected: GATE.parkedAt })
    fireEvent.click(await screen.findByText('Approve'))
    await waitFor(() => expect(window.location.search).toBe(kept))
    expect(showMessage).toHaveBeenCalledWith(SENT, `/notes${kept}`)
  })

  it('waits for a current read before it exposes a cached request', async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    queryClient.setQueryData(['gate', GATE.run], GATE)
    getGate.mockResolvedValue({ ...GATE, parkedAt: '2026-08-30T09:14:02Z' })
    render(
      <QueryClientProvider client={queryClient}>
        <GateControls run={GATE.run} expected={GATE.parkedAt} />
      </QueryClientProvider>,
    )
    expect(screen.queryByText('Approve')).toBeNull()
    expect(await screen.findByText(/This question has changed/)).toBeTruthy()
    expect(screen.queryByText('Approve')).toBeNull()
  })

  it('keeps the same-round draft while a refresh fails and disables its actions', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    getGate.mockResolvedValue(GATE)
    render(
      <QueryClientProvider client={client}>
        <GateControls run={GATE.run} />
      </QueryClientProvider>,
    )
    await screen.findByText('Approve')
    fireEvent.change(screen.getByRole('textbox', { name: 'Your note' }), {
      target: { value: 'Keep the rollback step.' },
    })
    fireEvent.click(screen.getAllByRole('radio')[0]!)
    getGate.mockRejectedValue(new Error('Offline'))
    await act(() => client.invalidateQueries({ queryKey: ['gate', GATE.run] }))
    expect(await screen.findByText(/Your draft is retained/)).toBeTruthy()
    expect((screen.getByText('Approve') as HTMLButtonElement).disabled).toBe(true)
    getGate.mockResolvedValue(GATE)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() =>
      expect((screen.getByText('Approve') as HTMLButtonElement).disabled).toBe(false),
    )
    expect((screen.getByRole('textbox', { name: 'Your note' }) as HTMLTextAreaElement).value).toBe(
      'Keep the rollback step.',
    )
    expect((screen.getAllByRole('radio')[0] as HTMLInputElement).checked).toBe(true)
  })

  it('reads the gate until the workflow has taken the answer, and only then goes on', async () => {
    getGate.mockResolvedValue(GATE)
    let closeGate!: (error: ApiError) => void
    answerGate.mockImplementation(async (run, { parkedAt }) => {
      // The first read after the answer still finds the question.
      getGate.mockResolvedValueOnce(GATE).mockReturnValue(new Promise((_, reject) => {
        closeGate = reject
      }))
      return { run, parkedAt, result: 'answered', message: 'Answer sent for **Plan**.' }
    })
    const onAnswer = vi.fn()
    const showMessage = renderControls({ onAnswer })
    fireEvent.click(await screen.findByText('Approve'))
    await waitFor(() => expect(getGate).toHaveBeenCalledTimes(3))
    expect(showMessage).toHaveBeenCalledWith(SENT, '/')
    expect(screen.queryByText('Approve')).toBeNull()
    expect(onAnswer).not.toHaveBeenCalled()

    await act(async () => closeGate(CLOSED))
    await waitFor(() => expect(onAnswer).toHaveBeenCalled())
  })

  it('goes on at the first read that finds the gate closed, past the cached request and the retry', async () => {
    getGate.mockResolvedValue(GATE)
    mockAcceptedAnswer()
    const onAnswer = vi.fn()
    // The query defaults of AuthedApp.
    renderControls({ onAnswer, client: new QueryClient({ defaultOptions: { queries: { staleTime: 30_000, retry: 1 } } }) })
    fireEvent.click(await screen.findByText('Approve'))

    await waitFor(() => expect(onAnswer).toHaveBeenCalledOnce())
    // One read opens the controls, and one read after the answer finds the gate closed.
    expect(getGate).toHaveBeenCalledTimes(2)
  })

  it('reads the gate again after a lost read', async () => {
    getGate.mockResolvedValueOnce(GATE).mockRejectedValueOnce(new ApiError('Bad gateway', 502, null)).mockRejectedValue(CLOSED)
    answerGate.mockResolvedValue({
      run: GATE.run, parkedAt: GATE.parkedAt, result: 'answered', message: 'Answer sent for **Plan**.',
    })
    const onAnswer = vi.fn()
    renderControls({ onAnswer })
    fireEvent.click(await screen.findByText('Approve'))

    await waitFor(() => expect(onAnswer).toHaveBeenCalledOnce())
    expect(getGate).toHaveBeenCalledTimes(3)
  })

  it('keeps the question while its answer is on the way and a read finds the gate closed', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    getGate.mockResolvedValue(GATE)
    let reply!: () => void
    answerGate.mockImplementation(async (run, { parkedAt }) => {
      await new Promise<void>((resolve) => {
        reply = resolve
      })
      return { run, parkedAt, result: 'answered', message: 'Answer sent for **Plan**.' }
    })
    const onAnswer = vi.fn()
    const showMessage = renderControls({ onAnswer, client })
    fireEvent.click(await screen.findByText('Approve'))
    await waitFor(() => expect(answerGate).toHaveBeenCalled())

    getGate.mockRejectedValue(CLOSED)
    await act(() => client.invalidateQueries({ queryKey: ['gate'] }))
    expect(screen.queryByText('This question has an answer already')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
    expect((screen.getByText('Sending…') as HTMLButtonElement).disabled).toBe(true)

    await act(async () => reply())
    await waitFor(() => expect(onAnswer).toHaveBeenCalledOnce())
    expect(showMessage).toHaveBeenCalledWith(SENT, '/')
  })

  it('warns and reads the request again when someone answered the round first', async () => {
    getGate.mockResolvedValue(GATE)
    answerGate.mockResolvedValue({
      run: GATE.run, parkedAt: GATE.parkedAt, result: 'already_answered', message: 'This question has an answer already.',
    })
    const showMessage = renderControls()
    fireEvent.click(await screen.findByText('Approve'))

    await waitFor(() => expect(showMessage).toHaveBeenCalledWith({
      role: 'alert', text: 'This question has an answer already.',
    }, '/'))
    expect(screen.queryByRole('status')).toBeNull()
    await waitFor(() => expect(getGate).toHaveBeenCalledTimes(2))
    expect(screen.getByText('Approve')).toBeTruthy()
  })

  it.each([404, 409])('warns and reads the request again when the answer gets a %s', async (status) => {
    getGate.mockResolvedValue(GATE)
    answerGate.mockRejectedValue(new ApiError('Run run-6f0a is not parked on a gate.', status, null))
    const showMessage = renderControls()
    fireEvent.click(await screen.findByText('Approve'))

    await waitFor(() => expect(showMessage).toHaveBeenCalledWith({
      role: 'alert', text: 'This question has changed.',
    }, '/'))
    await waitFor(() => expect(getGate).toHaveBeenCalledTimes(2))
    expect(screen.queryByText(/is not parked/)).toBeNull()
  })

  it('says that a newer run replaced the run when that refuses the answer', async () => {
    getGate.mockResolvedValue(GATE)
    answerGate.mockRejectedValue(REPLACED)
    const showMessage = renderControls()
    fireEvent.click(await screen.findByText('Approve'))

    await waitFor(() => expect(showMessage).toHaveBeenCalledWith({ role: 'alert', text: 'A newer run replaced this run.' }, '/'))
  })

  it('shows the refusal of a request that is answered at its source', async () => {
    getGate.mockResolvedValue({ ...GATE, ask: { ...GATE.ask, presentation: 'external' } })
    answerGate.mockRejectedValue(
      new ApiError('The gate on run run-6f0a is answered on its source, not through here.', 409, null),
    )
    const showMessage = renderControls()
    fireEvent.click(await screen.findByText('Approve'))

    expect(await screen.findByText(/answered on its source/)).toBeTruthy()
    expect(showMessage).not.toHaveBeenCalled()
  })

  it('links a question to its source when the answer goes there', async () => {
    getGate.mockResolvedValue({ ...GATE, ask: { ...GATE.ask, presentation: 'external', url: 'https://example.com/pull/7' } })
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <PagesContext.Provider value={{ app: '', pages: [], operations: [], question: { onAnswer: vi.fn() } }}>
          <GateControls run={GATE.run} />
        </PagesContext.Provider>
      </QueryClientProvider>,
    )
    const source = await screen.findByRole('link', { name: 'Open' })
    expect(source.getAttribute('href')).toBe('https://example.com/pull/7')
    expect(screen.queryByText('Approve')).toBeNull()
  })

  it('keeps a sent answer when the next read reports the gate closed', async () => {
    getGate.mockResolvedValue(GATE)
    mockAcceptedAnswer()
    const onAnswer = vi.fn()
    renderControls({ onAnswer })
    fireEvent.click(await screen.findByText('Approve'))
    await waitFor(() => expect(onAnswer).toHaveBeenCalled())
    expect(screen.queryByText('This question has an answer already')).toBeNull()
    expect(screen.queryByText('Approve')).toBeNull()
  })

  it.each([404, 409])('removes a cached request when the server returns %s', async (status) => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    getGate.mockResolvedValue(GATE)
    render(
      <QueryClientProvider client={client}>
        <GateControls run={GATE.run} />
      </QueryClientProvider>,
    )
    await screen.findByText('Approve')
    getGate.mockRejectedValue(new ApiError('The gate is no longer open.', status, null))
    await act(() => client.invalidateQueries({ queryKey: ['gate', GATE.run] }))
    expect(await screen.findByText('This question has an answer already')).toBeTruthy()
    expect(screen.queryByText('Approve')).toBeNull()
    expect(screen.queryByText(/Your draft is retained/)).toBeNull()
  })
})

it('keeps the original question under a long message and names the answer', async () => {
  const label = 'Will you send this announcement? ' + 'Some context. '.repeat(12)
  getGate.mockResolvedValue({ ...GATE, workflow: 'Check the plan', gate: 'ask', ask: {
    presentation: 'in_app', label, questions: [{ id: '0', prompt: 'When should it go?', options: [] }],
    controls: [{ id: 'continue', label: 'Continue', note_required: false }], after: 'Nothing else follows.',
  } })
  renderControls()
  expect(await screen.findByRole('heading', { name: 'One question for you' })).toBeTruthy()
  expect(screen.getByText(label.trim())).toBeTruthy()
  expect(screen.getByRole('textbox', { name: 'When should it go?' })).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Send answer' }).getAttribute('aria-describedby')).toBe(screen.getByText('Sends your answer. Nothing else follows.').id)
})

it('offers the account link once, then confirmation and stop', async () => {
  getGate.mockResolvedValue({ ...GATE, gate: 'ask', workflow: 'Send it', ask: {
    presentation: 'in_app', sign_in: 'gmail', label: 'Connect your Gmail account', app_title: 'Mail',
    context: [{ block: 'link', url: '/connections', label: 'Gmail', page: '', subject: null, arguments: {} }],
    controls: [{ id: 'continue', label: 'Continue', note_required: false }, { id: 'stop', label: 'Stop', note_required: false }],
  } })
  renderControls()
  expect((await screen.findByRole('link', { name: 'Open my sign-ins' })).getAttribute('href')).toBe('/connections')
  expect(screen.getAllByRole('link')).toHaveLength(1)
  expect(screen.getByRole('button', { name: 'I have allowed it' })).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Stop the work' })).toBeTruthy()
})
