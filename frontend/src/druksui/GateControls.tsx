import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronLeft, ChevronRight } from 'lucide-react'
import { useContext, useState } from 'react'
import { Link, useLocation } from 'wouter'

import { api, ApiError } from '../api/client'
import type { SubjectStatus } from '../api/types'
import { Button } from '../components/Control'
import { EmptyState } from '../components/EmptyState'
import { MessageText } from '../components/MessageBar'
import { RelTime } from '../components/RelTime'
import { InAppReview } from '../components/RunControls'
import { refreshInbox, updatesQuery } from '../lib/inbox'
import { calendarDaysSince, httpUrl } from '../lib/format'
import { useFormatters } from '../lib/preferences'
import { ActionMessageContext } from '../lib/shell'
import { useRawLocation } from '../lib/useRawLocation'
import { PagesContext } from './pages'
import './GateControls.css'

const QUESTION_CHANGED = 'This input request has changed.'
// The wait before each read of a gate whose answer Druks accepted. Six reads
// in three seconds, then the page goes on with what it has.
const ANSWER_WAITS = [0, 100, 200, 400, 800, 1500]
// With one of these, Druks refuses a start because someone started the workflow again first.
const STARTED_AGAIN_CODES = ['RUN_NOT_FAILED', 'RUN_NOT_LATEST', 'SUBJECT_BUSY']

function isGateClosedError(error: unknown) {
  return error instanceof ApiError && [404, 409].includes(error.status)
}

export function RetryWorkflow({ run, label, primary }: { run: string; label: string; primary: boolean }) {
  const { app } = useContext(PagesContext)
  const { showMessage } = useContext(ActionMessageContext)
  const queryClient = useQueryClient()
  const refresh = () => Promise.all([
    queryClient.invalidateQueries({ queryKey: ['page', app], type: 'active' }),
    queryClient.invalidateQueries({ queryKey: updatesQuery.queryKey }),
  ])
  const retry = useMutation({
    mutationFn: () => api.retryRun(run),
    async onSuccess({ message }) {
      await refresh()
      showMessage({ role: 'status', text: message })
    },
    async onError(error) {
      if (error instanceof ApiError && STARTED_AGAIN_CODES.includes(error.code)) {
        await refresh()
        showMessage({ role: 'alert', text: 'This workflow already started again.' })
      } else {
        showMessage({ role: 'alert', text: error.message })
      }
    },
  })
  return (
    <Button variant={primary ? 'primary' : 'secondary'} size="compact" disabled={retry.isPending} onClick={() => retry.mutate()}>
      {label}
    </Button>
  )
}

export function WorkflowFailure({ status }: { status: SubjectStatus }) {
  const { absTime } = useFormatters()
  const { label, state, failure, finishedAt, canRetry } = status
  const fallback = state === 'cancelled' ? 'Someone cancelled this workflow.' : 'Druks did not record a reason.'
  return (
    <section className="dui-workflow-failure">
      <header>
        <h2>{label} failed</h2>
        {finishedAt && (
          <time dateTime={finishedAt} title={absTime(finishedAt)}>
            <RelTime iso={finishedAt} isInWords />
          </time>
        )}
      </header>
      <p>{failure || fallback}</p>
      {canRetry && <RetryWorkflow run={status.run!} label={`${label} again`} primary />}
    </section>
  )
}

/** The operator's answer to a parked run. The answer echoes the gate's ``parkedAt``,
 * so the server rejects one for a round that has since changed. ``expected`` is the
 * round an owner link named; a different current round is shown, not answered.
 * A row in Needs you opens the next row only after Druks accepts the answer. */
export function GateControls({ run, expected, onAnswer }: { run: string; expected?: string; onAnswer?: () => void }) {
  const { app, question } = useContext(PagesContext)
  const { showMessage } = useContext(ActionMessageContext)
  const { timezone, absDay, clockTime } = useFormatters()
  const queryClient = useQueryClient()
  const { path, base } = useRawLocation()
  const [, navigate] = useLocation()
  // The round that Druks has the answer of, and what Druks said about the answer.
  const [answered, setAnswered] = useState<{ parkedAt: string; message: string } | null>(null)
  const gateQuery = { queryKey: ['gate', run], queryFn: () => api.getGate(run) }
  const gate = useQuery({ ...gateQuery, retry: false, refetchOnMount: 'always' })

  // The read after an answer finds the run resumed and reports a closed gate.
  if (answered && (!gate.data || gate.data.parkedAt === answered.parkedAt))
    return <p role="status"><MessageText text={answered.message} /></p>
  if (!gate.isFetchedAfterMount || gate.isPending)
    return <EmptyState glyph="…" msg="Reading the input request…" />
  if (!gate.data || isGateClosedError(gate.error)) {
    return (
      <div role="alert">
        <EmptyState glyph="·" msg="The input request is unavailable." />
        <button className="druks-button" onClick={() => void gate.refetch()}>
          Retry
        </button>
      </div>
    )
  }
  if (expected && gate.data.parkedAt !== expected.replace(/\+00:00$/, 'Z')) {
    return (
      <p role="alert">
        {QUESTION_CHANGED} Return to the Inbox to open the current request.
      </p>
    )
  }
  const { parkedAt, ask } = gate.data
  const { label, ...askWithoutLabel } = ask
  const source = httpUrl(ask.url)
  const review = question && ask.presentation === 'external' ? (
    source
      ? <a className="druks-button" href={source} target="_blank" rel="noreferrer">Open</a>
      : <p>The address for this question is unavailable.</p>
  ) : (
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
        // The card of a question shows the label as its title.
        ask={question ? askWithoutLabel : ask}
        gate={gate.data.gate}
        disabled={gate.isError}
        send={async (answer) => {
          let response
          try {
            response = await api.answerGate(run, { parkedAt, appChangedAt: ask.app_changed_at, ...answer })
          } catch (error) {
            // The question is still open, so the person reads the line and answers again.
            if (error instanceof ApiError && error.code === 'GATE_APP_CHANGED') {
              await queryClient.invalidateQueries({ queryKey: ['gate', run] })
              throw error
            }
            // A request that is answered at its source also refuses with a 409, and
            // that refusal has its own text.
            if (!isGateClosedError(error) || ask.presentation !== 'in_app') throw error
          }
          if (response?.result === 'answered') {
            setAnswered({ parkedAt, message: response.message })
            // The address must not name an answered round, because a reload asks for it again.
            // This reads the live address, because the person can be on another page by now.
            const query = new URLSearchParams(window.location.search)
            if (query.get('parkedAt') === expected) {
              query.delete('parkedAt')
              navigate(`${path.slice(base.length)}?${query}`, { replace: true })
            }
            // The workflow takes the answer a moment after Druks accepts it. Until
            // then the dock and the pages still count the question.
            for (const wait of ANSWER_WAITS) {
              if (wait) await new Promise((resume) => setTimeout(resume, wait))
              const current = await queryClient.fetchQuery(gateQuery).catch(() => undefined)
              if (current?.parkedAt !== parkedAt) break
            }
            if (question) {
              // A cached row or Overview can still list the question we just answered.
              queryClient.removeQueries({ queryKey: ['page', app], type: 'inactive' })
              await question.onAnswer(response.message)
            }
            onAnswer?.()
          } else {
            // Someone answered this round first, or the question closed.
            showMessage({ role: 'alert', text: response?.message ?? QUESTION_CHANGED })
            void queryClient.invalidateQueries({ queryKey: ['page', app], type: 'active' })
            await queryClient.invalidateQueries({ queryKey: ['gate', run] })
          }
          refreshInbox(queryClient)
        }}
      />
    </>
  )
  if (!question) return review
  const day = calendarDaysSince(new Date(parkedAt), timezone) === 0 ? 'today' : absDay(parkedAt)
  const asked = <time dateTime={parkedAt}>Asked {day} at {clockTime(parkedAt)}</time>
  return (
    <section className="dui-decision dui-question">
      <header>
        <h2>{label}</h2>
        {question.position ? (
          <nav aria-label="Questions">
            {question.position} of {question.total}
            <QuestionLink label="Previous" href={question.previous} />
            <QuestionLink label="Next" href={question.next} />
          </nav>
        ) : asked}
      </header>
      {review}
      {question.position && asked}
    </section>
  )
}

function QuestionLink({ label, href }: { label: 'Previous' | 'Next'; href?: string }) {
  const Icon = label === 'Previous' ? ChevronLeft : ChevronRight
  const className = 'druks-button druks-button--quiet druks-button--icon-only druks-button--compact'
  const icon = <Icon size={16} aria-hidden="true" />
  if (href) return <Link href={href} className={className} aria-label={label}>{icon}</Link>
  return <span role="link" aria-disabled="true" className={className} aria-label={label}>{icon}</span>
}
