import type { ReactNode } from 'react'
import type { UseQueryResult } from '@tanstack/react-query'

import { Button } from './Control'
import { EmptyState } from './EmptyState'

/**
 * queryGate — returns an EmptyState while a useQuery has no data, otherwise
 * null. A read that fails with no data offers "Try again", which reads again.
 * A query that has data keeps the page when a later read fails. Call it at the
 * top of a page render and short-circuit:
 *
 *     const gate = queryGate(query, { loadingMsg: 'loading watch',
 *                                     errorMsg: 'could not load watch' })
 *     if (gate) return <Page ...>{gate}</Page>
 *     const data = query.data!
 *     ...
 */
interface QueryGateOpts {
  loadingMsg?: string
  errorMsg?: string
  errorSub?: string
}

export function queryGate<T>(
  query: UseQueryResult<T>,
  opts: QueryGateOpts = {},
): ReactNode | null {
  if (query.data !== undefined) return null
  if (query.isLoading) return <EmptyState glyph="…" msg={opts.loadingMsg ?? 'loading'} />
  return (
    <EmptyState
      glyph="!"
      msg={opts.errorMsg ?? 'could not load'}
      sub={opts.errorSub}
      action={<Button onClick={() => void query.refetch()}>Try again</Button>}
    />
  )
}
