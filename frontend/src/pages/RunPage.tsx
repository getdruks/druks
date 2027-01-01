import { useQuery } from '@tanstack/react-query'
import { Fragment, useEffect, useState } from 'react'
import { Link, useLocation } from 'wouter'

import { api, ApiError, subjectApi } from '../api/client'
import type { AgentCallSummary, ArtifactDescriptor, RunDetail, RunStep } from '../api/types'
import { getAppUI } from '../apps/registry'
import { Markdown } from '../components/Markdown'
import { Page } from '../components/Page'
import { queryGate } from '../components/QueryGate'
import { RunTranscript } from '../components/RunTranscript'
import { StatusGlyph } from '../components/StatusGlyph'
import { useFormatters } from '../lib/preferences'
import { pageNumber, pageTime } from '../lib/format'
import { finishedWord, isActiveRun, questionWord } from '../lib/states'
import { LOOKS, STEP_LOOKS, workflowLabel } from '../lib/workflows'
import { RunBlock } from '../components/RunBlock'
import '../workflows.css'

// A run opens on its work item's page when its app has one; any other run renders here.
export function RunPage({ id, username }: { id: string; username: string }) {
  const [, navigate] = useLocation()
  const query = useQuery({
    queryKey: ['run', id],
    queryFn: () => api.getRun(id),
    retry: false,
    // A run with no work item has no live stream, so the page asks again while it is active.
    refetchInterval: ({ state }) => (state.data && isActiveRun(state.data.run) ? 2_000 : false),
  })
  const data = query.data
  const subjectPath = data?.subject && data.run.app
    ? getAppUI(data.run.app)?.subjectPath?.(data.subject, { run: data.run.id })
    : undefined
  useEffect(() => {
    if (subjectPath) navigate(subjectPath, { replace: true })
  }, [subjectPath, navigate])

  if (query.error instanceof ApiError && query.error.status === 404)
    return (
      <Page inset>
        <p role="alert">This work is not here. It may have been removed.</p>
      </Page>
    )
  const gate = queryGate(query, { loadingMsg: 'Loading', errorMsg: 'This page did not load', errorSub: 'Druks could not read it. Try again.' })
  if (gate || subjectPath || !data) return <Page inset>{gate}</Page>
  const { state, inputRequest } = data.run
  const approver = inputRequest?.approver
  const status = state === 'parked'
    ? questionWord(Boolean(inputRequest?.approves), approver !== username ? approver : null)
    : state === 'finished' ? finishedWord(data.approved) : LOOKS[state][2]
  return (
    <Page inset className="ins page-subject">
      <RunBlock
        run={data.run}
        pageStatus={status}
        newest
        selected={false}
        failureBelow={data.steps.some((step) => step.error)}
        callBelow={data.steps.some((step) => step.agentCalls.includes(data.run.agentCalls.at(-1)?.id ?? ''))}
        onRetried={(runId) => navigate(`/runs/${runId}`)}
      />
      <RunResults detail={data} />
    </Page>
  )
}

/** What a run gave: its steps, the text answers of the steps, and its documents. */
export function RunResults({ detail }: { detail: RunDetail }) {
  return (
    <>
      {detail.steps.length > 0 && (
        <section className="review-artifact" aria-label="Progress">
          <div className="review-artifact-title">Progress</div>
          <ol className="run-steps">
            {detail.steps.map((step) => <Step key={step.name} step={step} detail={detail} />)}
          </ol>
        </section>
      )}
      {Object.entries(detail.texts).map(([name, text]) => (
        <section className="review-artifact" aria-label={workflowLabel(name)} key={name}>
          <div className="review-artifact-title">{workflowLabel(name)}</div>
          <Markdown source={text} />
        </section>
      ))}
      {detail.documents.map((document) => <Document key={document.id} document={document} />)}
    </>
  )
}

/** The words of a value. A list of long texts, such as the answers of the runs that a step
 * started, keeps each text apart. */
function wordsOf(value: unknown, timezone: string): string {
  if (value == null || value === '') return 'Not set'
  if (typeof value === 'number') return pageNumber(value)
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  if (typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d/u.test(value) && !Number.isNaN(Date.parse(value))) return pageTime(value, timezone)
  if (typeof value === 'string') return value
  if (!Array.isArray(value)) return Object.entries(value).map(([name, item]) =>
    `${workflowLabel(name)}: ${wordsOf(item, timezone)}`).join('\n')
  const items = value.map((item) => wordsOf(item, timezone))
  return items.join(items.some((item) => item.includes('\n')) ? '\n\n---\n\n' : ', ')
}

/** A step of the run: its state, why it failed, what it gave, the runs that it started, and
 * the transcript of each of its agent calls. A text of the run shows in full below the
 * steps, so it does not show here. A try that gave another text shows it. Each other text
 * of more than one line opens under its label. */
function Step({ step, detail }: { step: RunStep; detail: RunDetail }) {
  const { timezone } = useFormatters()
  const [look, Icon, word] = STEP_LOOKS[step.state]
  // A step that repeats gave its values once for each try.
  const answers = step.tries.length > 1 ? step.tries : [step.gave]
  const values = answers.flatMap((answer, index) =>
    Object.entries(answer)
      .filter(([name, value]) => value != null && value !== detail.texts[name])
      .map(([name, value]): [string, string] =>
        [`${answers.length > 1 ? `Try ${index + 1}: ` : ''}${workflowLabel(name)}`, wordsOf(value, timezone)]))
  const lines = values.filter(([, line]) => !line.includes('\n'))
  const texts = values.filter(([, text]) => text.includes('\n'))
  const calls = detail.run.agentCalls.filter((call) => step.agentCalls.includes(call.id))
  return (
    <li>
      <span className={`wf-state wf-state--${look}`}><Icon size={16} aria-hidden /></span>
      <div>
        <strong>{workflowLabel(step.name)}</strong> <span className="dim">{word}</span>
        {step.error && <div className="ins-fail"><div className="ins-fail-body">{step.error}</div></div>}
        {lines.length > 0 && (
          <dl>
            {lines.map(([label, line]) => <Fragment key={label}><dt>{label}</dt><dd>{line}</dd></Fragment>)}
          </dl>
        )}
        {texts.map(([label, text]) => (
          <details key={label}><summary>{label}</summary><Markdown source={text} /></details>
        ))}
        {step.runs.length > 0 && (
          <ul>
            {step.runs.map((started, index) => {
              const name = started.item == null ? 'Open' : wordsOf(started.item, timezone)
              return (
                <li key={started.run ?? index}>
                  {started.state && <StatusGlyph state={started.state} />}
                  {started.run ? <Link className="ins-link" href={`/runs/${started.run}`}>{name}</Link> : <span>{name}</span>}
                  {started.reason && <span className="wf-bad">Did not start: {started.reason}</span>}
                  {started.state && <span className="dim">{LOOKS[started.state][2]}</span>}
                </li>
              )
            })}
          </ul>
        )}
        {calls.map((call) => <StepCall key={call.id} call={call} />)}
      </div>
    </li>
  )
}

function StepCall({ call }: { call: AgentCallSummary }) {
  const { timezone } = useFormatters()
  const [open, setOpen] = useState(false)
  return (
    <>
      <button
        type="button"
        className="ins-run-link subject-run-more druks-button druks-button--quiet druks-button--compact"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        {open ? '▾' : '▸'} transcript <span className="dim">{pageTime(call.startedAt, timezone, true)}</span>
      </button>
      {open && (
        <RunTranscript basePath={subjectApi.transcriptBase(call.id)} isLive={call.status === 'running'} />
      )}
    </>
  )
}

function Document({ document }: { document: ArtifactDescriptor }) {
  const query = useQuery({ queryKey: ['artifact', document.id], queryFn: () => api.artifact(document.id) })
  return (
    <section className="review-artifact" aria-label={document.title}>
      <div className="review-artifact-title">{document.title}</div>
      {queryGate(query, { loadingMsg: 'loading document', errorMsg: `could not load ${document.title}` }) ??
        (document.kind === 'markdown' ? <Markdown source={query.data!.content} /> : <pre>{query.data!.content}</pre>)}
    </section>
  )
}
