import { useQuery } from '@tanstack/react-query'
import { CircleHelp, CircleX, FileWarning, Plus, Radar, Search, Waypoints, Workflow } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'wouter'

import { api } from '../api/client'
import { Button } from '../components/Control'
import { Page } from '../components/Page'
import { PageHeading } from '../components/PageHeading'
import { WorkflowMap } from '../components/WorkflowMap'
import { ExampleCards, RunBars, StartWhen } from '../components/WorkflowParts'
import { LatestRun, StartWorkflows, WorkflowTable } from '../components/WorkflowTable'
import { cronWords } from '../lib/cron'
import { connectPath, editPath, isFailed, watcherPath, workflowEventsQuery, workflowLabel, workflowMapQuery } from '../lib/workflows'
import { initials, relTimeFromIso } from '../lib/format'
import '../agents.css'
import '../workflows.css'

function WorkflowSearch({ label, value, onChange }: {
  label: string, value: string, onChange: (value: string) => void
}) {
  return (
    <label className="druks-field druks-field--compact agents-search">
      <Search size={16} aria-hidden="true" />
      <input type="search" aria-label={label} placeholder={label} value={value} onChange={(event) => onChange(event.target.value)} />
    </label>
  )
}

export function MapPage() {
  const map = useQuery(workflowMapQuery)
  const [search, setSearch] = useState('')
  return (
    <Page inset className="wf-page" header={
      <PageHeading
        className="agents-heading"
        title="Map"
        description="Before a change, see what it reaches. Click one to see its lines."
        icon={<Waypoints aria-hidden="true" />}
        actions={<WorkflowSearch label="Search the map" value={search} onChange={setSearch} />}
      />
    }>
      {map.isPending && <p role="status">Loading the map…</p>}
      {map.isError && <p role="alert">{map.error.message} <Button onClick={() => void map.refetch()}>Try again</Button></p>}
      {map.data && <WorkflowMap parts={map.data} search={search} />}
    </Page>
  )
}

/** The workflows that belong to no app. An admin gets each file of the manifests folder, and
 * each other account the workflows that it can start. */
export function WorkflowsPage({ isAdmin }: { isAdmin: boolean }) {
  const listed = useQuery({ queryKey: ['page', '', 'workflows'], queryFn: api.listWorkflows })
  const map = useQuery({ ...workflowMapQuery, enabled: isAdmin })
  const events = useQuery({ ...workflowEventsQuery, enabled: isAdmin })
  const parts = isAdmin ? Object.values(map.data ?? {}) : []
  const [search, setSearch] = useState('')
  const workflows = listed.data?.workflows ?? []
  const watchers = Object.entries(events.data ?? {}).filter(([name, event]) =>
    event.watcher && `${event.label ?? name} ${event.service}`.toLowerCase().includes(search.toLowerCase()))
  const invalid = new Set([...(listed.data?.invalid ?? []),
    ...workflows.filter((row) => row.state === 'invalid').map((row) => row.file!),
    ...parts.filter((part) => part.problems).map((part) => part.file!),
  ])
  const shown = workflows.filter((row) => `${row.manifest.name} ${row.manifest.description ?? ''}`.toLowerCase().includes(search.toLowerCase()))
  const attention = [
    ...workflows.filter((row) => row.question).map((row) => ({
      key: row.question!, look: 'waits', Icon: CircleHelp, name: workflowLabel(row.manifest.name), href: `/workflows/${row.manifest.name}`, action: 'Answer',
      what: <><b>Waits for your answer.</b> {row.runs.find((run) => run.id === row.question)?.requestLabel} · {relTimeFromIso(row.runs.find((run) => run.id === row.question)?.updatedAt)}</>,
    })),
    ...workflows.flatMap((row) => row.runs.slice(0, 1).filter((run) => !row.question && isFailed(run)).map((run) => ({
      key: run.id, look: 'failed', Icon: CircleX, name: workflowLabel(row.manifest.name), href: row.reconnect ? connectPath(row.reconnect.slug, row.manifest.name) : `/runs/${run.id}`,
      action: row.reconnect ? `Sign in to ${row.reconnect.title}` : 'Open the run',
      what: <><b>Failed.</b> {run.failure} · {relTimeFromIso(run.updatedAt)}</>,
    }))),
    ...[...invalid].map((file) => {
      const part = parts.find((one) => one.file === file)
      const editable = !part || ['Workflow', 'Step'].includes(part.kind)
      return {
        key: file, look: 'failed', Icon: FileWarning, name: part?.title ?? file,
        href: editPath(file), action: editable ? 'Fix the file' : 'Open the file',
        what: <><b>Not valid.</b> {file} has {part?.problems === 1 ? '1 problem' : `${part?.problems ?? 'some'} problems`}. Druks cannot start again until you fix it</>,
      }
    }),
    ...parts.filter((part) => part.isIdle).map((part) => ({
      key: part.file!, look: 'failed', Icon: Radar, name: part.title, href: editPath(part.file!), action: 'Open the file',
      what: <><b>Does not run.</b> This watcher has the event <code>{part.event}</code>, and no workflow or record takes it</>,
    })),
  ]
  const isEmpty = listed.isSuccess && !workflows.length && !attention.length
  return (
    <Page inset className="wf-page" header={
      <PageHeading
        className="agents-heading"
        title="Workflows"
        description="Each workflow does one job, the same way every time. Open one to start it or to see its runs."
        icon={<Workflow aria-hidden="true" />}
        actions={listed.isSuccess && !isEmpty && (
          <>
            <WorkflowSearch label="Search workflows" value={search} onChange={setSearch} />
            {isAdmin && <Link className="druks-button druks-button--primary druks-button--compact" href="/workflows/new"><Plus size={16} aria-hidden="true" />New workflow</Link>}
          </>
        )}
      />
    }>
      {isAdmin && map.isError && <p role="alert">{map.error.message} <Button onClick={() => void map.refetch()}>Try again</Button></p>}
      {listed.isPending && <p role="status">Loading workflows…</p>}
      {listed.isError && <p role="alert">Could not load the workflows. <Button onClick={() => void listed.refetch()}>Try again</Button></p>}
      {isEmpty && (
        <div className="druks-empty-state agents-empty wf-empty">
          <span className="druks-avatar druks-avatar--large" aria-hidden="true"><Workflow size={26} /></span>
          <h2>No workflows yet</h2>
          <p>A workflow does the same steps each time, when you start it, on a schedule, or when something happens.</p>
          {isAdmin && (
            <div className="agents-examples">
              <Link className="druks-button druks-button--primary" href="/workflows/new"><Plus size={16} aria-hidden="true" />New workflow</Link>
              <ExampleCards />
            </div>
          )}
        </div>
      )}
      {attention.length > 0 && (
        <section className="wf-group" aria-labelledby="attention">
          <header className="wf-group-head"><h2 id="attention">Needs attention <span>{attention.length}</span></h2></header>
          <ul className="wf-attention">
            {attention.map(({ key, look, Icon, name, href, action, what }) => (
              <li key={key}>
                <span className={`wf-mark wf-mark--${look}`} aria-hidden="true"><Icon size={18} /></span>
                <div><strong>{name}</strong><p className={`wf-what wf-what--${look}`}>{what}</p></div>
                {href.startsWith('/api/')
                  ? <a className="druks-button druks-button--compact" href={href}>{action}</a>
                  : <Link className="druks-button druks-button--compact" href={href}>{action}</Link>}
              </li>
            ))}
          </ul>
        </section>
      )}
      {workflows.length > 0 && (isAdmin ? (
        <WorkflowTable id="all" rows={shown} columns={[['Workflow', 34.5], ['When it runs', 22.5], ['Agent', 15], ['Latest run', 16.5], ['Last runs', 8.5]]} cells={(row) => [
          <td key="when"><StartWhen manifest={row.manifest} schedule={row.schedule} isPaused={row.isPaused} isAdmin /></td>,
          <td key="agent">{row.agent && <span className="wf-person"><span className="druks-avatar druks-avatar--small" aria-hidden="true">{initials(row.agent)}</span><span>{row.agent}</span></span>}</td>,
          <LatestRun key="latest" row={row} />,
          <td key="bars"><RunBars runs={row.runs} /></td>,
        ]} />
      ) : (
        <StartWorkflows rows={shown} />
      ))}
      {watchers.length > 0 && (
        <section className="wf-group" aria-labelledby="watchers">
          <header className="wf-group-head"><h2 id="watchers">Watchers <span>{watchers.length}</span></h2></header>
          <ul className="wf-attention">
            {watchers.map(([name, event]) => (
              <li key={name}>
                <span className="wf-mark" aria-hidden="true"><Radar size={18} /></span>
                <div><strong>{event.label ?? name}</strong><p className="wf-what">{event.service} · {cronWords(event.schedule!)}</p></div>
                <Link className="druks-button druks-button--compact" href={event.watcher!.isEditable ? editPath(event.watcher!.file!) : watcherPath(event.watcher!.name)}>Open</Link>
              </li>
            ))}
          </ul>
        </section>
      )}
    </Page>
  )
}
