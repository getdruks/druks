import { useEffect, useMemo, useState } from 'react'

import { useSSE } from '../api/sse'
import type { TranscriptChunk } from '../api/types'
import { StreamTranscript } from './StreamTranscript'

const TRANSCRIPT_CHUNK_LIMIT = 256 * 1024

interface RunTranscriptProps {
  // Full URL of an agent call's transcript resource, e.g.
  // ``/api/transcripts/<callId>``. It serves the paginated chunk
  // directly and the live SSE at ``/stream``. Live tailing works the same way: the
  // SSE generator tails the on-disk log the worker tees to.
  basePath: string
  stream?: 'stdout' | 'stderr'
  isLive: boolean
}

/**
 * Shared transcript: progressively renders the paginated backfill, then — when
 * ``isLive`` — opens an SSE stream pinned at the trailing offset and appends
 * chunks until ``agent_call.finished``. Used by the agent-call and work-item
 * pages; the only difference is ``basePath``.
 */
export function RunTranscript({ basePath, stream = 'stdout', isLive }: RunTranscriptProps) {
  const transcriptKey = `${basePath}:${stream}`
  const [initial, setInitial] = useState<{
    key: string
    text: string
    nextOffset: number
    eof: boolean
  } | null>(null)
  // The first live read and each SSE chunk after it.
  const [streamed, setStreamed] = useState<{
    key: string
    offset: number
    nextOffset: number
    initialText: string
    text: string
    complete: boolean
  } | null>(null)

  useEffect(() => {
    let cancelled = false
    void (async () => {
      let offset = 0
      let text = ''
      let eof = false
      let ok: boolean
      do {
        const res = await fetch(
          `${basePath}?stream=${stream}&offset=${offset}&limit=${TRANSCRIPT_CHUNK_LIMIT}`,
          { headers: { Accept: 'application/json' } },
        )
        ok = res.ok
        if (ok) {
          const chunk = (await res.json()) as { text: string; nextOffset: number; eof: boolean }
          text += chunk.text
          offset = chunk.nextOffset
          eof = chunk.eof
        }
        if (cancelled) return
        // Publish after every chunk so a long backfill renders as it arrives,
        // and once more on a failed fetch so the view stops saying "loading".
        setInitial({ key: transcriptKey, text, nextOffset: offset, eof })
        if (isLive) {
          setStreamed({ key: transcriptKey, offset, nextOffset: offset, initialText: text, text, complete: false })
        }
      } while (ok && !isLive && !eof)
      // OpenCode prints only the final result. Its tool calls are in the session messages.
      if (!isLive && eof && stream === 'stdout' && text.startsWith('{"info":')) {
        const messages = await fetch(`${basePath}/files/messages.jsonl`)
        if (messages.ok) {
          const content = await messages.text()
          if (!cancelled) setInitial({ key: transcriptKey, text: text + '\n' + content, nextOffset: offset, eof })
        }
      }
    })()
    return () => {
      cancelled = true
    }
  }, [basePath, stream, isLive, transcriptKey])

  const live = streamed?.key === transcriptKey ? streamed : null

  // Gate ``enabled`` on ``!complete`` so useSSE closes the EventSource on
  // ``agent_call.finished`` — otherwise a native EventSource auto-reconnects to the
  // offset-pinned URL and replays the whole file every few seconds.
  useSSE(live ? `${basePath}/stream?stream=${stream}&offset=${live.offset}` : '', {
    enabled: isLive && !live?.complete,
    handlers: useMemo(
      () => ({
        'transcript.chunk': (payload) => {
          const chunk = payload as TranscriptChunk
          // Each new connection, for example after the tab was hidden, replays the
          // log from ``offset``. A chunk that starts at ``offset`` replaces the text
          // that an earlier connection showed.
          setStreamed((previous) => previous && {
            ...previous,
            nextOffset: chunk.nextOffset,
            text: (chunk.offset === previous.offset ? previous.initialText : previous.text) + chunk.text,
          })
        },
        'agent_call.finished': () => {
          setStreamed((previous) => previous && { ...previous, complete: true })
        },
      }),
      [],
    ),
  })

  if (!initial || initial.key !== transcriptKey) {
    return <pre className="run-pre mono dim">loading transcript…</pre>
  }

  // When the call ends, the streamed text stays until the final read has every byte of it.
  // The count is in bytes: a character that a live read cut in two is more characters there.
  const isStreamedShown = live !== null && (isLive || initial.nextOffset < live.nextOffset)

  return (
    <StreamTranscript
      // A character that a live read cut in two differs in the final text, so that text
      // does not extend the streamed one and needs a new parse.
      key={isStreamedShown || !live || initial.text.startsWith(live.text) ? 'streamed' : 'final'}
      text={isStreamedShown ? live.text : initial.text}
      complete={isStreamedShown ? live.complete : initial.eof}
      isLive={isLive && !live?.complete}
    />
  )
}
