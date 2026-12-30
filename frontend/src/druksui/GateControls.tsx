import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronLeft, ChevronRight, RotateCw } from 'lucide-react'
import { useContext, useState, type ReactNode } from 'react'
import { Link, useLocation } from 'wouter'

import { api, ApiError } from '../api/client'
import type { SubjectStatus } from '../api/types'
import { appLabel } from '../apps/registry'
import { phaseLine } from '../lib/phase'
import { workflowLabel } from '../lib/workflows'
import { Button } from '../components/Control'
import { EmptyState } from '../components/EmptyState'
import { ContinueRun, InAppReview, StopDialog } from '../components/RunControls'
import { refreshInbox, updatesQuery } from '../lib/inbox'
import { httpUrl, pageTime } from '../lib/format'
import { useFormatters } from '../lib/preferences'
import { type ActionMessage, ActionMessageContext } from '../lib/shell'
import { useRawLocation } from '../lib/useRawLocation'
import { PagesContext } from './pages'
import './GateControls.css'

const QUESTION_CHANGED = 'This question has changed.'
// Druks cancels a run that waits at a question when a newer run of its workflow replaces it.
// The refusal of that question has the code of each closed gate, so only this text names it.
const RUN_REPLACED = 'A newer run replaced this run.'
// The wait before each read of a gate whose answer Druks accepted. Six reads
// in three seconds, then the page goes on with what it has.
const ANSWER_WAITS = [0, 100, 200, 400, 800, 1500]
// With one of these, Druks refuses a start because someone started the workflow again first.
const STARTED_AGAIN_CODES = ['RUN_NOT_FAILED', 'RUN_NOT_LATEST', 'SUBJECT_BUSY']

function isGateClosedError(error: unknown) {
  return error instanceof ApiError && [404, 409].includes(error.status)
}

function isReplacedError(error: unknown) {
  return error instanceof ApiError && error.code === 'GATE_NOT_OPEN' && error.message === RUN_REPLACED
}

export function RetryWorkflow({ run, label, primary, onRetried }: { run: string; label: string; primary: boolean; onRetried?: (id: string) => void }) {
  const { app, cancelHref, isOnPage } = useContext(PagesContext)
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
      if (onRetried) return onRetried(startedRun)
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
  if (cancelHref) return <button type="button" className="druks-action-link" disabled={retry.isPending}
    onClick={() => retry.mutate()}>{label}</button>
  return (
    <Button variant={primary ? 'primary' : 'secondary'} size={primary ? 'standard' : 'compact'} disabled={retry.isPending} onClick={() => retry.mutate()}>
      <RotateCw aria-hidden="true" />
      {label}
    </Button>
  )
}

export function WorkflowFailure({ status, step, own, retried, canContinue, onRetried, children, change, first, inputs }: {
  status: Pick<SubjectStatus, 'label' | 'state' | 'run' | 'canRetry' | 'finishedAt'> & Pick<Partial<SubjectStatus>, 'failure' | 'reason'>
  step?: string; own?: boolean; retried?: string | null; onRetried?: (id: string) => void; children?: ReactNode
  /** The file of the run changed since the run started, and the run stopped. */
  canContinue?: boolean
  change?: ReactNode; first?: 'change' | 'connect' | 'edit'; inputs?: ReactNode
}) {
  const { timezone } = useFormatters()
  const { snapshot } = useContext(PagesContext)
  const { label, state, failure, finishedAt, canRetry } = status
  const stopped = state === 'cancelled' || state === 'orphaned'
  let title = label + ' failed'
  if (own || !label) title = 'It did not finish'
  if (step) title = 'Stopped at “' + workflowLabel(step) + '”'
  if (stopped) title = 'Stopped'
  let reason = failure?.trim()
  if (!reason && !stopped) reason = 'Druks did not record a reason.'
  if (status.reason === 'gate_timeout') reason = 'Nobody answered the question in time.'
  const when = finishedAt && <time dateTime={finishedAt}>{pageTime(finishedAt, timezone, stopped)}</time>
  const again = canRetry && !retried && <RetryWorkflow run={status.run!} onRetried={onRetried}
    label={own ? first === 'change' && change ? 'Try again unchanged' : 'Try again' : label + ' again'}
    primary={!first && snapshot?.questionCount !== 1} />
  return (
    <section className="dui-workflow-failure" data-stopped={stopped || undefined}>
      <header>
        <h2>{title}</h2>
        {when}
      </header>
      {reason && <p className="dui-failure-reason">{reason}</p>}
      {inputs}
      {retried ? <p>It has been started again. <Link className="dui-link" href={'/runs/' + retried}>Open the new one</Link></p> :
        <div className="dui-links">{first && change}{again}{!first && change}
          {canContinue && onRetried && <ContinueRun runId={status.run!} onContinued={onRetried} />}{children}</div>}
    </section>
  )
}

export function Busy({ run, label, step, phase, until, waits, children }: {
  run: string; label: string; step?: string; phase?: string | null; until?: string | null; children?: ReactNode
  /** The run waits for an answer to a question that the page shows in another place. */
  waits?: boolean
}) {
  const { cancelHref } = useContext(PagesContext)
  const [stop, setStop] = useState(false)
  const { timezone } = useFormatters()
  const queryClient = useQueryClient()
  const { showMessage } = useContext(ActionMessageContext)
  const sentence = phase === 'waiting_for_quota' && until ? 'Waiting for the usage limit of the plan, until ' + pageTime(until, timezone) + '.'
    : phase === 'queued_for_vm' ? 'Waiting for its turn.'
    : phase === 'sandbox_building' || phase === 'provisioning_vm' ? 'Getting ready.'
    : phase === 'scheduled' ? 'It starts after the one that is going on now.'
    : phaseLine(phase, until, timezone)
  return <section className="dui-busy">
    <div>
      <strong>“{label}” {waits ? 'waits for an answer.' : 'is working. This page updates by itself.'}</strong>
      {step && <p>{step}</p>}
      {sentence && <p>{sentence}</p>}
      {children}
    </div>
    <button className={cancelHref ? 'druks-action-link' : 'druks-button druks-button--danger'} onClick={() => setStop(true)}>Stop the work</button>
    {stop && <StopDialog label={label} reason onClose={() => setStop(false)} onStop={async text => {
      await api.cancelRun(run, text || 'cancelled by operator')
      setStop(false)
      showMessage({ role: 'status', text: 'Work stopped.' })
      await Promise.all(['run', 'page'].map(key => queryClient.invalidateQueries({ queryKey: [key] })))
      refreshInbox(queryClient)
    }} />}
  </section>
}

/** The operator's answer to a parked run. The answer echoes the gate's ``parkedAt``,
 * so the server rejects one for a round that has since changed. ``expected`` is the
 * round an owner link named; a different current round is shown, not answered.
 * A row in Needs you opens the next row only after Druks accepts the answer. */
export function GateControls({ run, expected, onAnswer, short, onWorkflow, pager }: {
  short?: ReactNode; run: string; expected?: string; onAnswer?: () => void
  onWorkflow?: boolean; pager?: ReactNode
}) {
  const { app, question: own, snapshot } = useContext(PagesContext)
  const question = !short && own
  const { showMessage } = useContext(ActionMessageContext)
  const { timezone } = useFormatters()
  const queryClient = useQueryClient()
  const { path, search, base } = useRawLocation()
  const [, navigate] = useLocation()
  // The round whose answer is on its way to Druks, and the round that Druks has the answer of.
  const [updated, setUpdated] = useState(false)
  const [sendingRound, setSendingRound] = useState<string | null>(null)
  const [answeredRound, setAnsweredRound] = useState<string | null>(null)
  const gateQuery = { queryKey: ['gate', run], queryFn: () => api.getGate(run) }
  const gate = useQuery({ ...gateQuery, retry: false, refetchOnMount: 'always' })

  // The read after an answer finds the run resumed and reports a closed gate.
  if (answeredRound && (!gate.data || gate.data.parkedAt === answeredRound)) return null
  if (!gate.isFetchedAfterMount || gate.isPending)
    return <EmptyState glyph="…" msg="Loading the question…" />
  // The workflow can take an answer before the reply to the answer arrives. A read in that
  // moment finds the gate closed, and the question waits for the reply.
  const isSending = gate.data?.parkedAt === sendingRound
  let gateError = gate.error
  if (isSending && isGateClosedError(gateError)) gateError = null
  if (!gate.data || isGateClosedError(gateError)) {
    let title = 'The question did not load'
    if (isGateClosedError(gateError)) title = 'This question has an answer already'
    if (isReplacedError(gateError)) title = RUN_REPLACED
    return <section className="dui-callout dui-callout-warning" role="alert">
      <h2 className="dui-callout-title">{title}</h2>
      <button className="druks-button" onClick={() => void gate.refetch()}>Try again</button>
    </section>
  }
  if (!updated && expected && gate.data.parkedAt !== expected.replace(/\+00:00$/, 'Z')) {
    return <section className="dui-callout dui-callout-warning" role="alert">
      <h2 className="dui-callout-title">{QUESTION_CHANGED}</h2>
      <button className="druks-button" onClick={() => setUpdated(true)}>Show the new question</button>
    </section>
  }
  const { parkedAt, ask, workflow, expiresAt, waitingFor } = gate.data
  const label = ask.label ?? ''
  const waiting = waitingFor?.split('@')[0]
  const long = label.length > 160
  const source = httpUrl(ask.url)
  const review = ask.presentation === 'external' && (source || question || !ask.controls?.length) && !waiting ? (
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
        workflow={workflow ?? ''}
        readOnly={Boolean(waiting)}
        ask={ask}
        gate={gate.data.gate}
        disabled={Boolean(gateError)}
        stopBrowser={ask.allows ? async () => {
          await api.cancelRun(run, 'cancelled by operator')
          setAnsweredRound(parkedAt)
          showMessage({ role: 'status', text: 'Work stopped.' })
          refreshInbox(queryClient)
          await queryClient.invalidateQueries({ queryKey: ['page'] })
          onAnswer?.()
        } : undefined}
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
          let refusal = QUESTION_CHANGED
          try {
            response = await api.answerGate(run, { parkedAt, ...answer })
          } catch (error) {
            // A request that is answered at its source also refuses with a 409, and
            // that refusal has its own text.
            if (!isGateClosedError(error) || ask.presentation !== 'in_app') throw error
            if (isReplacedError(error)) refusal = RUN_REPLACED
          } finally {
            setSendingRound(null)
          }
          // The query of the address changed above, and the person can have opened Edit since.
          const address = path.slice(base.length) + window.location.search
          if (response?.result === 'answered') {
            setAnsweredRound(parkedAt)
            // A snapshot can remove these controls before the next page opens. The
            // message bar of the page keeps the message until then.
            let message = response.message
            const failed = message.includes(' is not valid:')
            if (failed) message = 'The approval is not valid:' + message.split(' is not valid:')[1]
            if (gate.data?.gate === 'ask' && !failed) {
              if (answer.control === 'stop' && !ask.approves) message = 'Work stopped.'
              else if (answer.control === 'continue' && !ask.approves) message = 'Answer sent.'
              else if (!ask.singular && ask.step) message = answer.control === 'request_changes' ? 'Changes requested.' :
                answer.control === 'stop' ? 'Rejected.' : 'Approved.'
            }
            if (onWorkflow && pager) message += ' Another question is below.'
            showMessage({ role: failed ? 'alert' : 'status', text: message }, address)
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
            queryClient.removeQueries({ queryKey: ['page', app], type: 'inactive' })
            if (question) await question.onAnswer(message)
            onAnswer?.()
          } else {
            // Someone answered this round first, or the question closed.
            showMessage({ role: 'alert', text: response?.message ?? refusal }, address)
            void queryClient.invalidateQueries({ queryKey: ['page', app], type: 'active' })
            await queryClient.invalidateQueries({ queryKey: ['gate', run] })
          }
          refreshInbox(queryClient)
        }}
      />
    </>
  )
  if (waiting) return <section className="dui-decision dui-question" data-waiting>
    <header><h2>Waiting for {waiting}</h2></header>
    <p>{label}</p>
    {review}
    <p className="dim">Only {waiting}{!ask.approver && ' or an admin'} can answer.</p>
  </section>
  return (
    <section className={short ? 'dui-decision dui-question-short' : 'dui-decision dui-question'}>
      <header>
        <div className="dui-question-top">
          <span>
            <span className={short ? undefined : 'review-wide'}>
              {workflow && <>{workflow} · </>}{short && <>{short} · </>}{workflow || short ? 'asked' : 'Asked'}
            </span>
            {!short && <span className="review-phone">Asked</span>}{' '}
            <time dateTime={parkedAt}>{pageTime(parkedAt, timezone, true)}</time>
            {!short && expiresAt && <> · open until {pageTime(expiresAt, timezone, true).split(',')[0]}</>}
          </span>
          {pager}
          {question && question.position && (question.total ?? 0) > 1 && <nav aria-label="Questions">
            <span>{question.position} of {question.total}<span className="review-wide"> waiting in {appLabel(app)}</span></span>
            <QuestionLink label="Previous" href={question.previous} />
            <QuestionLink label="Next" href={question.next} />
          </nav>}
        </div>
        {label && <h2>{long ? 'One question for you' : label}</h2>}
        {long && <p>{label}</p>}
        {ask.sign_in && <p>“{workflow}” acts as you. It goes on when you allow {ask.app_title} to use your account.</p>}
        {ask.site && <p>It opens {ask.site} in a browser as you.</p>}
        {!short && !onWorkflow && ask.description && ask.description !== snapshot?.description && <p>{ask.description}</p>}
      </header>
      {review}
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
