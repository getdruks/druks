import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useContext, useState } from 'react'
import { useLocation } from 'wouter'

import { api, ApiError } from '../api/client'
import type { SubjectStatus } from '../api/types'
import { Button } from '../components/Control'
import { EmptyState } from '../components/EmptyState'
import { RelTime } from '../components/RelTime'
import { InAppReview } from '../components/RunControls'
import { refreshWaiting } from '../lib/dashboard'
import { useFormatters } from '../lib/preferences'
import { useRawLocation } from '../lib/useRawLocation'
import { ActionMessageContext, PagesContext } from './pages'
import './GateControls.css'

export function WorkflowFailure({ status }: { status: SubjectStatus }) {
  const { app } = useContext(PagesContext)
  const { showMessage } = useContext(ActionMessageContext)
  const { absTime } = useFormatters()
  const queryClient = useQueryClient()
  const retry = useMutation({
    mutationFn: () => api.retryRun(status.run!),
    async onSuccess({ message }) {
      await queryClient.invalidateQueries({ queryKey: ['page', app], type: 'active' })
      showMessage({ role: 'status', text: message })
    },
    onError(error) {
      showMessage({ role: 'alert', text: error.message })
    },
  })
  const { label, state, failure, finishedAt, canRetry } = status
  let reason = failure
  if (!reason) {
    if (state === 'cancelled') reason = 'Someone cancelled this workflow.'
    else reason = 'Druks did not record a reason.'
  }
  return (
    <section className="dui-workflow-failure">
      <header>
        <h2>{label} failed</h2>
        {finishedAt && (
          <time dateTime={finishedAt} title={absTime(finishedAt)}>
            <RelTime iso={finishedAt} inWords />
          </time>
        )}
      </header>
      <p>{reason}</p>
      {canRetry && (
        <Button variant="primary" size="compact" disabled={retry.isPending} onClick={() => retry.mutate()}>
          {label} again
        </Button>
      )}
    </section>
  )
}

/** The operator's answer to a parked run. The answer echoes the gate's ``parkedAt``,
 * so the server rejects one for a round that has since changed. ``expected`` is the
 * round an owner link named; a different current round is shown, not answered. */
export function GateControls({ run, expected, onAnswer }: { run: string; expected?: string; onAnswer?: () => void }) {
  const queryClient = useQueryClient()
  const { path, base } = useRawLocation()
  const [, navigate] = useLocation()
  const [answeredAt, setAnsweredAt] = useState<string | null>(null)
  const gate = useQuery({
    queryKey: ['gate', run],
    queryFn: () => api.getGate(run),
    retry: false,
    refetchOnMount: 'always',
  })

  // The read after an answer finds the run resumed and reports a closed gate.
  if (answeredAt && (!gate.data || gate.data.parkedAt === answeredAt))
    return <p role="status">Answer sent.</p>
  if (!gate.isFetchedAfterMount || gate.isPending)
    return <EmptyState glyph="…" msg="Reading the input request…" />
  if (!gate.data || (gate.error instanceof ApiError && [404, 409].includes(gate.error.status))) {
    return (
      <div role="alert">
        <EmptyState glyph="·" msg="The input request is unavailable." sub={gate.error?.message} />
        <button className="druks-button" onClick={() => void gate.refetch()}>
          Retry
        </button>
      </div>
    )
  }
  if (expected && gate.data.parkedAt !== expected.replace(/\+00:00$/, 'Z')) {
    return (
      <p role="alert">
        This input request has changed. Return to the Dashboard to open the current request.
      </p>
    )
  }
  const parkedAt = gate.data.parkedAt
  return (
    <>
      {gate.isError && (
        <p role="alert">
          Could not refresh this request. Your draft is retained.{' '}
          <button onClick={() => void gate.refetch()} className="druks-button">Retry</button>
        </p>
      )}
      <InAppReview
        // A run that parks again asks a new question, so the controls start over
        // rather than keeping the last round's answers and pending state.
        key={parkedAt}
        runId={run}
        ask={gate.data.ask}
        gate={gate.data.gate}
        disabled={gate.isError}
        send={async (answer) => {
          await api.answerGate(run, { parkedAt, ...answer })
          setAnsweredAt(parkedAt)
          // The address must not name an answered round, because a reload asks for it again.
          // This reads the live address, because the person can be on another page by now.
          const query = new URLSearchParams(window.location.search)
          if (query.get('parkedAt') === expected) {
            query.delete('parkedAt')
            navigate(`${path.slice(base.length)}?${query}`, { replace: true })
          }
          onAnswer?.()
          await queryClient.invalidateQueries({ queryKey: ['gate', run] })
          refreshWaiting(queryClient)
        }}
      />
    </>
  )
}
