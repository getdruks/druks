import { act, cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { useSSE } from '../api/sse'
import { RunTranscript } from './RunTranscript'

vi.mock('../api/sse', () => ({
  useSSE: vi.fn(),
}))

const useSSEMock = vi.mocked(useSSE)

function chunkResponse(text: string, nextOffset: number, eof: boolean): Response {
  return new Response(JSON.stringify({ text, nextOffset, eof }), { status: 200 })
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((resolvePromise) => {
    resolve = resolvePromise
  })
  return { promise, resolve }
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('RunTranscript', () => {
  it('shows the screenshot from the OpenCode session beside the final result', async () => {
    const screenshot = '/api/files/019b2011-c378-7211-afcc-9401b3ca3220'
    const tool = {
      type: 'tool', name: 'browser_browser_evaluate',
      state: { status: 'completed', content: [{ type: 'text', text: JSON.stringify({ screenshot }) }] },
    }
    const message = { type: 'assistant', time: { created: 1 }, content: [tool] }
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(chunkResponse('{"info":{"cost":1}}\n', 20, true))
      .mockResolvedValueOnce(new Response(JSON.stringify(message)))
    vi.stubGlobal('fetch', fetchMock)
    render(<RunTranscript basePath="/api/transcripts/call" isLive={false} />)
    expect((await screen.findByAltText('Ran a script')).getAttribute('src')).toBe(screenshot)
    expect(fetchMock.mock.calls[1]![0]).toBe('/api/transcripts/call/files/messages.jsonl')
  })

  it('renders each terminal transcript chunk as it arrives', async () => {
    const secondResponse = deferred<Response>()
    const fetchMock = vi
      .fn<(url: string, init?: RequestInit) => Promise<Response>>()
      .mockResolvedValueOnce(chunkResponse('first row\n', 10, false))
      .mockReturnValueOnce(secondResponse.promise)
    vi.stubGlobal('fetch', fetchMock)

    render(<RunTranscript basePath="/api/apps/software_factory/transcripts/call-1" isLive={false} />)

    expect(await screen.findByText('first row')).toBeTruthy()
    expect(fetchMock).toHaveBeenCalledTimes(2)

    await act(async () => {
      secondResponse.resolve(chunkResponse('second row\n', 21, true))
      await secondResponse.promise
    })

    expect(screen.getByText('first row')).toBeTruthy()
    expect(await screen.findByText('second row')).toBeTruthy()
  })

  it('hands a live transcript from the first chunk to SSE until finished', async () => {
    const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(
      async () => chunkResponse('initial row\n', 12, false),
    )
    vi.stubGlobal('fetch', fetchMock)

    render(<RunTranscript basePath="/api/apps/software_factory/transcripts/call-2" isLive />)

    expect(await screen.findByText('initial row')).toBeTruthy()
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/apps/software_factory/transcripts/call-2?stream=stdout&offset=0&limit=262144',
      { headers: { Accept: 'application/json' } },
    )
    expect(useSSEMock).toHaveBeenLastCalledWith(
      '/api/apps/software_factory/transcripts/call-2/stream?stream=stdout&offset=12',
      expect.objectContaining({ enabled: true }),
    )

    act(() => {
      const handlers = useSSEMock.mock.calls.at(-1)?.[1].handlers
      handlers?.['transcript.chunk']?.({ offset: 12, text: 'streamed row\n' })
    })
    expect(await screen.findByText('streamed row')).toBeTruthy()

    // A reopened stream replays from the pinned offset and replaces the rows it streamed.
    act(() => {
      const handlers = useSSEMock.mock.calls.at(-1)?.[1].handlers
      handlers?.['transcript.chunk']?.({ offset: 12, text: 'streamed row\nlater row\n' })
    })
    expect(await screen.findByText('later row')).toBeTruthy()
    expect(screen.getAllByText('streamed row')).toHaveLength(1)

    act(() => {
      const handlers = useSSEMock.mock.calls.at(-1)?.[1].handlers
      handlers?.['agent_call.finished']?.({})
    })
    expect(useSSEMock).toHaveBeenLastCalledWith(
      '/api/apps/software_factory/transcripts/call-2/stream?stream=stdout&offset=12',
      expect.objectContaining({ enabled: false }),
    )
  })

  it('keeps the streamed rows when the call ends until the final read has them', async () => {
    const finalResponse = deferred<Response>()
    const fetchMock = vi
      .fn<(url: string, init?: RequestInit) => Promise<Response>>()
      .mockResolvedValueOnce(chunkResponse('initial row\n', 12, false))
      .mockReturnValueOnce(finalResponse.promise)
    vi.stubGlobal('fetch', fetchMock)

    const { container, rerender } = render(
      <RunTranscript basePath="/api/apps/software_factory/transcripts/call-3" isLive />,
    )
    expect(await screen.findByText('initial row')).toBeTruthy()
    act(() => {
      const handlers = useSSEMock.mock.calls.at(-1)?.[1].handlers
      handlers?.['transcript.chunk']?.({ offset: 12, nextOffset: 25, text: 'streamed row\n' })
    })
    expect(await screen.findByText('streamed row')).toBeTruthy()
    const transcript = container.querySelector('.stream-transcript')

    rerender(<RunTranscript basePath="/api/apps/software_factory/transcripts/call-3" isLive={false} />)

    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(screen.getByText('streamed row')).toBeTruthy()

    await act(async () => {
      finalResponse.resolve(chunkResponse('initial row\nstreamed row\nfinal row\n', 35, true))
      await finalResponse.promise
    })

    expect(await screen.findByText('final row')).toBeTruthy()
    expect(screen.getAllByText('streamed row')).toHaveLength(1)
    expect(container.querySelector('.stream-transcript')).toBe(transcript)
  })

  it('shows each final row in full when a live read cut a character in two', async () => {
    const fetchMock = vi
      .fn<(url: string, init?: RequestInit) => Promise<Response>>()
      .mockResolvedValueOnce(chunkResponse('initial row\n', 12, false))
      .mockResolvedValueOnce(chunkResponse('initial row\ncafé\n', 18, true))
    vi.stubGlobal('fetch', fetchMock)

    const { rerender } = render(
      <RunTranscript basePath="/api/apps/software_factory/transcripts/call-4" isLive />,
    )
    await screen.findByText('initial row')
    act(() => {
      const handlers = useSSEMock.mock.calls.at(-1)?.[1].handlers
      handlers?.['transcript.chunk']?.({ offset: 12, nextOffset: 16, text: 'caf\uFFFD' })
      handlers?.['transcript.chunk']?.({ offset: 16, nextOffset: 18, text: '\uFFFD\n' })
    })
    expect(await screen.findByText('caf\uFFFD\uFFFD')).toBeTruthy()

    rerender(<RunTranscript basePath="/api/apps/software_factory/transcripts/call-4" isLive={false} />)

    expect(await screen.findByText('café')).toBeTruthy()
    expect(screen.queryByText('caf\uFFFD\uFFFD')).toBeNull()
  })
})
