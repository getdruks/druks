import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, CircleHelp, CircleX, Ellipsis, Pencil } from 'lucide-react'
import { useRef, useState } from 'react'
import { Link, useLocation } from 'wouter'

import { api } from '../api/client'
import type { Account, Block, Field, WorkflowDetail, WorkflowRun, WorkflowStart } from '../api/types'
import { Button } from '../components/Control'
import { Menu } from '../components/Menu'
import { Fields } from '../druksui/Fields'
import { listInputs } from '../druksui/fieldValues'
import { useAction, useFieldState } from '../druksui/Form'
import { Page } from '../components/Page'
import { StepList } from '../components/WorkflowParts'
import { connectionIdentity, toggleApp } from '../lib/connections'
import { connectPath, editPath, eventWords, isFailed, LIVE_NOTES, LOOKS, otherFilesNote, STATE_NOTES, workflowEventsQuery, workflowLabel } from '../lib/workflows'
import { Blocks } from '../druksui/Blocks'
import { GateControls } from '../druksui/GateControls'
import { PagesContext } from '../druksui/pages'
import { cronWords } from '../lib/cron'
import { dur, initials, money, relTimeFromIso, timeAway } from '../lib/format'
import { useFormatters } from '../lib/preferences'
import '../agents.css'
import '../workflows.css'

/** One workflow: the question that waits for the person, the form that starts it, when
 * it runs, its newest runs, and its steps. */
export function WorkflowPage({ name, account }: { name: string; account: Account }) {
  // A start from the form reads each key under ['page', app] again, and this page's app is ''.
  const detail = useQuery({ queryKey: ['page', '', 'workflow', name], queryFn: () => api.readWorkflow(name), refetchInterval: 15_000 })
  return (
    <Page inset>
      <Link className="agents-crumb" href="/workflows"><ArrowLeft size={16} aria-hidden="true" />Workflows</Link>
      {detail.isPending && <p role="status">Loading the workflow…</p>}
      {detail.isError && <p role="alert">{detail.error.message} <Button onClick={() => void detail.refetch()}>Try again</Button></p>}
      {detail.data && <WorkflowBody workflow={detail.data} account={account} />}
    </Page>
  )
}

function WorkflowBody({ workflow, account }: { workflow: WorkflowDetail; account: Account }) {
  const isAdmin = account.role === 'admin'
  const queryClient = useQueryClient()
  const [, navigate] = useLocation()
  const { absTimeCompact, timezone } = useFormatters()
  const remove = useRef<HTMLDialogElement>(null)
  const [menu, setMenu] = useState<HTMLButtonElement | null>(null)
  const closeMenu = () => setMenu(null)
  const [shown, setShown] = useState(5)
  const [busy, setBusy] = useState(false)
  const [isDeleting, setIsDeleting] = useState(false)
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
  const label = workflowLabel(manifest.name)
  const latest = runs[0]
  const isLoaded = workflow.state !== 'new'
  const when = [
    workflow.schedule && `${cronWords(workflow.schedule, workflow.timezone)}${workflow.isPaused ? ' (paused)' : ''}`,
    ...Object.keys(manifest.runs?.onEvent ?? {}).map((event) => eventWords([event], labels.data)),
    ...(manifest.runs?.onWorkflowFinished ?? []).map((other) => `After ${workflowLabel(other)}`),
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
          <p>{STATE_NOTES[workflow.state] ?? manifest.description}</p>
          <p className="wf-detail-meta">Last 7 days: {workflow.weekRuns} {workflow.weekRuns === 1 ? 'run' : 'runs'} · {money(workflow.weekCost)} · {workflow.weekPeople} {workflow.weekPeople === 1 ? 'person' : 'people'}</p>
        </div>
        {isAdmin && workflow.file && (
          <div className="agents-detail-actions">
            <Link className="druks-button druks-button--compact" href={editPath(workflow.file)}><Pencil size={16} aria-hidden="true" />Edit</Link>
            <Button size="compact" iconOnly variant="quiet" aria-label={`More for ${label}`} aria-expanded={Boolean(menu)} onClick={(event) => setMenu(menu ? null : event.currentTarget)}><Ellipsis size={16} aria-hidden="true" /></Button>
            {menu && <Menu anchor={menu} className="agents-menu" onClose={closeMenu}>
              <Link className="druks-button druks-button--quiet" href={`/workflows/new?duplicate=${encodeURIComponent(workflow.file)}`} onClick={closeMenu}>Duplicate</Link>
              <Button variant="danger" onClick={() => { closeMenu(); remove.current!.showModal() }}>Delete</Button>
            </Menu>}
          </div>
        )}
      </header>
      {error && <p className="mcp-error" role="alert">{error}</p>}
      {isDeleting && <p role="status">Deleting the workflow. This takes a moment…</p>}
      {workflow.question && (
        <section className="druks-panel wf-ask" aria-labelledby="question">
          <header>
            <span className="wf-mark wf-mark--waits" aria-hidden="true"><CircleHelp size={18} /></span>
            <h2 id="question">Waits for your answer</h2>
          </header>
          <GateControls run={workflow.question} onAnswer={() => void queryClient.invalidateQueries({ queryKey: ['page', ''] })} />
        </section>
      )}
      {!workflow.question && latest && isFailed(latest) && (
        <section className="druks-panel wf-callout" role="alert">
          <CircleX size={20} aria-hidden="true" />
          <div><strong>The last run failed</strong><p>{latest.failure}</p></div>
          <div>
            {workflow.reconnect
              ? <a className="druks-button druks-button--primary druks-button--compact" href={connectPath(workflow.reconnect.slug, manifest.name)}>Sign in to {workflow.reconnect.title}</a>
              : <Link className="druks-button druks-button--compact" href={`/runs/${latest.id}`}>Open the run</Link>}
            <Button size="compact" disabled={busy} onClick={() => void act(() => api.retryRun(latest.id))}>Try again</Button>
          </div>
        </section>
      )}
      <div className="wf-columns">
        <aside>
          {workflow.start && (
            <section className="druks-panel wf-card" aria-labelledby="start">
              <PagesContext.Provider value={{ app: '', pages: [], operations: workflow.operations }}>
                {form ? <StartForm workflow={workflow} form={form} /> : <>
                  <h2 id="start">Start it</h2>
                  <Blocks blocks={workflow.start.blocks} />
                </>}
              </PagesContext.Provider>
            </section>
          )}
          {when.length > 0 && (
            <section className="druks-panel wf-card" aria-labelledby="when">
              <div className="wf-card-head">
                <h2 id="when">When it runs</h2>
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
                <p className="wf-note" id="next-runs">Next runs in your timezone ({timezone})</p>
                <ul className="wf-next" aria-labelledby="next-runs">
                  {workflow.nextRuns.map((at) => <li key={at}><span>{absTimeCompact(at)}</span><span>{timeAway(at)}</span></li>)}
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
            <h2 id="setup">Setup</h2>
            <dl className="wf-setup">
              <div><dt>Agent</dt><dd>{workflow.agent ? <span className="wf-person"><span className="druks-avatar druks-avatar--small" aria-hidden="true">{initials(workflow.agent)}</span><span>{workflow.agent}</span></span> : 'None'}</dd></div>
              {Object.keys(workflow.signIns).length > 0 && (
                <div><dt>Services</dt><dd>{Object.entries(workflow.signIns).map(([slug, title]) => {
                  const input = manifest.inputs?.find((one) => one.type === slug)
                  const field = form && listInputs(form.fields).find((one) => one.name === input?.name)
                  return field?.field === 'select'
                    ? <span key={slug}>{title}{field.options.length > 0 && <small>With your sign-in</small>}</span>
                    : <SignIns key={slug} slug={slug} title={title} name={manifest.name} busy={busy} act={act} />
                })}</dd></div>
              )}
              {workflow.file && <div><dt>File</dt><dd><code>{workflow.file}</code>{workflow.changedAt && <small>Changed {relTimeFromIso(workflow.changedAt)}</small>}</dd></div>}
            </dl>
          </section>
        </aside>
        <div>
          <section className="druks-panel wf-card" aria-labelledby="runs">
            <div className="wf-card-head"><h2 id="runs">Recent runs</h2></div>
            {runs.length === 0 && <p className="wf-note">No runs yet.</p>}
            <ul className="wf-runs">
              {listed.map((run) => <RunLine key={run.id} run={run} workflow={described} named={absTimeCompact(run.createdAt)} username={account.username} />)}
            </ul>
            {(older.isLoading || older.isFetchingNextPage) && <p role="status">Loading runs…</p>}
            {older.isError && <p role="alert">Could not load the runs. <Button onClick={() => void (older.isFetchNextPageError ? older.fetchNextPage() : older.refetch())}>Try again</Button></p>}
            {hasMore && !older.isLoading && !older.isFetchingNextPage && !older.isError && <div className="wf-more"><button type="button" className="wf-quiet" onClick={() => {
              if (shown < runs.length) setShown(runs.length)
              else if (!isOlderShown) setIsOlderShown(true)
              else void older.fetchNextPage()
            }}>Show more</button></div>}
          </section>
          <section className="druks-panel wf-card" aria-labelledby="steps">
            <h2 id="steps">What it does</h2>
            <StepList manifest={manifest} stepFiles={workflow.stepFiles} />
          </section>
        </div>
      </div>
      {isAdmin && workflow.file && (
        <dialog ref={remove} className="druks-dialog agents-dialog agents-dialog--small" role="alertdialog" aria-labelledby="delete-title">
          <header className="agents-dialog-head"><div><h2 id="delete-title">Delete {label}?</h2><p>You cannot undo this.</p></div></header>
          <div className="agents-dialog-body">
            <ul className="wf-delete">
              <li>Its file is deleted: <code>{workflow.file}</code></li>
              {isLoaded && <li>{(workflow.otherChangedFiles ? LIVE_NOTES : STATE_NOTES).removed}</li>}
              {workflow.otherChangedFiles?.length ? <li>{otherFilesNote(workflow.otherChangedFiles)}</li> : null}
              <li>Its past runs are kept.</li>
            </ul>
          </div>
          <footer className="agents-dialog-foot">
            <span />
            <div>
              <Button autoFocus onClick={() => remove.current!.close()}>Cancel</Button>
              <Button variant="danger" disabled={busy} onClick={() => void act(
                // The dialog closes first, so that the page shows an error of the delete.
                () => {
                  remove.current!.close()
                  // With an app server, the delete installs the folder, which takes seconds.
                  setIsDeleting(true)
                  return api.deleteWorkflowFile(workflow.file!).finally(() => setIsDeleting(false))
                },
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
        <a className="druks-action-link" href={connectPath(service, workflow.manifest.name)}>Connect a {workflow.signIns[service]} sign-in</a>}
    </div>
  }

  return <>
    <header className="wf-card-head">
      <h2 id="start">Start it</h2>
      {workflow.lastInputs && <button className="wf-quiet" type="button" onClick={() => fill(lastValues(fields, workflow.lastInputs!))}>Use my last inputs</button>}
    </header>
    <form className="wf-form" onSubmit={(event) => {
      event.preventDefault()
      setStarted(null)
      void run.call(action, values)
    }}>
      {fields.filter((field) => !optional.has(field.name)).map(input)}
      {extra.length > 0 && <details>
        <summary>{extra.map((field, index) => index ? field.label.toLowerCase() : field.label).join(', ')} (optional)</summary>
        <div className="wf-form">{extra.map(input)}</div>
      </details>}
      <Button type="submit" variant="primary" disabled={run.blocked}>Start</Button>
      {started
        ? <Link className="druks-action-link" href={`/runs/${started.id}`}>Open the run</Link>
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
  if (services.data && !connections.length) return <a className="druks-action-link" href={connectPath(slug, name)}>Connect a {title} sign-in</a>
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

/** A run: the first input of the workflow or else the time, what it waits on or why it
 * failed, what or who started it, how long it took, and its cost. */
function RunLine({ run, workflow, named, username }: { run: WorkflowRun; workflow: WorkflowDetail; named: string; username: string }) {
  const [look, Icon, word] = LOOKS[run.state]
  const value = workflow.inputs[run.id]
  const waits = run.id === workflow.question ? 'Waits for your answer' : 'Waits for an answer'
  const steps = workflow.manifest.steps
  const step = steps.findIndex((one) => one.name === workflow.currentSteps[run.id])
  let sub = ''
  if (isFailed(run)) sub = `Failed. ${run.failure ?? ''}`
  if (run.state === 'parked') sub = `${waits}: ${run.requestLabel}`
  if (look === 'running') sub = step < 0 ? 'Running.' : `Running. Step ${step + 1} of ${steps.length}, ${workflowLabel(steps[step]!.name)}`
  if (run.state === 'finished') sub = `Finished. ${workflow.results[run.id] ?? ''}`
  const person = run.username === username ? 'you' : run.username
  return (
    <li>
      <span className={`wf-state wf-state--${look}`}><Icon size={16} aria-label={run.state === 'parked' ? waits : word} /></span>
      <div><Link href={`/runs/${run.id}`}>{value == null ? named : String(value)}</Link>{sub && <span className={`wf-sub${isFailed(run) ? ' wf-bad' : ''}`}>{sub}</span>}</div>
      <span className="wf-at">{relTimeFromIso(run.createdAt)}<span className="wf-sub">started by {run.startedBy ? `a ${run.startedBy}` : person}</span></span>
      <span className="wf-num wf-took">{dur((Date.parse(run.updatedAt) - Date.parse(run.createdAt)) / 1000)}</span>
      <span className="wf-num">{money(workflow.costs[run.id] ?? 0)}</span>
    </li>
  )
}
