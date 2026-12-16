import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, CircleHelp, CircleX, Pencil, Trash2 } from 'lucide-react'
import { useRef, useState } from 'react'
import { Link, useLocation } from 'wouter'

import { api } from '../api/client'
import type { WorkflowDetail, WorkflowRun } from '../api/types'
import { Button } from '../components/Control'
import { Page } from '../components/Page'
import { StepList } from '../components/WorkflowParts'
import { eventWords, isFailed, LOOKS, STATE_NOTES, workflowLabel } from '../lib/workflows'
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
export function WorkflowPage({ name, isAdmin }: { name: string; isAdmin: boolean }) {
  // A start from the form reads each key under ['page', app] again, and this page's app is ''.
  const detail = useQuery({ queryKey: ['page', '', 'workflow', name], queryFn: () => api.readWorkflow(name), refetchInterval: 15_000 })
  return (
    <Page inset>
      <Link className="agents-crumb" href="/workflows"><ArrowLeft size={16} aria-hidden="true" />Workflows</Link>
      {detail.isPending && <p role="status">Loading the workflow…</p>}
      {detail.isError && <p role="alert">{detail.error.message} <Button onClick={() => void detail.refetch()}>Try again</Button></p>}
      {detail.data && <WorkflowBody workflow={detail.data} isAdmin={isAdmin} />}
    </Page>
  )
}

function WorkflowBody({ workflow, isAdmin }: { workflow: WorkflowDetail; isAdmin: boolean }) {
  const queryClient = useQueryClient()
  const [, navigate] = useLocation()
  const { absTimeCompact } = useFormatters()
  const remove = useRef<HTMLDialogElement>(null)
  const [shown, setShown] = useState(5)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const labels = useQuery({ queryKey: ['workflowEvents'], queryFn: api.listWorkflowEvents })
  const { manifest, runs } = workflow
  const label = workflowLabel(manifest.name)
  const latest = runs[0]
  const isLoaded = workflow.state !== 'new'
  const when = [
    workflow.schedule && `${cronWords(workflow.schedule)}${workflow.isPaused ? ' (paused)' : ''}`,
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
            <Link className="druks-button druks-button--compact" href={`/workflows/edit?file=${encodeURIComponent(workflow.file)}`}><Pencil size={16} aria-hidden="true" />Edit</Link>
            <Button size="compact" variant="danger" onClick={() => remove.current!.showModal()}><Trash2 size={16} aria-hidden="true" />Delete</Button>
          </div>
        )}
      </header>
      {error && <p className="mcp-error" role="alert">{error}</p>}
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
            <Link className="druks-button druks-button--compact" href={`/runs/${latest.id}`}>Open the run</Link>
            <Button size="compact" disabled={busy} onClick={() => void act(() => api.retryRun(latest.id))}>Try again</Button>
          </div>
        </section>
      )}
      <div className="wf-columns">
        <aside>
          {workflow.start && (
            <section className="druks-panel wf-card" aria-labelledby="start">
              <h2 id="start">Start it</h2>
              <div className="wf-form">
                <PagesContext.Provider value={{ app: '', pages: [], operations: workflow.operations }}>
                  <Blocks blocks={workflow.start.blocks} />
                </PagesContext.Provider>
                <p className="wf-note">You can also ask @Druks for it, in Chat or in Slack.</p>
              </div>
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
              {workflow.nextRuns.length > 0 && (
                <ul className="wf-next">
                  {workflow.nextRuns.map((at) => <li key={at}><span>{absTimeCompact(at)}</span><span>{timeAway(at)}</span></li>)}
                </ul>
              )}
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
                <div><dt>Services</dt><dd>{Object.entries(workflow.signIns).map(([slug, title]) => (
                  <a key={slug} className="druks-action-link" href={`/api/oauth/${slug}/connect?next=${encodeURIComponent(`/workflows/${manifest.name}`)}`}>Connect a {title} sign-in</a>
                ))}</dd></div>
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
              {runs.slice(0, shown).map((run) => <RunLine key={run.id} run={run} workflow={workflow} named={absTimeCompact(run.createdAt)} />)}
            </ul>
            {runs.length > shown && <div className="wf-more"><button type="button" className="wf-quiet" onClick={() => setShown(runs.length)}>Show more</button></div>}
          </section>
          <section className="druks-panel wf-card" aria-labelledby="steps">
            <h2 id="steps">What it does</h2>
            <StepList manifest={manifest} />
          </section>
        </div>
      </div>
      {workflow.file && (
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

/** A run: the first input of the workflow or else the time, what it waits on or why it
 * failed, who started it, how long it took, and its cost. */
function RunLine({ run, workflow, named }: { run: WorkflowRun; workflow: WorkflowDetail; named: string }) {
  const [look, Icon, word] = LOOKS[run.state]
  const value = workflow.inputs[run.id]
  const waits = run.id === workflow.question ? 'Waits for your answer' : 'Waits for an answer'
  const sub = isFailed(run) ? run.failure : run.state === 'parked' ? `${waits}: ${run.requestLabel}` : look === 'running' ? 'Running.' : ''
  return (
    <li>
      <span className={`wf-state wf-state--${look}`}><Icon size={16} aria-label={run.state === 'parked' ? waits : word} /></span>
      <div><Link href={`/runs/${run.id}`}>{value ? String(value) : named}</Link>{sub && <span className={`wf-sub${isFailed(run) ? ' wf-bad' : ''}`}>{sub}</span>}</div>
      <span className="wf-at">{relTimeFromIso(run.createdAt)}<span className="wf-sub">{run.username}{run.conversationId ? ' in Chat' : ''}</span></span>
      <span className="wf-num wf-took">{dur((Date.parse(run.updatedAt) - Date.parse(run.createdAt)) / 1000)}</span>
      <span className="wf-num">{money(workflow.costs[run.id] ?? 0)}</span>
    </li>
  )
}
