import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronLeft, ChevronRight, Ellipsis, LoaderCircle, Pencil, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Link, useLocation } from 'wouter'

import { api, ApiError } from '../api/client'
import type { Account, Block, Field, WorkflowDetail, WorkflowRun, WorkflowStart } from '../api/types'
import { Button } from '../components/Control'
import { Menu } from '../components/Menu'
import { Fields } from '../druksui/Fields'
import { listInputs, startingValue } from '../druksui/fieldValues'
import { useAction, useFieldState } from '../druksui/Form'
import { Page } from '../components/Page'
import { StepList } from '../components/WorkflowParts'
import { connectionIdentity, servicePath, toggleApp } from '../lib/connections'
import { changeInputs, connectPath, editPath, eventWords, failureWords, stepLabels, isFailed, LOOKS, uncapitalize, workflowEventsQuery, workflowLabel } from '../lib/workflows'
import { Status } from '../druksui/RunBlocks'
import { RunInputs, Unavailable } from './RunPage'
import { Busy, GateControls, WorkflowFailure } from '../druksui/GateControls'
import { PagesContext } from '../druksui/pages'
import { timetable } from '../lib/cron'
import { money, pageDuration, pageNumber, pageTime, zonedInput, zonedToUtc } from '../lib/format'
import { useFormatters } from '../lib/preferences'
import '../agents.css'
import '../workflows.css'

/** One workflow: the question that waits for the person, the form that starts it, when
 * it runs, its newest runs, and its steps. */
export function WorkflowPage({ name, account }: { name: string; account: Account }) {
  // A start from the form reads each key under ['page', app] again, and this page's app is ''.
  const detail = useQuery({ queryKey: ['page', '', 'workflow', name], queryFn: () => api.readWorkflow(name), refetchInterval: query => query.state.data?.runs.some(run => ['running', 'scheduled'].includes(run.state)) ? 2000 : 15_000 })
  const status = detail.error instanceof ApiError ? detail.error.status : null
  if (status === 403 || status === 404)
    return <Page inset className="dui-page"><Unavailable workflow denied={status === 403} /></Page>
  return (
    <Page inset className="dui-page">
      <nav className="dui-parent" aria-label="Breadcrumb"><Link href="/workflows">Workflows</Link></nav>
      {detail.isPending && <p role="status">Loading the workflow…</p>}
      {detail.isError && <p role="alert">This page did not load. Druks could not read it. Try again.
        {' '}<Button onClick={() => void detail.refetch()}>Try again</Button>
      </p>}
      {detail.data && <PagesContext.Provider value={{ app: '', pages: [], operations: detail.data.operations, manifest: true }}>
        <WorkflowBody key={name} workflow={detail.data} account={account} />
      </PagesContext.Provider>}
    </Page>
  )
}

function WorkflowBody({ workflow, account }: { workflow: WorkflowDetail; account: Account }) {
  const isAdmin = account.role === 'admin'
  const queryClient = useQueryClient()
  const [, navigate] = useLocation()
  const { timezone } = useFormatters()
  const remove = useRef<HTMLDialogElement>(null)
  const [menu, setMenu] = useState<HTMLButtonElement | null>(null)
  const closeMenu = () => setMenu(null)
  const [shown, setShown] = useState(5)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const labels = useQuery({ ...workflowEventsQuery, enabled: isAdmin && Boolean(workflow.manifest.runs?.onEvent) })
  const { manifest, runs } = workflow
  const services = useQuery({
    queryKey: ['services'], queryFn: api.services,
    enabled: Boolean(manifest.steps.some(step => step.call) || workflow.stepFiles.length || manifest.runs?.onEvent),
  })
  const shared = services.data?.filter(service =>
    !workflow.signIns[service.slug] && service.usedBy.includes(manifest.name)) ?? []
  const [isOlderShown, setIsOlderShown] = useState(false)
  // The key holds the cursor, so a new run, which moves it, starts the older runs again.
  const older = useInfiniteQuery({
    queryKey: ['page', '', 'workflow', manifest.name, 'runs', workflow.nextCursor],
    queryFn: ({ pageParam }) => api.readWorkflowRuns(manifest.name, pageParam),
    initialPageParam: workflow.nextCursor ?? '',
    getNextPageParam: (page) => page.nextCursor ?? undefined,
    enabled: isOlderShown && Boolean(workflow.nextCursor),
  })
  const pages = older.data?.pages ?? []
  const described = pages.reduce<WorkflowDetail>((all, page) => ({
    ...all,
    inputs: { ...all.inputs, ...page.inputs },
    results: { ...all.results, ...page.results },
    currentSteps: { ...all.currentSteps, ...page.currentSteps },
    costs: { ...all.costs, ...page.costs },
  }), workflow)
  const history = [...runs, ...pages.flatMap(page => page.runs)]
  const listed = history.slice(0, shown)
  const hasMore = shown < history.length || (isOlderShown ? older.hasNextPage : Boolean(workflow.nextCursor))
  const form = workflow.start?.blocks.find((block) => block.block === 'form')
  const label = manifest.label || workflowLabel(manifest.name)
  const latest = runs[0]
  const isLoaded = workflow.state !== 'new'
  const isRefused = workflow.problems.length > 0
  const when = [
    workflow.schedule && timetable(workflow.schedule, workflow.timezone),
    ...Object.keys(manifest.runs?.onEvent ?? {}).map((event) => eventWords([event], labels.data, true)),
    ...(manifest.runs?.onWorkflowFinished ?? []).map((other) => `After “${workflowLabel(other)}”`),
  ].filter((line): line is string => Boolean(line))

  // The schedule of a workflow is one of the settings of the apps.
  const reload = () => Promise.all([
    queryClient.invalidateQueries({ queryKey: ['page', ''] }),
    queryClient.invalidateQueries({ queryKey: ['appSettings'] }),
  ])

  async function act(action: () => Promise<unknown>, after: () => Promise<unknown> = reload) {
    setBusy(true)
    setError('')
    try {
      await action()
      await after()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      setBusy(false)
    }
  }

  const [picked, setPicked] = useState('')
  const questions = workflow.questions ?? (workflow.question ? [workflow.question] : [])
  const position = Math.max(0, questions.indexOf(picked))
  const question = questions[position] ?? (latest?.state === 'parked' ? latest.id : null)
  const failed = !question && latest && (isFailed(latest) || latest.state === 'cancelled')
  const working = latest && ['running', 'scheduled'].includes(latest.state)
  const box = question || ((failed || working) && latest ? latest.id : null)
  const run = useQuery({
    queryKey: ['run', box],
    queryFn: () => api.getRun(box!),
    enabled: Boolean(box && !question),
    refetchInterval: working ? 2000 : false,
  })
  const info = run.data
  const canRetry = failed && latest.state === 'failed' && (info?.canRetry ?? true)
  const [starting, setStarting] = useState(false)
  const requested = new URLSearchParams(window.location.search).get('start')
  const [fromRun, setFromRun] = useState(requested)
  const previous = useQuery({
    queryKey: ['run', fromRun],
    queryFn: () => api.getRun(fromRun!),
    enabled: Boolean(fromRun && fromRun !== '1'),
  })
  const inputs = form ? listInputs(form.fields) : []
  const startInputs = starting && failed ? info?.inputs : previous.data?.run.kind === manifest.name ? previous.data.inputs : undefined
  const [started, setStarted] = useState<WorkflowStart | null>(null)
  const start = useAction([], { onSuccess: result => setStarted(result as WorkflowStart) })
  const missing = inputs.filter(isMissing)
  const startPlain = Boolean(isRefused || missing.length || working || question || failed || shared.some(service => !service.connected))
  const step = info?.steps.find(one => one.state === 'failed')
  const related = changeInputs(info, step?.name).map(name => inputs.find(field => field.name === name)).filter(field => field !== undefined)
  const change = related.length === 1 ? 'Change ' + uncapitalize(related[0]!.label) + ' and start again' : ''
  const first = workflow.reconnect ? 'connect' : isAdmin && isRefused && workflow.file ? 'edit' : related.length ? 'change' : undefined
  const edit = isAdmin && workflow.file && <Link className={'druks-button' + (failed && isRefused ? ' druks-button--primary' : '')}
    href={editPath(workflow.file)}><Pencil size={16} aria-hidden />Edit file</Link>
  const count = workflow.runCount ?? listed.length
  const distinct = new Set(listed.map(item => JSON.stringify(described.inputs[item.id]))).size > 1
  const stateNotes = {
    loaded: null,
    new: ['This workflow is new', 'It runs after Druks next starts.'],
    changed: ['The file changed', 'The change counts from the next start. Work that is going on then stops.'],
    removed: ['This workflow is removed', 'It stops when Druks next starts, and so does work that is going on.'],
  }[workflow.state]
  function closeStart() {
    setStarting(false)
    if (fromRun) {
      setFromRun(null)
      navigate('/workflows/' + manifest.name, { replace: true })
    }
  }
  return <>
    <header className="dui-page-head">
      <div className="dui-page-head-copy">
        <div className="dui-title-row">
          <h1 className="dui-title">{label}</h1>
          {questions.length ? <Status status={{ label: 'Needs you', tone: 'warning' }} /> :
            workflow.isPaused && <Status status={{ label: 'Paused', tone: 'stopped' }} />}
        </div>
        {manifest.description && <p className="dui-description">{manifest.description}</p>}
      </div>
      <div className="dui-page-actions">
        {!(failed && isRefused) && edit}
        {form && !canRetry && <Button variant={startPlain ? 'secondary' : 'primary'} disabled={start.blocked}
          onClick={() => inputs.length ? setStarting(true) : void start.call(form.action, {})}>
          {start.pending ? 'Starting…' : working || question ? 'Start another' : 'Start now'}
        </Button>}
        {isAdmin && workflow.file && <>
          <Button size="compact" iconOnly variant="quiet" aria-label={'More for ' + label} aria-expanded={Boolean(menu)}
            onClick={event => setMenu(menu ? null : event.currentTarget)}><Ellipsis size={16} aria-hidden /></Button>
          {menu && <Menu anchor={menu} className="agents-menu" onClose={closeMenu}>
            <Link className="druks-button druks-button--quiet" href={'/workflows/new?duplicate=' + encodeURIComponent(workflow.file)} onClick={closeMenu}>Duplicate</Link>
            <Button variant="danger" onClick={() => { closeMenu(); remove.current!.showModal() }}>Delete</Button>
          </Menu>}
        </>}
      </div>
    </header>
    {error && <p className="dui-field-error" role="alert">{error}</p>}
    {started && started.id !== latest?.id && <Link className="dui-link" href={'/runs/' + started.id}>Open</Link>}
    {form && inputs.length > 0 && (starting || fromRun && !previous.isLoading) &&
      <StartForm workflow={workflow} form={form} saved={startInputs} close={closeStart}
        onStarted={result => { setStarted(result); closeStart() }} />}
    <div className="wf-layout">
      <div className="wf-main">
        {question && <GateControls key={question} run={question} onWorkflow onAnswer={() => void reload()}
          pager={questions.length > 1 && <nav aria-label="Questions">
            <span>{position + 1} of {questions.length}<span className="review-wide"> waiting in {label}</span></span>
            <Button variant="quiet" iconOnly size="compact" aria-label="Previous" disabled={!position} onClick={() => setPicked(questions[position - 1]!)}><ChevronLeft aria-hidden /></Button>
            <Button variant="quiet" iconOnly size="compact" aria-label="Next" disabled={position + 1 === questions.length} onClick={() => setPicked(questions[position + 1]!)}><ChevronRight aria-hidden /></Button>
          </nav>} />}
        {failed && <WorkflowFailure own step={step?.name ?? workflow.currentSteps[latest.id]} total={step?.runs.length} retried={info?.retried}
          status={{ state: latest.state, run: latest.id, label, failure: latest.failure || step?.error, canRetry: Boolean(canRetry), finishedAt: latest.updatedAt }}
          inputs={info && <RunInputs detail={info} />} first={first} onRetried={() => void reload()}
          change={workflow.reconnect ? <a className="druks-button druks-button--primary" href={connectPath(workflow.reconnect.slug, manifest.name)}>Connect {workflow.reconnect.title}</a> :
            isRefused && edit ? edit : inputs.length > 0 && <Button variant={first ? 'primary' : 'secondary'} onClick={() => setStarting(true)}>
              {change && change.length <= 30 ? change : 'Change and start again'}
            </Button>}>
          <Link className="dui-link" href={'/runs/' + latest.id}>See what happened</Link>
        </WorkflowFailure>}
        {!question && working && <Busy run={latest.id} label={label} step={stepLine(workflow, latest)}
          phase={latest.state === 'scheduled' ? latest.state : info?.phase} until={info?.phaseEndsAt}>
          {info && <RunInputs detail={info} />}
          <Link className="dui-link" href={'/runs/' + latest.id}>See how far it is</Link>
        </Busy>}
        {isRefused ? <section className="dui-callout dui-callout-danger" role="alert">
          <h2 className="dui-callout-title">The file has an error</h2>
          {workflow.problems.map(problem => <p key={problem}>{problem}</p>)}
          {isLoaded && <p>The last version that worked is used until it is fixed.</p>}
        </section> : stateNotes && <section className="dui-callout">
          <h2 className="dui-callout-title">{stateNotes[0]}</h2><p>{stateNotes[1]}</p>
        </section>}
        {workflow.start && !form && <section className="dui-callout">
          <h2 className="dui-callout-title">Start “{label}” from Chat</h2><p>A form cannot hold what it needs.</p>
        </section>}
        {missing.map(field => <Missing key={field.name} workflow={workflow} field={field} />)}
        <section className="dui-section" aria-label="History">
          <div className="dui-section-head">
            <h2 className="dui-section-title">History</h2>
            {workflow.weekRuns > 0 && <span className="wf-week dim">Last 7 days: {pageNumber(workflow.weekRuns)} {workflow.weekRuns === 1 ? 'start' : 'starts'} · {pageNumber(workflow.weekPeople)} {workflow.weekPeople === 1 ? 'person' : 'people'} · {money(workflow.weekCost)}</span>}
          </div>
          {runs.length === 0 && <p className="dim">Nothing yet. Each start shows here.</p>}
          <ul className="wf-history">
            {listed.map((item, i) => <RunLine key={item.id} run={item} workflow={described} inBox={item.id === box}
              showInput={item.id !== box && (distinct || !i)} named={pageTime(item.createdAt, timezone)} username={account.username} />)}
          </ul>
          {(older.isLoading || older.isFetchingNextPage) && <p role="status">Loading history…</p>}
          {older.isError && <p role="alert">Druks could not read the history. <Button onClick={() => void (older.isFetchNextPageError ? older.fetchNextPage() : older.refetch())}>Try again</Button></p>}
          {hasMore && !older.isLoading && !older.isFetchingNextPage && !older.isError &&
            <div className="wf-show-more">
              <Button size="compact" onClick={() => {
                if (shown >= history.length) {
                  if (!isOlderShown) setIsOlderShown(true)
                  else void older.fetchNextPage()
                }
                setShown(shown + 5)
              }}>Show more</Button>
              <span className="dim">1 to {listed.length} of {count} entries</span>
            </div>}
        </section>
        <section className="dui-section" aria-label="What it does">
          <h2 className="dui-section-title">What it does <span className="dui-count">{manifest.steps.length}</span></h2>
          <StepList onPage manifest={manifest} stepFiles={workflow.stepFiles} />
        </section>
      </div>
      <aside className="wf-side">
        <section className="dui-section" aria-label="Details">
          <h2 className="dui-section-title">Details</h2>
          <dl className="dui-fact-list">
            <div className="dui-fact dui-fact-block">
              <dt className="dui-fact-label dim">Starts</dt>
              <dd className="dui-fact-value">
                {when.map(line => <div key={line}>{line}</div>)}
                {(!when.length || manifest.runs?.onDemand) && <div>When a person starts it</div>}
                {isLoaded && workflow.schedule && <div className="dui-links">
                  {!workflow.isPaused && <Status status={{ label: 'On', tone: 'success' }} />}
                  {!canRetry && <Button size="compact" disabled={busy} onClick={() => void act(() => api.runSchedule(manifest.name))}>Run now</Button>}
                  {isAdmin && <>
                    <Button size="compact" disabled={busy}
                      onClick={() => void act(() => api.updateAppSettings({ workflowSettings: { [manifest.name]: { schedule_enabled: workflow.isPaused } } }))}>
                      {workflow.isPaused ? 'Turn on' : 'Pause'}
                    </Button>
                    <Link className="druks-action-link" href="/schedules">Change the time</Link>
                  </>}
                </div>}
              </dd>
            </div>
            {workflow.nextRuns.length > 0 && <div className="dui-fact dui-fact-block">
              <dt className="dui-fact-label dim" id="next-runs">Next, your time</dt>
              <dd className="dui-fact-value"><ul className="wf-next" aria-labelledby="next-runs">
                {workflow.nextRuns.map(at => <li key={at}>{pageTime(at, timezone)}</li>)}
              </ul></dd>
            </div>}
            {(shared.length > 0 || Object.keys(workflow.signIns).length > 0) && <div className="dui-fact dui-fact-block">
              <dt className="dui-fact-label dim">Uses</dt>
              <dd className="dui-fact-value">
                {shared.map(service => <div key={service.slug}>
                  {service.title} <span className="dim">{service.connected ? 'Connected' : 'Not connected'}</span>
                  {!service.connected && (isAdmin ?
                    <div><Link className="dui-link" href={servicePath(service.slug) + '&view=connect'}>Connect {service.title}</Link></div> :
                    <p>Ask an admin to connect {service.title}.</p>)}
                </div>)}
                {Object.entries(workflow.signIns).map(([slug, title]) => {
                  const input = manifest.inputs?.find(one => one.type === slug)
                  const field = inputs.find(one => one.name === input?.name)
                  return field?.field === 'select'
                    ? <div key={slug}>{title} <span className="dim">{field.options.length ? 'With your sign-in' : 'Not connected'}</span></div>
                    : <SignIns key={slug} slug={slug} title={title} name={manifest.name} busy={busy} act={act} />
                })}
              </dd>
            </div>}
            {workflow.agent && <div className="dui-fact">
              <dt className="dui-fact-label dim">Agent</dt><dd className="dui-fact-value">{workflow.agent}{workflow.agentMissing && <p className="dim">No agent has this name.</p>}</dd>
            </div>}
          </dl>
          {isAdmin && workflow.file && <p className="dim">File {workflow.file}{workflow.changedAt && ' · changed ' + pageTime(workflow.changedAt, timezone, true)}</p>}
          {form && <p className="dim">You can also ask @Druks for it, in Chat or in Slack.</p>}
        </section>
      </aside>
    </div>
    {isAdmin && workflow.file && (
      <dialog ref={remove} className="dui-dialog" data-small role="alertdialog" aria-labelledby="delete-title">
        <header className="dui-dialog-head"><h2 className="dui-dialog-title" id="delete-title">Delete “{label}”?</h2></header>
        <div className="dui-dialog-body">
          <p>The file {workflow.file} is deleted. Past work is kept.</p>
          {isLoaded && <p>“{label}” stops.</p>}
          <p>You cannot undo this.</p>
        </div>
        <footer className="dui-form-submit">
          <Button autoFocus onClick={() => remove.current!.close()}>Cancel</Button>
          <Button variant="danger" disabled={busy} onClick={() => void act(
            () => { remove.current!.close(); return api.deleteWorkflowFile(workflow.file!) },
            async () => { await queryClient.invalidateQueries({ queryKey: ['page', ''] }); navigate('/workflows') },
          )}>Delete workflow</Button>
        </footer>
      </dialog>
    )}
  </>
}

function isMissing(field: Field) {
  return field.isRequired && (field.field === 'select' || field.field === 'multi_select') && !field.options.length
}

function Missing({ workflow, field }: { workflow: WorkflowDetail; field: Field }) {
  const service = workflow.manifest.inputs?.find(input => input.name === field.name)?.type
  const title = service && workflow.signIns[service]
  return <div className="dui-callout dui-callout-warning">
    {title && service ? <>
      {field.isRequired ? <>
        <h2 className="dui-callout-title">{title} is not connected</h2>
        <p>“{workflow.manifest.label || workflowLabel(workflow.manifest.name)}” cannot start until you connect it.</p>
      </> : <span>{field.label} · Not connected </span>}
      <a className="druks-action-link" href={connectPath(service, workflow.manifest.name)}>Connect {title}</a>
    </> :
      <>No {service === 'agent' ? 'agents' : uncapitalize(field.label)} yet.</>}
  </div>
}

function writtenDate(value: string, timezone: string) {
  return new Intl.DateTimeFormat('en-GB', {
    day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: timezone,
  }).format(new Date(value))
}

function readDate(value: string, timezone: string) {
  const match = /^(\d{1,2})[ /.-]([a-z]+|\d{1,2})[ /.-](\d{4}),? +(\d{1,2}):(\d{2})$/i.exec(value.trim())
  if (!match) return null
  const [, day, month, year, hour, minute] = match
  const number = Number(month) || 1 + ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'].indexOf(month!.slice(0, 3).toLowerCase())
  const wall = year + '-' + String(number).padStart(2, '0') + '-' + day!.padStart(2, '0') + 'T' + hour!.padStart(2, '0') + ':' + minute
  if (Number.isNaN(Date.parse(wall + 'Z'))) return null
  const utc = zonedToUtc(wall, timezone)
  return zonedInput(utc, timezone) === wall ? utc : null
}

function StartList({ field, type, items, error, onChange }: {
  field: Field; type: string; items: string[]; error?: string; onChange: (items: string[]) => void
}) {
  const dates = type === 'time'
  const [editing, setEditing] = useState(-1)
  const help = field.helpText.replace('One on each line.', '').trim()
  return <div className="dui-field" role="group" aria-label={field.label}>
    <div className="dui-field-label">{field.label}{field.isRequired && !startingValue(field)[1]?.toString() &&
      <span className="dui-field-required"> required</span>}</div>
    <div className={dates ? 'wf-dates' : 'wf-chips'}>
      {items.map((item, index) => {
        const input = dates || editing === index
        return <span key={index} className={input ? 'wf-item-input' : 'dui-chip'}>
          {input ? <input className="dui-input" type={type === 'number' ? 'number' : 'text'} autoFocus={index === editing}
            value={item} aria-label={field.label + ' ' + (index + 1)} aria-invalid={Boolean(error)}
            placeholder={dates ? 'Choose a date and time' : ''} onChange={event => {
              const next = [...items]
              next[index] = event.target.value
              onChange(next)
            }} onBlur={() => { if (!dates && item.trim()) setEditing(-1) }}
            onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); event.currentTarget.blur() } }} /> :
            <button type="button" onClick={() => setEditing(index)}>{item}</button>}
          <button type="button" aria-label={'Remove ' + (item || field.label + ' ' + (index + 1))} onClick={() => {
            setEditing(-1)
            onChange(items.filter((_, at) => at !== index))
          }}><X size={15} aria-hidden /></button>
        </span>
      })}
      <button type="button" className="druks-action-link" onClick={() => {
        const entered = items.filter(item => item.trim())
        setEditing(entered.length)
        onChange([...entered, ''])
      }}>+ {dates ? items.length ? 'Add another' : 'Add one' : 'Add'}</button>
    </div>
    {help && <p className="dui-field-help dim">{help}</p>}
    {error && <p role="alert" className="dui-field-error">{error}</p>}
  </div>
}

function StartForm({ workflow, form, saved, close, onStarted }: {
  workflow: WorkflowDetail; form: Extract<Block, { block: 'form' }>; saved?: Record<string, unknown>
  close: () => void; onStarted: (result: WorkflowStart) => void
}) {
  const { timezone } = useFormatters()
  const dialog = useRef<HTMLDialogElement>(null)
  const { manifest } = workflow
  const label = manifest.label || workflowLabel(manifest.name)
  const definitionOf = (field: Field) => manifest.inputs?.find(one => one.name === field.name)
  const dates = (field: Field) => field.field === 'text_area' && field.isList && definitionOf(field)?.type === 'time'
  const fields = listInputs(form.fields).map(field => {
    if (field.field === 'date_time' && field.value) return { ...field, value: writtenDate(field.value, timezone) }
    if (field.field === 'text_area' && dates(field) && field.value)
      return { ...field, value: field.value.split('\n').map(item => writtenDate(item, timezone)).join('\n') }
    return field
  })
  const { values, change, resets, fill } = useFieldState(fields)
  const [refusal, setRefusal] = useState('')
  const [errors, setErrors] = useState<Record<string, string>>({})
  const run = useAction(fields, {
    onRefusal: message => setRefusal(message.text),
    onSuccess: result => onStarted(result as WorkflowStart),
  })
  const optional = fields.filter(field => !field.isRequired)
  const needed = fields.filter(field => field.isRequired)
  const grouped = fields.length >= 5 && needed.length > 0 && optional.length >= 2
  const ask = manifest.steps.find(step => step.ask)
  const missing = fields.filter(isMissing)
  const invalid = Object.keys(errors).length ? errors : run.fieldErrors
  const refused = fields.filter(field => invalid[field.name])
  const empty = (field: Field) => {
    const value = values[field.name]
    return Array.isArray(value) ? !value.some(item => String(item).trim()) : value == null || String(value).trim() === ''
  }

  useEffect(() => {
    dialog.current!.showModal()
  }, [])

  function lastValues(fields: Field[], saved: Record<string, unknown>): Record<string, unknown> {
    const inputs: Record<string, unknown> = {}
    for (const field of fields) {
      const value = saved[field.name]
      if (field.field === 'date_time' && value) {
        inputs[field.name] = writtenDate(String(value), timezone)
      } else if (field.field === 'select') {
        inputs[field.name] = field.options.find((one) => one.value === value)?.value ?? ''
      } else if (field.field === 'text_area' && field.isList) {
        inputs[field.name] = Array.isArray(value) ? value.map(item => dates(field) ? writtenDate(String(item), timezone) : String(item)) : []
      } else if (field.field === 'rows') {
        const rows = (field.isMany ? value ?? [] : value ? [value] : []) as Record<string, unknown>[]
        const filled = rows.map((row) => lastValues(field.fields, row))
        inputs[field.name] = field.isMany ? filled : filled[0] ?? null
      } else {
        inputs[field.name] = value
      }
    }
    return inputs
  }

  const [filled, setFilled] = useState(!saved)
  if (!filled && saved) {
    fill(lastValues(fields, saved))
    setFilled(true)
  }

  function input(field: Field) {
    if ((field.field === 'select' || field.field === 'multi_select') && !field.options.length)
      return isMissing(field) ? <div className="dui-field" key={field.name}>
        <div className="dui-field-label">{field.label} <span className="dui-field-required">required</span></div>
        <button type="button" className="druks-button" disabled>{definitionOf(field)?.type === 'agent' ? 'No agents yet.' : 'Not connected'}</button>
      </div> : <Missing key={field.name} workflow={workflow} field={field} />
    const definition = definitionOf(field)
    if (field.field === 'text_area' && field.isList) {
      const items = (values[field.name] ?? []) as string[]
      const type = definition?.type ?? 'text'
      const initial = startingValue(field)[1] as string[]
      const short = (definition?.maxLength ?? Infinity) <= 40 ||
        initial.length > 0 && initial.length <= 20 && initial.every(item => item.length <= 32)
      if (dates(field) || type === 'number' || (type === 'text' && short))
        return <StartList key={resets[field.name]} field={field} type={type} items={items} error={invalid[field.name]}
          onChange={next => change(field.name, next)} />
    }
    const options = field.field === 'select' ? field.options : []
    const segments = definition?.choices && options.length >= 2 && options.length <= 4 && options.map(one => one.label).join('').length <= 24
    const half = field.field === 'select' && options.every(option => option.label.length <= 40) ||
      ['date_time', 'number'].includes(field.field) || field.field === 'text' && !field.helpText && (definition?.maxLength ?? 0) <= 120
    let visible: Field = field
    if (field.field === 'number' && field.minimum != null && field.maximum != null &&
      Number.isInteger(field.minimum) && Number.isInteger(field.maximum) && field.maximum - field.minimum <= 9) {
      const min = field.minimum
      visible = { ...field, field: 'radio', value: String(field.value ?? ''), helpText: '',
        options: Array.from({ length: field.maximum - min + 1 }, (_, i) => ({ value: String(min + i), label: String(min + i) })) }
    } else if (segments && field.field === 'select') visible = { ...field, field: 'radio' }
    else if (field.field === 'text' && definition?.type !== 'repository')
      visible = { ...field, field: 'text_area', placeholder: '', rows: (definition?.maxLength ?? 0) > 200 ? 3 : 1 }
    const number = field.field === 'number' && visible.field === 'radio'
    return <div key={field.name} data-half={half && (!number || visible.field === 'radio' && visible.options.length <= 6) || undefined}>
      <Fields layout="start" fields={[visible]} values={number ? { ...values, [field.name]: String(values[field.name] ?? '') } : values}
        errors={invalid} resets={resets} onChange={(name, value) => change(name, number ? Number(value) : value)} />
    </div>
  }
  const folds = new Map<string, Field[]>()
  if (fields.length > 10) {
    for (const field of optional) {
      const type = manifest.inputs?.find(one => one.name === field.name)?.type
      const group = type === 'agent' ? 'Agents' : type && workflow.signIns[type] ? 'Accounts' :
        ['upload', 'multi_upload'].includes(field.field) ? 'Files' :
          ['text', 'text_area', 'rows'].includes(field.field) ? 'Text and lists' : ''
      if ((field.field === 'select' || field.field === 'multi_select') && !field.options.length) continue
      if (group && !startingValue(field)[1]?.toString()) folds.set(group, [...folds.get(group) ?? [], field])
    }
  }
  const folded = [...folds.values()].filter(group => group.length > 1).flat()
  return <dialog className="dui-dialog wf-start" data-small={fields.length <= 3 || undefined}
    data-rows={fields.some(field => field.field === 'rows') || undefined} ref={dialog} aria-labelledby="start"
    onCancel={event => { if (run.blocked) event.preventDefault() }} onClose={close}>
    <header className="dui-dialog-head">
      <h2 className="dui-dialog-title" id="start">{label}</h2>
      <Button iconOnly variant="quiet" aria-label="Close" disabled={run.blocked} onClick={close}><X aria-hidden /></Button>
    </header>
    <form className="dui-form" noValidate onSubmit={event => {
      event.preventDefault()
      const problems: Record<string, string> = {}
      const payload = { ...values }
      for (const field of fields) {
        const value = values[field.name]
        if (field.isRequired && empty(field)) problems[field.name] =
          field.field === 'select' ? 'Choose one.' : field.field === 'multi_select' ? 'Choose at least one.' :
            field.field === 'date_time' ? 'Choose a date and time.' : field.field === 'upload' ? 'Choose a file.' : 'Fill this in.'
        if (field.field === 'text_area' && field.isList) {
          const lines = (value as string[]).map(item => item.trim()).filter(Boolean)
          if (dates(field)) {
            const times = lines.map(item => readDate(item, timezone))
            if (times.some(item => !item)) problems[field.name] = 'Choose a date and time.'
            payload[field.name] = times
          } else payload[field.name] = lines
        }
        const max = definitionOf(field)?.maxLength
        if (max && typeof value === 'string' && Array.from(value).length > max)
          problems[field.name] = 'Use ' + pageNumber(max) + ' characters or fewer.'
        if (field.field === 'date_time') {
          payload[field.name] = empty(field) ? null : readDate(String(value), timezone)
          if (!empty(field) && !payload[field.name]) problems[field.name] = 'Choose a date and time. For example, 7 Jan 2027, 09:00.'
        }
        if (field.field === 'number' && !empty(field) && ((field.minimum != null && Number(value) < field.minimum) || (field.maximum != null && Number(value) > field.maximum)))
          problems[field.name] = field.minimum != null && field.maximum != null ? 'Give a number from ' + field.minimum + ' to ' + field.maximum + '.' :
            field.minimum != null ? 'Give ' + field.minimum + ' or more.' : 'Give ' + field.maximum + ' or less.'
      }
      setRefusal('')
      setErrors(problems)
      if (!Object.keys(problems).length) void run.call(form.action, payload)
      dialog.current!.querySelector('.dui-dialog-body')!.scrollTop = 0
    }}>
      <div className="dui-dialog-body">
        {refused.length ? <p role="alert" className="dui-field-error">
          <strong>{refused.length === 1 ? '1 field needs' : refused.length + ' fields need'} a {refused.every(empty) ? 'value' : 'change'}: </strong>
          {new Intl.ListFormat('en-GB').format(refused.map(one => one.label))}
        </p> : refusal ? <p role="alert" className="dui-field-error">{refusal}</p> :
          missing.length ? missing.map(field => <Missing key={field.name} field={field} workflow={workflow} />) :
          <p className="dim">{manifest.description}{ask && ' You will be asked ' + (ask.approves ? 'to approve' : 'about') + ' the ' + stepLabels(ask, manifest) + ' before it finishes.'}</p>}
        {workflow.lastInputs && <button className="druks-action-link" type="button" disabled={run.blocked}
          onClick={() => fill(lastValues(fields, workflow.lastInputs!))}>Use my last inputs</button>}
        <fieldset className="wf-fields" disabled={run.blocked}>
          {(grouped ? needed : fields.filter(field => !folded.includes(field))).map(input)}
          {grouped && <><h3>Optional</h3>{optional.filter(field => !folded.includes(field)).map(input)}</>}
          {['Text and lists', 'Files', 'Agents', 'Accounts'].map(name => {
            const group = folds.get(name)
            return group && group.length > 1 && <details key={name} open={group.some(field => invalid[field.name] || !empty(field)) || undefined}>
              <summary>{name}</summary><div className="wf-fields">{group.map(input)}</div>
            </details>
          })}
        </fieldset>
      </div>
      <footer className="dui-form-submit">
        <Button type="button" variant="quiet" disabled={run.blocked} onClick={close}>Cancel</Button>
        <Button type="submit" variant="primary" disabled={run.blocked || missing.length > 0}>
          {run.blocked ? <><LoaderCircle className="dui-spin" aria-hidden />Starting…</> : label.length > 30 ? 'Start now' : label}
        </Button>
      </footer>
    </form>
  </dialog>
}

/** The person's sign-ins to a service. An event of a sign-in starts the workflow only while
 * its switch is on. A workflow that Druks has not loaded yet has no switch. */
function SignIns({ slug, title, name, busy, act }: {
  slug: string; title: string; name: string; busy: boolean
  act: (action: () => Promise<unknown>, after: () => Promise<unknown>) => Promise<void>
}) {
  const { absDay } = useFormatters()
  const queryClient = useQueryClient()
  const services = useQuery({ queryKey: ['services'], queryFn: api.services })
  const service = services.data?.find((one) => one.slug === slug)
  const connections = service?.connections.filter((connection) => !connection.revokedAt) ?? []
  if (services.data && !connections.length) return <a className="druks-action-link" href={connectPath(slug, name)}>Connect {title}</a>
  return (
    <span>
      {title}
      {service?.signInApps.includes(name) && connections.map((connection) => {
        const identity = connectionIdentity(connection) ?? absDay(connection.connectedAt)
        const isOn = connection.apps.includes(name)
        return (
          <label key={connection.id} className="wf-sign-in">
            <span>{identity}</span>
            <span className="wf-switch">
              <input type="checkbox" className="druks-switch" role="switch" aria-label={`Start it for ${identity}`} checked={isOn} disabled={busy}
                onChange={() => void act(() => toggleApp(service, connection, name), () => queryClient.invalidateQueries({ queryKey: ['services'] }))} />
              {isOn ? 'On' : 'Off'}
            </span>
          </label>
        )
      })}
    </span>
  )
}

function stepLine(workflow: WorkflowDetail, run: WorkflowRun) {
  const steps = workflow.manifest.steps
  const index = steps.findIndex(one => one.name === workflow.currentSteps[run.id])
  return index < 0 ? undefined : 'Step ' + (index + 1) + ' of ' + steps.length + ': ' + workflowLabel(steps[index]!.name)
}

function RunLine({ run, workflow, named, inBox, showInput, username }: {
  run: WorkflowRun; workflow: WorkflowDetail; named: string; inBox: boolean; showInput: boolean; username: string
}) {
  const { timezone } = useFormatters()
  const [look, Icon, word] = LOOKS[run.state]
  const value = workflow.inputs[run.id]
  const first = workflow.manifest.inputs?.[0]
  const input = first?.type === 'time' && typeof value === 'string' ? pageTime(value, timezone) :
    typeof value === 'number' ? pageNumber(value) : typeof value === 'boolean' ? value ? 'Yes' : 'No' :
    typeof value === 'string' ? value : Array.isArray(value) ? value.join(', ') : ''
  const duration = ['finished', 'failed'].includes(run.state) && pageDuration((Date.parse(run.updatedAt) - Date.parse(run.createdAt)) / 1000)
  const cost = workflow.costs[run.id]
  const by = run.startedBy === 'schedule' ? 'the timetable' : run.startedBy ? 'a ' + run.startedBy :
    username === run.username ? 'you' : run.username.split('@')[0]
  const summary = run.state === 'failed' ? failureWords(run.failure).lead :
    run.state === 'parked' ? run.requestLabel : look === 'running' ? stepLine(workflow, run) : workflow.results[run.id]
  return <li>
    <span className={'wf-state wf-state--' + look}><Icon size={18} aria-hidden /></span>
    <div>
      <Link href={'/runs/' + run.id}>{named}</Link>
      <div className="dim">
        <span>By {by}</span>
        {showInput && first && input && !input.includes('\n') && input.length <= 80 && ' · ' + (first.label || workflowLabel(first.name)) + ': ' + input}
        {duration && ' · took ' + duration}
        {cost != null && (cost > 0 || workflow.weekCost > 0) && ' · ' + money(cost)}
      </div>
      {!inBox && summary && <p>{summary}</p>}
    </div>
    <span className={'wf-state wf-state--' + look}>{run.state === 'parked' && workflow.questions?.includes(run.id) ? 'Needs you' : word}</span>
  </li>
}
