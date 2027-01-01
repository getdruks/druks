import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, CircleHelp, CircleX, Ellipsis, Pencil } from 'lucide-react'
import { useRef, useState } from 'react'
import { Link, useLocation } from 'wouter'

import { api, ApiError } from '../api/client'
import type { Account, Block, Field, WorkflowDetail, WorkflowRun, WorkflowStart } from '../api/types'
import { Button } from '../components/Control'
import { Menu } from '../components/Menu'
import { Fields } from '../druksui/Fields'
import { listInputs } from '../druksui/fieldValues'
import { useAction, useFieldState } from '../druksui/Form'
import { Page } from '../components/Page'
import { StepList } from '../components/WorkflowParts'
import { connectionIdentity, toggleApp } from '../lib/connections'
import { connectPath, editPath, eventWords, isFailed, LOOKS, NOT_VALID, STATE_NOTES, workflowEventsQuery, workflowLabel } from '../lib/workflows'
import { Blocks } from '../druksui/Blocks'
import { GateControls } from '../druksui/GateControls'
import { PagesContext } from '../druksui/pages'
import { timetable } from '../lib/cron'
import { initials, money, pageDuration, pageNumber, pageTime } from '../lib/format'
import { useFormatters } from '../lib/preferences'
import '../agents.css'
import '../workflows.css'

/** One workflow: the question that waits for the person, the form that starts it, when
 * it runs, its newest runs, and its steps. */
export function WorkflowPage({ name, account }: { name: string; account: Account }) {
  // A start from the form reads each key under ['page', app] again, and this page's app is ''.
  const detail = useQuery({ queryKey: ['page', '', 'workflow', name], queryFn: () => api.readWorkflow(name), refetchInterval: 15_000 })
  const status = detail.error instanceof ApiError ? detail.error.status : null
  return (
    <Page inset>
      <Link className="agents-crumb" href="/workflows"><ArrowLeft size={16} aria-hidden="true" />Workflows</Link>
      {detail.isPending && <p role="status">Loading the workflow…</p>}
      {detail.isError && <p role="alert">
        {status === 404 ? 'This workflow is not here. It may have been removed.' :
          status === 403 ? 'Only an admin can open this page.' : 'This page did not load. Druks could not read it. Try again.'}
        {' '}<Button onClick={() => void detail.refetch()}>Try again</Button>
      </p>}
      {detail.data && <WorkflowBody workflow={detail.data} account={account} />}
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
  const listed = shown < runs.length ? runs.slice(0, shown) : [...runs, ...pages.flatMap((page) => page.runs)]
  const hasMore = shown < runs.length || (isOlderShown ? older.hasNextPage : Boolean(workflow.nextCursor))
  const form = workflow.start?.blocks.find((block) => block.block === 'form')
  const label = manifest.label || workflowLabel(manifest.name)
  const latest = runs[0]
  const isLoaded = workflow.state !== 'new'
  const isRefused = workflow.problems.length > 0
  const when = [
    workflow.schedule && `${timetable(workflow.schedule, workflow.timezone)}${workflow.isPaused ? ' (paused)' : ''}`,
    ...Object.keys(manifest.runs?.onEvent ?? {}).map((event) => eventWords([event], labels.data, true)),
    ...(manifest.runs?.onWorkflowFinished ?? []).map((other) => `After “${workflowLabel(other)}”`),
  ].filter(Boolean)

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

  return (
    <>
      <header className="wf-detail-head">
        <div>
          <h1>{label}</h1>
          <p>{(!isRefused && STATE_NOTES[workflow.state]) || manifest.description}</p>
          {workflow.weekRuns > 0 && <p className="wf-detail-meta">Last 7 days: {workflow.weekRuns} {workflow.weekRuns === 1 ? 'start' : 'starts'} · {workflow.weekPeople} {workflow.weekPeople === 1 ? 'person' : 'people'} · {money(workflow.weekCost)}</p>}
        </div>
        {isAdmin && workflow.file && (
          <div className="agents-detail-actions">
            <Link className="druks-button druks-button--compact" href={editPath(workflow.file)}><Pencil size={16} aria-hidden="true" />Edit file</Link>
            <Button size="compact" iconOnly variant="quiet" aria-label={`More for ${label}`} aria-expanded={Boolean(menu)} onClick={(event) => setMenu(menu ? null : event.currentTarget)}><Ellipsis size={16} aria-hidden="true" /></Button>
            {menu && <Menu anchor={menu} className="agents-menu" onClose={closeMenu}>
              <Link className="druks-button druks-button--quiet" href={`/workflows/new?duplicate=${encodeURIComponent(workflow.file)}`} onClick={closeMenu}>Duplicate</Link>
              <Button variant="danger" onClick={() => { closeMenu(); remove.current!.showModal() }}>Delete</Button>
            </Menu>}
          </div>
        )}
      </header>
      {error && <p className="mcp-error" role="alert">{error}</p>}
      {isRefused && (
        <section className="druks-panel wf-callout" role="alert">
          <CircleX size={20} aria-hidden="true" />
          <div><strong>{NOT_VALID}</strong>{workflow.problems.map((problem) => <p key={problem}>{problem}</p>)}</div>
        </section>
      )}
      {workflow.question && (
        <section className="druks-panel wf-ask" aria-labelledby="question">
          <header>
            <span className="wf-mark wf-mark--waits" aria-hidden="true"><CircleHelp size={18} /></span>
            <h2 id="question">Needs you</h2>
          </header>
          <GateControls run={workflow.question} onAnswer={() => void queryClient.invalidateQueries({ queryKey: ['page', ''] })} />
        </section>
      )}
      {!workflow.question && latest && isFailed(latest) && (
        <section className="druks-panel wf-callout" role="alert">
          <CircleX size={20} aria-hidden="true" />
          <div><strong>{latest.state === 'failed' ? 'It did not finish' : 'It was stopped'}</strong><p>{latest.failure}</p></div>
          <div>
            {workflow.reconnect
              ? <a className="druks-button druks-button--primary druks-button--compact" href={connectPath(workflow.reconnect.slug, manifest.name)}>Connect {workflow.reconnect.title}</a>
              : <Link className="druks-button druks-button--compact" href={`/runs/${latest.id}`}>Open</Link>}
            <Button size="compact" disabled={busy} onClick={() => void act(() => api.retryRun(latest.id))}>Try again</Button>
          </div>
        </section>
      )}
      <div className="wf-columns">
        <aside>
          {workflow.start && (
            <section className="druks-panel wf-card" aria-labelledby="start">
              <PagesContext.Provider value={{ app: '', pages: [], operations: workflow.operations, manifest: true }}>
                {form ? <StartForm workflow={workflow} form={form} /> : <>
                  <h2 id="start">Start now</h2>
                  <Blocks blocks={workflow.start.blocks} />
                </>}
              </PagesContext.Provider>
            </section>
          )}
          {when.length > 0 && (
            <section className="druks-panel wf-card" aria-labelledby="when">
              <div className="wf-card-head">
                <h2 id="when">Starts</h2>
                {isAdmin && isLoaded && workflow.schedule && (
                  <label className="wf-switch">
                    <input type="checkbox" className="druks-switch" role="switch" checked={!workflow.isPaused} disabled={busy}
                      onChange={() => void act(() => api.updateAppSettings({ workflowSettings: { [manifest.name]: { schedule_enabled: workflow.isPaused } } }))} />
                    On
                  </label>
                )}
              </div>
              {when.map((line) => <p key={line} className="wf-when">{line}</p>)}
              {workflow.nextRuns.length > 0 && <>
                <p className="wf-note" id="next-runs">Next, your time</p>
                <ul className="wf-next" aria-labelledby="next-runs">
                  {workflow.nextRuns.map((at) => <li key={at}><span>{pageTime(at, timezone)}</span></li>)}
                </ul>
              </>}
              {isLoaded && workflow.schedule && (
                <div className="wf-row-actions">
                  <Button size="compact" disabled={busy} onClick={() => void act(() => api.runSchedule(manifest.name))}>Run now</Button>
                  {isAdmin && <Link className="druks-action-link" href="/schedules">Change the time</Link>}
                </div>
              )}
            </section>
          )}
          <section className="druks-panel wf-card" aria-labelledby="setup">
            <h2 id="setup">Details</h2>
            <dl className="wf-setup">
              {workflow.agent && <div><dt>Agent</dt><dd><span className="wf-person"><span className="druks-avatar druks-avatar--small" aria-hidden="true">{initials(workflow.agent)}</span><span>{workflow.agent}</span></span></dd></div>}
              {Object.keys(workflow.signIns).length > 0 && (
                <div><dt>Uses</dt><dd>{Object.entries(workflow.signIns).map(([slug, title]) => {
                  const input = manifest.inputs?.find((one) => one.type === slug)
                  const field = form && listInputs(form.fields).find((one) => one.name === input?.name)
                  return field?.field === 'select'
                    ? <span key={slug}>{title}{field.options.length > 0 && <small>With your sign-in</small>}</span>
                    : <SignIns key={slug} slug={slug} title={title} name={manifest.name} busy={busy} act={act} />
                })}</dd></div>
              )}
              {workflow.file && <div><dt>File</dt><dd><code>{workflow.file}</code>{workflow.changedAt && <small>Changed {pageTime(workflow.changedAt, timezone, true)}</small>}</dd></div>}
            </dl>
          </section>
        </aside>
        <div>
          <section className="druks-panel wf-card" aria-labelledby="runs">
            <div className="wf-card-head"><h2 id="runs">History</h2></div>
            {runs.length === 0 && <p className="wf-note">Nothing yet. Each start shows here.</p>}
            <ul className="wf-runs">
              {listed.map((run) => <RunLine key={run.id} run={run} workflow={described} named={pageTime(run.createdAt, timezone)} />)}
            </ul>
            {(older.isLoading || older.isFetchingNextPage) && <p role="status">Loading history…</p>}
            {older.isError && <p role="alert">Druks could not read the history. <Button onClick={() => void (older.isFetchNextPageError ? older.fetchNextPage() : older.refetch())}>Try again</Button></p>}
            {hasMore && !older.isLoading && !older.isFetchingNextPage && !older.isError && <div className="wf-more"><button type="button" className="wf-quiet" onClick={() => {
              if (shown < runs.length) setShown(runs.length)
              else if (!isOlderShown) setIsOlderShown(true)
              else void older.fetchNextPage()
            }}>Show more</button></div>}
          </section>
          <section className="druks-panel wf-card" aria-labelledby="steps">
            <h2 id="steps">What it does</h2>
            <StepList onPage manifest={manifest} stepFiles={workflow.stepFiles} />
          </section>
        </div>
      </div>
      {isAdmin && workflow.file && (
        <dialog ref={remove} className="druks-dialog agents-dialog agents-dialog--small" role="alertdialog" aria-labelledby="delete-title">
          <header className="agents-dialog-head"><div><h2 id="delete-title">Delete {label}?</h2><p>You cannot undo this.</p></div></header>
          <div className="agents-dialog-body">
            <ul className="wf-delete">
              <li>Its file is deleted: <code>{workflow.file}</code></li>
              {isLoaded && <li>{STATE_NOTES.removed}</li>}
              <li>Its past runs are kept.</li>
            </ul>
          </div>
          <footer className="agents-dialog-foot">
            <span />
            <div>
              <Button autoFocus onClick={() => remove.current!.close()}>Cancel</Button>
              <Button variant="danger" disabled={busy} onClick={() => void act(
                // The dialog closes first, so that the page shows an error of the delete.
                () => { remove.current!.close(); return api.deleteWorkflowFile(workflow.file!) },
                async () => { await queryClient.invalidateQueries({ queryKey: ['page', ''] }); navigate('/workflows') },
              )}>Delete workflow</Button>
            </div>
          </footer>
        </dialog>
      )}
    </>
  )
}

function StartForm({ workflow, form }: { workflow: WorkflowDetail, form: Extract<Block, { block: 'form' }> }) {
  const { action } = form
  const fields = listInputs(form.fields)
  const { values, change, clear, resets, fill } = useFieldState(fields)
  const [started, setStarted] = useState<WorkflowStart | null>(null)
  const run = useAction(fields, {
    onSuccess(result) {
      setStarted(result as WorkflowStart)
      clear()
    },
  })
  const optional = new Set(workflow.manifest.inputs?.filter((input) => input.optional).map((input) => input.name))
  const extra = fields.filter((field) => optional.has(field.name))

  function lastValues(fields: Field[], saved: Record<string, unknown>): Record<string, unknown> {
    const inputs: Record<string, unknown> = {}
    for (const field of fields) {
      const value = saved[field.name]
      if (field.field === 'select') {
        inputs[field.name] = field.options.find((one) => one.value === value)?.value ?? ''
      } else if (field.field === 'text_area' && field.isList) {
        inputs[field.name] = value ?? []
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

  function input(field: Field) {
    const service = workflow.manifest.inputs?.find((one) => one.name === field.name)?.type
    return <div key={field.name}>
      <Fields fields={[field]} values={values} errors={run.fieldErrors} resets={resets} onChange={change} />
      {service && workflow.signIns[service] && field.field === 'select' && !field.options.length &&
        <a className="druks-action-link" href={connectPath(service, workflow.manifest.name)}>Connect {workflow.signIns[service]}</a>}
    </div>
  }

  return <>
    <header className="wf-card-head">
      <h2 id="start">Start now</h2>
      {workflow.lastInputs && <button className="wf-quiet" type="button" onClick={() => fill(lastValues(fields, workflow.lastInputs!))}>Use my last inputs</button>}
    </header>
    <form className="wf-form" onSubmit={(event) => {
      event.preventDefault()
      setStarted(null)
      void run.call(action, values)
    }}>
      {fields.filter((field) => !optional.has(field.name)).map(input)}
      {extra.length > 0 && <details>
        <summary>{extra.map((field) => field.label).join(', ')} (optional)</summary>
        <div className="wf-form">{extra.map(input)}</div>
      </details>}
      <Button type="submit" variant="primary" disabled={run.blocked}>{action.label}</Button>
      {started
        ? <Link className="druks-action-link" href={`/runs/${started.id}`}>Open</Link>
        : <p className="wf-note">You can also ask @Druks for it, in Chat or in Slack.</p>}
    </form>
  </>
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
              <input type="checkbox" className="druks-switch" role="switch" aria-label={`Run this workflow on ${identity}`} checked={isOn} disabled={busy}
                onChange={() => void act(() => toggleApp(service, connection, name), () => queryClient.invalidateQueries({ queryKey: ['services'] }))} />
              {isOn ? 'On' : 'Off'}
            </span>
          </label>
        )
      })}
    </span>
  )
}

function RunLine({ run, workflow, named }: { run: WorkflowRun; workflow: WorkflowDetail; named: string }) {
  const { timezone } = useFormatters()
  const [look, Icon, word] = LOOKS[run.state]
  const value = workflow.inputs[run.id]
  const first = workflow.manifest.inputs?.[0]
  const input = first?.type === 'time' && typeof value === 'string' ? pageTime(value, timezone) :
    typeof value === 'number' ? pageNumber(value) : typeof value === 'boolean' ? value ? 'Yes' : 'No' :
    typeof value === 'string' ? value : Array.isArray(value) ? value.join(', ') : ''
  const waits = run.id === workflow.question ? 'Needs you' : 'Waiting for an answer'
  const steps = workflow.manifest.steps
  const step = steps.findIndex((one) => one.name === workflow.currentSteps[run.id])
  let sub = word
  if (isFailed(run) && run.failure) sub += `. ${run.failure}`
  if (run.state === 'parked') sub = run.requestLabel ? `${waits} · ${run.requestLabel}` : waits
  if (look === 'running' && step >= 0) sub = `Step ${step + 1} of ${steps.length}: ${workflowLabel(steps[step]!.name)}`
  if (run.state === 'finished' && workflow.results[run.id]) sub += `. ${workflow.results[run.id]}`
  const duration = ['finished', 'failed'].includes(run.state) && pageDuration((Date.parse(run.updatedAt) - Date.parse(run.createdAt)) / 1000)
  const cost = workflow.costs[run.id]
  return (
    <li>
      <span className={`wf-state wf-state--${look}`}><Icon size={16} aria-label={run.state === 'parked' ? waits : word} /></span>
      <div>
        <Link href={`/runs/${run.id}`}>{named}</Link>
        {first && input && <span className="wf-sub">{first.label || workflowLabel(first.name)}: {input}</span>}
        <span className={`wf-sub${run.state === 'failed' ? ' wf-bad' : ''}`}>{sub}</span>
      </div>
      <span className="wf-at">By {run.startedBy ? `a ${run.startedBy}` : run.username.split('@')[0]}</span>
      <span className="wf-num wf-took">{duration && `took ${duration}`}</span>
      <span className="wf-num">{cost != null && (cost > 0 || workflow.weekCost > 0) && money(cost)}</span>
    </li>
  )
}
