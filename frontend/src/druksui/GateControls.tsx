import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronLeft, ChevronRight, RotateCw } from 'lucide-react'
import { useContext, useState } from 'react'
import { Link, useLocation } from 'wouter'

import { api, ApiError } from '../api/client'
import type { SubjectStatus } from '../api/types'
import { Button } from '../components/Control'
import { EmptyState } from '../components/EmptyState'
import { InAppReview } from '../components/RunControls'
import { refreshInbox, updatesQuery } from '../lib/inbox'
import { httpUrl, pageTime } from '../lib/format'
import { useFormatters } from '../lib/preferences'
import { type ActionMessage, ActionMessageContext } from '../lib/shell'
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
  const { app, isOnPage } = useContext(PagesContext)
  const { showMessage } = useContext(ActionMessageContext)
  const queryClient = useQueryClient()
  const { path, base } = useRawLocation()
  const [, navigate] = useLocation()
  const refresh = () => Promise.all([
    queryClient.invalidateQueries({ queryKey: ['page', app], type: 'active' }),
    queryClient.invalidateQueries({ queryKey: updatesQuery.queryKey }),
  ])
  const retry = useMutation({
    mutationFn: () => api.retryRun(run),
    async onSuccess({ run: startedRun, message }) {
      await refresh()
      const sent: ActionMessage = { role: 'status', text: message }
      // The person can have opened Edit or another page since the click.
      const query = new URLSearchParams(window.location.search)
      if (isOnPage && window.location.pathname === path && query.get('run') === run) {
        // The address named the failed run, so it names the run that takes its place.
        query.set('run', startedRun)
        query.delete('parkedAt')
        const address = `${path.slice(base.length)}?${query}`
        navigate(address + window.location.hash, { replace: true })
        showMessage(sent, address)
      } else {
        showMessage(sent)
      }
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
    <Button variant={primary ? 'primary' : 'secondary'} size={primary ? 'standard' : 'compact'} disabled={retry.isPending} onClick={() => retry.mutate()}>
      <RotateCw aria-hidden="true" />
      {label}
    </Button>
  )
}

/** Why a workflow stopped, and the button that starts a failed one again. */
export function StopReason({ status }: {
  status: Pick<SubjectStatus, 'run' | 'label' | 'state' | 'failure' | 'canRetry'>
}) {
  const { run, label, state, failure, canRetry } = status
  const { snapshot } = useContext(PagesContext)
  const stopped = state === 'cancelled' || state === 'orphaned'
  return (
    <>
      {(failure || !stopped) && <p>{failure || 'Something went wrong.'}</p>}
      {state === 'failed' && canRetry && (
        <RetryWorkflow run={run!} label={`${label} again`} primary={snapshot?.questionCount !== 1} />
      )}
    </>
  )
}

export function WorkflowFailure({ status }: { status: SubjectStatus }) {
  const { timezone } = useFormatters()
  const { label, state, finishedAt } = status
  const stopped = state === 'cancelled' || state === 'orphaned'
  return (
    <section className="dui-workflow-failure" data-stopped={stopped || undefined}>
      <header>
        <h2>{stopped ? label ? `“${label}” was stopped` : 'It was stopped' : label ? `${label} failed` : 'It did not finish'}</h2>
        {finishedAt && (
          <time dateTime={finishedAt}>{stopped && 'Stopped '}{pageTime(finishedAt, timezone, stopped)}</time>
        )}
      </header>
      <StopReason status={status} />
    </section>
  )
}

/** The operator's answer to a parked run. The answer echoes the gate's ``parkedAt``,
 * so the server rejects one for a round that has since changed. ``expected`` is the
 * round an owner link named; a different current round is shown, not answered.
 * A row in Needs you opens the next row only after Druks accepts the answer. */
export function GateControls({ run, expected, onAnswer, short }: { short?: boolean; run: string; expected?: string; onAnswer?: () => void }) {
  const { app, question: own } = useContext(PagesContext)
  const question = !short && own
  const { showMessage } = useContext(ActionMessageContext)
  const { timezone } = useFormatters()
  const queryClient = useQueryClient()
  const { path, search, base } = useRawLocation()
  const [, navigate] = useLocation()
  // The round whose answer is on its way to Druks, and the round that Druks has the answer of.
  const [sendingRound, setSendingRound] = useState<string | null>(null)
  const [answeredRound, setAnsweredRound] = useState<string | null>(null)
  const gateQuery = { queryKey: ['gate', run], queryFn: () => api.getGate(run) }
  const gate = useQuery({ ...gateQuery, retry: false, refetchOnMount: 'always' })

  // The read after an answer finds the run resumed and reports a closed gate.
  if (answeredRound && (!gate.data || gate.data.parkedAt === answeredRound)) return null
  if (!gate.isFetchedAfterMount || gate.isPending)
    return <EmptyState glyph="…" msg="Reading the input request…" />
  // The workflow can take an answer before the reply to the answer arrives. A read in that
  // moment finds the gate closed, and the question waits for the reply.
  const isSending = gate.data?.parkedAt === sendingRound
  let gateError = gate.error
  if (isSending && isGateClosedError(gateError)) gateError = null
  if (!gate.data || isGateClosedError(gateError)) {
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
      {gateError && (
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
        ask={question || short ? askWithoutLabel : ask}
        gate={gate.data.gate}
        disabled={Boolean(gateError)}
        send={async (answer) => {
          let response
          setSendingRound(parkedAt)
          // The address must not name a round that has an answer. A reload asks for it
          // again, and the page of the link calls it unavailable when the workflow goes on
          // before the reply arrives.
          if (expected && !short) {
            const query = new URLSearchParams(search)
            query.delete('parkedAt')
            navigate(`${path.slice(base.length)}?${query}`, { replace: true })
          }
          try {
            response = await api.answerGate(run, { parkedAt, ...answer })
          } catch (error) {
            // A request that is answered at its source also refuses with a 409, and
            // that refusal has its own text.
            if (!isGateClosedError(error) || ask.presentation !== 'in_app') throw error
          } finally {
            setSendingRound(null)
          }
          // The query of the address changed above, and the person can have opened Edit since.
          const address = path.slice(base.length) + window.location.search
          if (response?.result === 'answered') {
            setAnsweredRound(parkedAt)
            // A snapshot can remove these controls before the next page opens. The
            // message bar of the page keeps the message until then.
            showMessage({ role: 'status', text: response.message }, address)
            // The workflow takes the answer a moment after Druks accepts it. Until
            // then the dock and the pages still count the question. Each read asks Druks
            // once, past the cache, so the next page opens as soon as the gate closes.
            for (const wait of ANSWER_WAITS) {
              if (wait) await new Promise((resume) => setTimeout(resume, wait))
              try {
                const current = await queryClient.fetchQuery({ ...gateQuery, staleTime: 0, retry: false })
                if (current.parkedAt !== parkedAt) break
              } catch (error) {
                // A lost read does not say that the gate closed.
                if (isGateClosedError(error)) break
              }
            }
            if (question) {
              // A cached row or Overview can still list the question we just answered.
              queryClient.removeQueries({ queryKey: ['page', app], type: 'inactive' })
              await question.onAnswer(response.message)
            }
            onAnswer?.()
          } else {
            // Someone answered this round first, or the question closed.
            showMessage({ role: 'alert', text: response?.message ?? QUESTION_CHANGED }, address)
            void queryClient.invalidateQueries({ queryKey: ['page', app], type: 'active' })
            await queryClient.invalidateQueries({ queryKey: ['gate', run] })
          }
          refreshInbox(queryClient)
        }}
      />
    </>
  )
  if (!question) return review
  const asked = <time dateTime={parkedAt}>Asked {pageTime(parkedAt, timezone, true)}</time>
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
