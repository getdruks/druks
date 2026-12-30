import { useQuery, useQueryClient } from '@tanstack/react-query'
import type { QueryKey } from '@tanstack/react-query'
import { useState } from 'react'

import { ApiError } from '../api/client'
import { useSSE } from '../api/sse'

const isMissing = (error: unknown) => error instanceof ApiError && error.status === 404

/**
 * Reads one row and follows its stream. Each snapshot of the stream replaces
 * the data of the query, and a stream error reads the row again.
 *
 * `isGone` says that the row does not exist: the read answered 404, or the
 * stream said `gone`. The stream then stays closed until the address names
 * another row.
 */
export function useSubject<T>(queryKey: QueryKey, read: () => Promise<T>, streamUrl: string) {
  const queryClient = useQueryClient()
  const query = useQuery({
    queryKey,
    queryFn: read,
    // A 404 is an answer, so the page does not ask again.
    retry: (failureCount, error) => failureCount < 1 && !isMissing(error),
    refetchOnReconnect: ({ state }) => !isMissing(state.error),
  })
  const [goneStreamUrl, setGoneStreamUrl] = useState<string>()
  const isGone = goneStreamUrl === streamUrl || isMissing(query.error)

  useSSE(streamUrl, {
    handlers: {
      snapshot: (payload) => {
        queryClient.setQueryData<T>(queryKey, payload as T)
        void queryClient.invalidateQueries({ queryKey: ['gate'] })
      },
      gone: () => setGoneStreamUrl(streamUrl),
    },
    onError: () => {
      queryClient.invalidateQueries({ queryKey }).catch(() => {})
    },
    enabled: !isGone,
  })

  return { query, isGone }
}
