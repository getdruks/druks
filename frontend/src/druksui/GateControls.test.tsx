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

function renderControls(expected?: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <GateControls run="run-6f0a" expected={expected} />
    </QueryClientProvider>,
  )
}

function renderWithMessages(showMessage: () => void) {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ActionMessageContext.Provider value={{ message: null, showMessage }}>
        <GateControls run={GATE.run} />
      </ActionMessageContext.Provider>
    </QueryClientProvider>,
  )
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

  it('says that the app changed since the question, and takes the answer that a person gives after', async () => {
    const appChangedAt = '2026-08-29T10:00:00Z'
    getGate.mockResolvedValueOnce(GATE)
    answerGate.mockRejectedValueOnce(
      new ApiError('The app changed since this question. Read it again, then answer.', 409, null, 'GATE_APP_CHANGED'),
    )
    renderControls()
    await waitFor(() => expect(screen.getByText('Approve')).toBeTruthy())
    getGate.mockResolvedValue({ ...GATE, ask: { ...GATE.ask, app_changed_at: appChangedAt } })
    fireEvent.click(screen.getAllByRole('radio')[0]!)
    fireEvent.click(screen.getByText('Approve'))

    await waitFor(() => expect(screen.getByRole('note').textContent).toBe('The app changed since this question.'))
    expect(screen.getByText(/Read it again, then answer/)).toBeTruthy()

    mockAcceptedAnswer()
    fireEvent.click(screen.getByText('Approve'))
    await waitFor(() => expect(answerGate).toHaveBeenLastCalledWith('run-6f0a', {
      parkedAt: GATE.parkedAt,
      appChangedAt,
      control: 'approve',
      answers: { scope: 'yes' },
      note: '',
    }))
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
    getGate.mockRejectedValue(new Error('Run run-6f0a is not parked'))
    renderControls()

    expect(await screen.findByText('The input request is unavailable.')).toBeTruthy()
    expect(screen.queryByText('Approve')).toBeNull()
    getGate.mockResolvedValue(GATE)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('Approve')).toBeTruthy()
  })

  it('rejects an owner link for a different request round', async () => {
    getGate.mockResolvedValue(GATE)
    renderControls('2026-08-29T09:14:02.000001Z')
    expect(await screen.findByText(/This input request has changed/)).toBeTruthy()
    expect(screen.queryByText('Approve')).toBeNull()
    expect(answerGate).not.toHaveBeenCalled()
  })

  it('drops an answered round from the address', async () => {
    getGate.mockResolvedValue(GATE)
    mockAcceptedAnswer()
    window.history.replaceState(null, '', `/?run=${GATE.run}&parkedAt=${GATE.parkedAt}`)
    renderControls(GATE.parkedAt)
    fireEvent.click(await screen.findByText('Approve'))
    await waitFor(() => expect(window.location.search).toBe(`?run=${GATE.run}`))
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
    expect(await screen.findByText(/This input request has changed/)).toBeTruthy()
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
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <GateControls run={GATE.run} onAnswer={onAnswer} />
      </QueryClientProvider>,
    )
    fireEvent.click(await screen.findByText('Approve'))
    expect((await screen.findByRole('status')).textContent).toBe('Answer sent for Plan.')
    expect(screen.queryByText('Approve')).toBeNull()
    await waitFor(() => expect(getGate).toHaveBeenCalledTimes(3))
    expect(onAnswer).not.toHaveBeenCalled()

    await act(async () => closeGate(CLOSED))
    await waitFor(() => expect(onAnswer).toHaveBeenCalled())
    expect(screen.getByRole('status').textContent).toBe('Answer sent for Plan.')
  })

  it('warns and reads the request again when someone answered the round first', async () => {
    getGate.mockResolvedValue(GATE)
    answerGate.mockResolvedValue({
      run: GATE.run, parkedAt: GATE.parkedAt, result: 'already_answered', message: 'This question has an answer already.',
    })
    const showMessage = vi.fn()
    renderWithMessages(showMessage)
    fireEvent.click(await screen.findByText('Approve'))

    await waitFor(() => expect(showMessage).toHaveBeenCalledWith({
      role: 'alert', text: 'This question has an answer already.',
    }))
    expect(screen.queryByRole('status')).toBeNull()
    await waitFor(() => expect(getGate).toHaveBeenCalledTimes(2))
    expect(screen.getByText('Approve')).toBeTruthy()
  })

  it.each([404, 409])('warns and reads the request again when the answer gets a %s', async (status) => {
    getGate.mockResolvedValue(GATE)
    answerGate.mockRejectedValue(new ApiError('Run run-6f0a is not parked on a gate.', status, null))
    const showMessage = vi.fn()
    renderWithMessages(showMessage)
    fireEvent.click(await screen.findByText('Approve'))

    await waitFor(() => expect(showMessage).toHaveBeenCalledWith({
      role: 'alert', text: 'This input request has changed.',
    }))
    await waitFor(() => expect(getGate).toHaveBeenCalledTimes(2))
    expect(screen.queryByText(/is not parked/)).toBeNull()
  })

  it('shows the refusal of a request that is answered at its source', async () => {
    getGate.mockResolvedValue({ ...GATE, ask: { ...GATE.ask, presentation: 'external' } })
    answerGate.mockRejectedValue(
      new ApiError('The gate on run run-6f0a is answered on its source, not through here.', 409, null),
    )
    const showMessage = vi.fn()
    renderWithMessages(showMessage)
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
    renderControls()
    fireEvent.click(await screen.findByText('Approve'))
    expect((await screen.findByRole('status')).textContent).toBe('Answer sent for Plan.')
    await waitFor(() => expect(getGate).toHaveBeenCalledTimes(2))
    expect(screen.queryByText('The input request is unavailable.')).toBeNull()
    expect(screen.getByRole('status').textContent).toBe('Answer sent for Plan.')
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
    expect(await screen.findByText('The input request is unavailable.')).toBeTruthy()
    expect(screen.queryByText('Approve')).toBeNull()
    expect(screen.queryByText(/Your draft is retained/)).toBeNull()
  })
})
