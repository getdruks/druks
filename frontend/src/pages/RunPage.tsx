import { useMutation, useQuery } from '@tanstack/react-query'
import { LockKeyhole, SearchX } from 'lucide-react'
import { Fragment, useEffect, useState, type ReactNode } from 'react'
import { Link, useLocation } from 'wouter'

import { api, ApiError, subjectApi } from '../api/client'
import type { AgentCallSummary, ArtifactDescriptor, RunDetail, RunStep, WorkflowStart } from '../api/types'
import { appHome, appLabel, getAppUI } from '../apps/registry'
import { Markdown } from '../components/Markdown'
import { Page } from '../components/Page'
import { queryGate } from '../components/QueryGate'
import { ContinueRun } from '../components/RunControls'
import { RunTranscript } from '../components/RunTranscript'
import { WatchBrowser } from '../components/WatchBrowser'
import { AppPagesProvider } from '../druksui/AppPage'
import { FactEntry } from '../druksui/DataBlocks'
import { Busy, GateControls, WorkflowFailure } from '../druksui/GateControls'
import { Status } from '../druksui/RunBlocks'
import { useFormatters } from '../lib/preferences'
import { money, pageDuration, pageTime, taskWords } from '../lib/format'
import { finishedWord, isActiveRun } from '../lib/states'
import { changeInputs, connectPath, editPath, LOOKS, STEP_LOOKS, workflowLabel } from '../lib/workflows'
import '../workflows.css'

// A run opens on its work item's page when its app has one; any other run renders here.
export function RunPage({ id, username, isAdmin }: { id: string; username: string; isAdmin?: boolean }) {
  const [, navigate] = useLocation()
  const query = useQuery({
    queryKey: ['run', id],
    queryFn: () => api.getRun(id),
    retry: false,
    refetchInterval: ({ state }) => (state.data && isActiveRun(state.data.run) ? 2_000 : false),
  })
  const data = query.data
  const subjectPath = data?.subject && data.run.app
    ? getAppUI(data.run.app)?.subjectPath?.(data.subject, { run: data.run.id })
    : undefined
  useEffect(() => {
    if (subjectPath) navigate(subjectPath, { replace: true })
  }, [subjectPath, navigate])

  if (query.error instanceof ApiError && [403, 404].includes(query.error.status))
    return <Page inset className="dui-page"><Unavailable denied={query.error.status === 403} /></Page>
  const gate = queryGate(query, { loadingMsg: 'Loading', errorMsg: 'This page did not load', errorSub: 'Druks could not read it. Try again.' })
  if (gate || subjectPath || !data) return <Page inset>{gate}</Page>
  return <RunBody detail={data} username={username} isAdmin={isAdmin} refresh={() => void query.refetch()} />
}

/** What a finished run gave, under the heading of the run: its steps, the text answers
 * of the steps, and its documents. */
export function RunResults({ detail }: { detail: RunDetail }) {
  const { steps, texts, documents } = detail
  return <>
    {steps.length > 0 && <section className="dui-section" aria-label="Progress">
      <h3 className="dui-section-title">Progress <span className="dui-count">{steps.length}</span></h3>
      <ol className="wf-progress">{steps.map(step => <Step key={step.name} step={step} detail={detail} />)}</ol>
    </section>}
    {Object.entries(texts).map(([name, text]) => <Result key={name} name={name} title={nameOf(detail, name)} nested>
      <Markdown source={text} />
    </Result>)}
    {documents.map(document => <Document key={document.id} document={document} nested />)}
  </>
}

export function Unavailable({ denied, workflow }: { denied: boolean; workflow?: boolean }) {
  const Icon = denied ? LockKeyhole : SearchX
  return <div className="dui-empty" role="alert">
    <Icon className="dui-empty-mark" aria-hidden />
    <h1 className="dui-empty-title">{denied ? 'Only an admin can open this page.' : workflow ? 'This workflow is not here' : 'This work is not here'}</h1>
    {!denied && <p className="dui-empty-desc">It may have been removed.</p>}
    <Link className="druks-button" href="/workflows">Go to workflows</Link>
  </div>
}

function RunBody({ detail, username, isAdmin, refresh }: { detail: RunDetail; username: string; isAdmin?: boolean; refresh: () => void }) {
  const { timezone } = useFormatters()
  const [, navigate] = useLocation()
  const { run, steps, texts, documents, cost } = detail
  const { state, createdAt, updatedAt, app } = run
  const task = taskWords(run)
  const label = app ? run.label : workflowLabel(run.kind)
  const workflow = '/workflows/' + run.kind
  const another = useMutation({
    mutationFn: async () => {
      const current = await api.readWorkflow(run.kind)
      const form = current.start?.blocks.find(block => block.block === 'form')
      const operation = current.operations.find(one => one.id === form?.action.operation)
      if (!form || !operation || form.fields.length) return
      return await api.callOperation(operation.method, operation.path, form.action.arguments) as WorkflowStart
    },
    onSuccess: started => navigate(started ? '/runs/' + started.id : workflow + '?start=1'),
  })
  const question = state === 'parked' && run.inputRequest
  // Observe the card's read so that the heading and answer controls have one audience.
  const gate = useQuery({ queryKey: ['gate', run.id], queryFn: () => api.getGate(run.id), enabled: false })
  const stopped = ['failed', 'cancelled', 'orphaned'].includes(state)
  const author = detail.startedBy === 'schedule' ? 'the timetable' : detail.startedBy ? 'a ' + detail.startedBy :
    username === run.accountUsername ? 'you' : run.accountUsername.split('@')[0]
  const duration = !isActiveRun(run) && createdAt && updatedAt && pageDuration((Date.parse(updatedAt) - Date.parse(createdAt)) / 1000)
  const visible = new Set(question ? (gate.data?.ask ?? question).fields?.filter(field => !field.missing).map(field => field.name) : [])
  const inputs = givenInputs(detail).filter(([name]) => !visible.has(name))
  const missing = Object.entries(detail.inputs ?? {}).filter(([name, value]) => !visible.has(name) && isEmpty(value)).map(([name]) => nameOf(detail, name))
  const results = Object.entries(texts).filter(([name]) => !visible.has(name))
  const hasResults = results.length + documents.length > 0
  const inline = !question && state !== 'finished' && !missing.length && inputs.length <= 3 &&
    inputs.every(([, value]) => oneLine(value, timezone))
  const values = inline && <RunInputs detail={detail} />
  const failed = steps.find(step => step.state === 'failed')
  const working = steps.findIndex(step => step.state === 'running')
  const change = changeInputs(detail, failed?.name)
  const file = useQuery({
    queryKey: ['page', '', 'workflow', run.kind], queryFn: () => api.readWorkflow(run.kind),
    enabled: !app && state === 'failed' && !detail.retried,
  }).data
  const reconnect = state === 'failed' && !app && file?.runs[0]?.id === run.id && file.reconnect
  const edit = state === 'failed' && !app && isAdmin && file?.problems.length && file.file
  const first = reconnect ? 'connect' : edit ? 'edit' : change.length && detail.canStart ? 'change' : undefined
  const button = change.length === 1 ? 'Change ' + nameOf(detail, change[0]!) + ' and start again' : ''
  const unmapped = run.agentCalls.filter(call => !steps.some(step => step.agentCalls.includes(call.id)))
  const after = state !== 'finished' && !question && !stopped
  const progress = <>
    {steps.length > 0 && <section className="dui-section" aria-label="Progress">
      <h2 className="dui-section-title">Progress <span className="dui-count">{steps.length}</span></h2>
      <ol className="wf-progress">{steps.map(step => <Step key={step.name} step={step} detail={detail} />)}</ol>
    </section>}
    {unmapped.map(call => <StepCall key={call.id} call={call} />)}
  </>
  const details = !inline && inputs.length + missing.length > 0 && <section className="dui-section" aria-label="Details">
    <h2 className="dui-section-title">Details</h2>
    {inputs.length > 0 && <dl className="dui-fact-list">{inputs.map(([name, value]) =>
      <Value key={name} label={nameOf(detail, name)} value={value} />)}</dl>}
    {missing.length > 0 && <p className="dui-missing">Not filled in: {new Intl.ListFormat('en-GB').format(missing)}</p>}
  </section>
  const output = <>
    {stopped && hasResults && <h2 className="dui-section-title">Written before it stopped</h2>}
    {results.map(([name, text]) => <Result key={name} name={name} title={nameOf(detail, name)} nested={stopped}>
      <Markdown source={text} />
    </Result>)}
    {documents.map(document => <Document key={document.id} document={document} nested={stopped} />)}
  </>
  const halves = (stopped || after) && hasResults
  const columns = hasResults || Boolean(question)
  const needsYou = question && gate.data && !gate.data.waitingFor
  return <Page inset className="dui-page">
    <nav className="dui-parent" aria-label="Breadcrumb">
      {app ? <Link href={appHome(app)}>{appLabel(app)}</Link> :
        <><Link href="/workflows">Workflows</Link> / <Link href={workflow}>{label}</Link></>}
    </nav>
    <header className="dui-page-head">
      <div className="dui-page-head-copy">
        <div className="dui-title-row">
          <h1 className="dui-title">{label}</h1>
          {state === 'finished' && <Status status={{ label: 'Finished', tone: 'success' }} />}
          {needsYou && <Status status={{ label: 'Needs you', tone: 'warning' }} />}
        </div>
        <p className="dui-description">
          {createdAt ? <>Started {pageTime(createdAt, timezone, true)} by {author}</> : <>Ended {pageTime(updatedAt, timezone, true)}</>}
          {duration && ' · took ' + duration}{cost != null && ' · ' + money(cost)}
        </p>
        {detail.approved != null && !Object.keys(detail.answers ?? {}).length && <p className="dui-description">{finishedWord(detail.approved)}</p>}
        {task && <p className="run-task">{task}</p>}
      </div>
      <div className="dui-page-actions">
        {run.agentCalls.map(call => call.status === 'running' && <WatchBrowser key={call.id} agentCallId={call.id} />)}
        {detail.canStart && state === 'finished' && <button className="druks-button"
          disabled={another.isPending} onClick={() => void another.mutate()}>{another.isPending ? 'Starting…' : 'Start another'}</button>}
        {state === 'parked' && detail.canContinue && <ContinueRun runId={run.id} onContinued={id => navigate('/runs/' + id)} />}
      </div>
    </header>
    {another.isError && <p className="dui-field-error" role="alert">{another.error.message}</p>}
    <div className={'wf-layout' + (halves ? ' wf-halves' : !columns ? ' wf-narrow' : '')}>
      <div className="wf-main">
        {question && <AppPagesProvider app={app}>
          <GateControls run={run.id} onAnswer={refresh} />
        </AppPagesProvider>}
        {stopped && <WorkflowFailure own step={failed?.name} retried={detail.retried} first={first}
          status={{ state, label, run: run.id, canRetry: detail.canRetry ?? state === 'failed', failure: run.failure || failed?.error, finishedAt: updatedAt }}
          canContinue={detail.canContinue} onRetried={id => navigate('/runs/' + id)} inputs={values}
          change={reconnect ? <a className="druks-button druks-button--primary" href={connectPath(reconnect.slug, run.kind)}>Connect {reconnect.title}</a> :
            edit ? <Link className="druks-button druks-button--primary" href={editPath(edit)}>Edit file</Link> :
            detail.canStart && inputs.length + missing.length > 0 &&
            <Link className={'druks-button' + (first ? ' druks-button--primary' : '')} href={workflow + '?start=' + encodeURIComponent(run.id)}>
              {button && button.length <= 30 ? button : 'Change and start again'}
            </Link>} />}
        {after && <Busy label={label} run={run.id} phase={state === 'scheduled' ? state : detail.phase}
          until={detail.phaseEndsAt} step={working < 0 ? undefined : 'Step ' + (working + 1) + ' of ' + steps.length + ': ' + workflowLabel(steps[working]!.name)}>
          {values}
        </Busy>}
        {halves || !columns ? progress : <div className="wf-results">{output}</div>}
        {!columns && details}
      </div>
      {columns && <div className="wf-side">
        {halves ? output : progress}
        {details}
      </div>}
    </div>
  </Page>
}

function nameOf(detail: RunDetail, name: string) {
  return detail.labels?.[name] || workflowLabel(name)
}

function isEmpty(value: unknown) {
  return value == null || value === '' || (Array.isArray(value) && !value.length)
}

function choice(detail: RunDetail, key: string, value: unknown): unknown {
  const options = detail.choices?.[key]
  if (!options) return value
  const label = (item: unknown) => typeof item === 'string' && Object.hasOwn(options, item) ? options[item] : item
  return Array.isArray(value) ? value.map(label) : label(value)
}

function givenInputs(detail: RunDetail) {
  return Object.entries(detail.inputs ?? {}).filter(([, value]) => !isEmpty(value))
    .map(([key, value]) => [key, choice(detail, key, value)] as const)
}

function oneLine(value: unknown, timezone: string) {
  const text = wordsOf(value, timezone)
  return text.length <= 80 && !text.includes('\n')
}

export function RunInputs({ detail }: { detail: RunDetail }) {
  const { timezone } = useFormatters()
  const lines = givenInputs(detail).filter(([, value]) => oneLine(value, timezone)).slice(0, 3)
  return lines.length ? <p className="wf-inputs">{lines.map(([key, value]) =>
    nameOf(detail, key) + ': ' + wordsOf(value, timezone)).join(' · ')}</p> : null
}

function wordsOf(value: unknown, timezone: string): string {
  if (value == null || value === '') return 'Not set'
  if (typeof value === 'number') return String(value)
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  if (typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d/u.test(value) && !Number.isNaN(Date.parse(value))) return pageTime(value, timezone)
  if (typeof value === 'string') return value
  if (Array.isArray(value)) return value.map(item => wordsOf(item, timezone)).join(', ') || 'None'
  return Object.entries(value).map(([name, item]) => workflowLabel(name) + ': ' + wordsOf(item, timezone)).join('\n')
}

function Value({ label, value }: { label: string; value: unknown }) {
  const { timezone } = useFormatters()
  const text = wordsOf(value, timezone)
  if (value && typeof value === 'object' && !Array.isArray(value)) return <div className="dui-fact dui-fact-block">
    <dt><h3>{label}</h3></dt>
    <dd><dl className="dui-fact-list">{Object.entries(value).map(([name, item]) =>
      <Value key={name} label={workflowLabel(name)} value={item} />)}</dl></dd>
  </div>
  if (Array.isArray(value) && value[0] && typeof value[0] === 'object') {
    const keys = [...new Set(value.flatMap(item => Object.keys(item ?? {})))]
    return <div className="dui-fact dui-fact-block"><dt>{label}</dt>
      <dd className="wf-table"><table><thead><tr>{keys.map(key => <th key={key}>{workflowLabel(key)}</th>)}</tr></thead>
        <tbody>{value.map((item, index) => <tr key={index}>{keys.map(key =>
          <td key={key}>{wordsOf(item?.[key], timezone)}</td>)}</tr>)}</tbody>
      </table></dd>
    </div>
  }
  if (Array.isArray(value) && text.includes('\n')) return <FactEntry label={label} text={text}>
    <ul>{value.map((item, i) => <li key={i}><Markdown source={wordsOf(item, timezone)} /></li>)}</ul>
  </FactEntry>
  if (text.includes('\n') || text.length > 300) return <div className="dui-fact dui-fact-block">
    <dt className="mcp-sr-only">{label}</dt><dd><details>
      <summary>Show {label}</summary><Markdown source={text} />
    </details></dd>
  </div>
  return <FactEntry label={label} text={text}>{text}</FactEntry>
}

function skipped(detail: RunDetail, step: RunStep) {
  const condition = detail.conditions?.[step.name]
  const match = condition?.match(/^\{\{\s*workflow\.(\w+)(?:\s*==\s*['"]([^'"]+)['"])?\s*\}\}$/)
  if (!match) return 'Not needed this time.'
  const input = nameOf(detail, match[1]!)
  if (match[2]) return 'Starts only when “' + input + '” is “' + choice(detail, match[1]!, match[2]) + '”.'
  return detail.inputs?.[match[1]!] === false ? 'Starts only when “' + input + '” is on. It was off.' : 'Not needed this time.'
}

function Step({ step, detail }: { step: RunStep; detail: RunDetail }) {
  const { timezone } = useFormatters()
  const [look, Icon, word] = STEP_LOOKS[step.state]
  const stopped = step.state === 'failed' || step.state === 'cancelled'
  const answers = step.tries.length > 1 ? step.tries : [step.gave]
  const values = answers.flatMap((answer, index) =>
    Object.entries(answer)
      .filter(([name, value]) => !(name in detail.texts && value === detail.texts[name]))
      .map(([name, value]) => ({ label: (answers.length > 1 ? 'Try ' + (index + 1) + ': ' : '') + nameOf(detail, name), value: choice(detail, name, value) })))
  const lines = values.reduce((n, { value }) => n + (value && typeof value === 'object' ? Object.keys(value).length : 1), 0)
  const facts = <dl className="dui-fact-list">{values.map(({ label, value }) =>
    <Value key={label} label={label} value={value} />)}</dl>
  const calls = detail.run.agentCalls.filter(call => step.agentCalls.includes(call.id))
  const results = Object.keys(step.gave).filter(name => name in detail.texts)
  const children = step.runs.map((started, index) => {
    const name = started.item == null ? 'Open' : wordsOf(started.item, timezone)
    return <li key={started.run ?? index}>
      {started.run ? <Link className="dui-link" href={'/runs/' + started.run}>{name}</Link> : <span>{name}</span>}
      {started.reason && <span className="wf-bad">Did not start: {started.reason}</span>}
      {started.state && <span className="dim">{LOOKS[started.state][2]}</span>}
    </li>
  })
  return <li>
    <span className={'wf-state wf-state--' + look}><Icon size={18} aria-hidden /></span>
    <div>
      <div className="wf-step-title"><strong>{workflowLabel(step.name)}</strong>
        <span className={detail.run.state === 'finished' && step.state === 'finished' ? 'mcp-sr-only' : 'dim'}>{stopped ? 'Stopped here' : word}</span>
      </div>
      {step.state === 'skipped' && <p>{skipped(detail, step)}</p>}
      {detail.answers?.[step.name]?.map(answer =>
        <div key={answer.time}>
          <p>{answer.label}</p>
          <dl className="dui-fact-list">{answer.items.map(([prompt, value], i) =>
            <Value key={i} label={prompt === answer.label ? 'Answer' : prompt} value={value} />)}</dl>
          {answer.note && <p>{answer.note}</p>}
          <p className="dim">{answer.action === 'request_changes' ? 'Changes requested' : answer.approval ?
            answer.action === 'stop' ? 'Rejected' : 'Approved' : answer.action === 'stop' ? 'Stopped' : answer.items.length ? 'Answered' : 'Confirmed'}
            {answer.username && ' by ' + answer.username.split('@')[0]}, {pageTime(answer.time, timezone, true)}</p>
        </div>)}
      {values.length > 0 && (lines > 6 ? <details>
        <summary>Show {new Intl.ListFormat('en-GB').format(values.map(({ label }) => label))}</summary>{facts}
      </details> : facts)}
      {!values.length && results.length > 0 && <p>Wrote the {results.map((name, i) =>
        <Fragment key={name}>{i > 0 && (i === results.length - 1 ? ' and ' : ', ')}
          <a className="dui-link" href={'#result-' + name}>{nameOf(detail, name)}</a></Fragment>)}.</p>}
      {!!children.length && <ul className="wf-children">{children.slice(0, 10)}</ul>}
      {children.length > 10 && <details><summary>Show all {children.length} items</summary><ul className="wf-children">{children.slice(10)}</ul></details>}
      {calls.map(call => <StepCall key={call.id} call={call} />)}
    </div>
  </li>
}

function StepCall({ call }: { call: AgentCallSummary }) {
  const { timezone } = useFormatters()
  const [open, setOpen] = useState(false)
  return <details onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>See what the agent did · {pageTime(call.startedAt, timezone, true)}</summary>
    {open && <RunTranscript basePath={subjectApi.transcriptBase(call.id)} isLive={call.status === 'running'} />}
  </details>
}

/** ``nested`` puts the title under a heading of its own part of the page. */
function Result({ name, title, nested, children }: { name: string; title: string; nested: boolean; children: ReactNode }) {
  const Heading = nested ? 'h3' : 'h2'
  return <section id={'result-' + name} className="dui-section" aria-label={title}>
    <Heading className="dui-section-title">{title}</Heading>
    {children}
  </section>
}

function Document({ document, nested }: { document: ArtifactDescriptor; nested: boolean }) {
  const query = useQuery({ queryKey: ['artifact', document.id], queryFn: () => api.artifact(document.id) })
  return <Result name={document.id} title={document.title} nested={nested}>
    {queryGate(query, { loadingMsg: 'Loading document', errorMsg: 'Could not load ' + document.title }) ??
      (document.kind === 'markdown' ? <Markdown source={query.data!.content} /> : <pre>{query.data!.content}</pre>)}
  </Result>
}
