import { useQuery } from '@tanstack/react-query'
import { ChevronRight, CircleHelp, CircleX, FileWarning, Plus, Search, Workflow } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { Link } from 'wouter'

import { api } from '../api/client'
import type { WorkflowRow } from '../api/types'
import { Button } from '../components/Control'
import { Page } from '../components/Page'
import { PageHeading } from '../components/PageHeading'
import { RunBars, RunStateLabel, StartWhen } from '../components/WorkflowParts'
import { EXAMPLES, isFailed, STATE_NOTES, workflowLabel } from '../lib/workflows'
import { initials, relTimeFromIso } from '../lib/format'
import '../agents.css'
import '../workflows.css'

const editPath = (file: string) => `/workflows/edit?file=${encodeURIComponent(file)}`

/** The workflows that belong to no app. An admin gets each file of the manifests folder, and
 * each other account the workflows that it can start. */
export function WorkflowsPage({ isAdmin }: { isAdmin: boolean }) {
  const listed = useQuery({ queryKey: ['page', '', 'workflows'], queryFn: api.listWorkflows })
  const [search, setSearch] = useState('')
  const workflows = listed.data?.workflows ?? []
  const invalid = [...(listed.data?.invalid ?? []), ...workflows.filter((row) => row.state === 'invalid').map((row) => row.file!)]
  const shown = workflows.filter((row) => `${row.manifest.name} ${row.manifest.description ?? ''}`.toLowerCase().includes(search.toLowerCase()))
  const attention = [
    ...workflows.filter((row) => row.question).map((row) => ({
      key: row.question!, look: 'waits', Icon: CircleHelp, name: workflowLabel(row.manifest.name), href: `/workflows/${row.manifest.name}`, action: 'Answer',
      what: <><b>Waits for your answer</b> · {relTimeFromIso(row.runs.find((run) => run.id === row.question)?.updatedAt)}</>,
    })),
    ...workflows.flatMap((row) => row.runs.slice(0, 1).filter((run) => !row.question && isFailed(run)).map((run) => ({
      key: run.id, look: 'failed', Icon: CircleX, name: workflowLabel(row.manifest.name), href: `/runs/${run.id}`, action: 'Open the run',
      what: <><b>Failed</b> · {run.failure ?? relTimeFromIso(run.updatedAt)}</>,
    }))),
    ...invalid.map((file) => ({
      key: file, look: 'failed', Icon: FileWarning, name: file, href: editPath(file), action: 'Fix the file',
      what: <><b>Not valid</b> · Druks cannot start again until you fix this file.</>,
    })),
  ]
  const isEmpty = listed.isSuccess && !workflows.length && !invalid.length
  return (
    <Page inset header={
      <PageHeading
        className="agents-heading"
        title="Workflows"
        description="Each workflow does one job, the same way every time. Open one to start it or to see its runs."
        icon={<Workflow aria-hidden="true" />}
        actions={listed.isSuccess && !isEmpty && (
          <>
            <label className="druks-field druks-field--compact agents-search">
              <Search size={16} aria-hidden="true" />
              <input type="search" aria-label="Search workflows" placeholder="Search workflows" value={search} onChange={(event) => setSearch(event.target.value)} />
            </label>
            {isAdmin && <Link className="druks-button druks-button--primary druks-button--compact" href="/workflows/new"><Plus size={16} aria-hidden="true" />New workflow</Link>}
          </>
        )}
      />
    }>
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
                <Link className="druks-button druks-button--compact" href={href}>{action}</Link>
              </li>
            ))}
          </ul>
        </section>
      )}
      {workflows.length > 0 && (isAdmin ? (
        <WorkflowTable id="all" title="All workflows" rows={shown} columns={[['Workflow', 34.5], ['When it runs', 22.5], ['Agent', 15], ['Latest run', 16.5], ['Last runs', 8.5]]} cells={(row) => [
          <td key="when"><StartWhen manifest={row.manifest} schedule={row.schedule} isPaused={row.isPaused} /></td>,
          <td key="agent">{row.agent && <span className="wf-person"><span className="druks-avatar druks-avatar--small" aria-hidden="true">{initials(row.agent)}</span><span>{row.agent}</span></span>}</td>,
          <LatestRun key="latest" row={row} />,
          <td key="bars"><RunBars runs={row.runs} /></td>,
        ]} />
      ) : (
        <WorkflowTable id="yours" title="Start a workflow" rows={shown} columns={[['Workflow', 52], ['Inputs', 24], ['Latest run', 20.5]]} cells={(row) => [
          <td key="inputs">{row.manifest.inputs?.map((input) => input.label ?? workflowLabel(input.name)).join(', ') || 'None'}</td>,
          <LatestRun key="latest" row={row} />,
        ]} />
      ))}
    </Page>
  )
}

function LatestRun({ row }: { row: WorkflowRow }) {
  return <td><RunStateLabel run={row.runs[0]} question={row.question} />{row.runs[0] && <span className="wf-sub">{relTimeFromIso(row.runs[0].updatedAt)}</span>}</td>
}

/** A table whose whole row opens the workflow. On a phone, each row is a list item. */
function WorkflowTable({ id, title, rows, columns, cells }: {
  id: string, title: string, rows: WorkflowRow[], columns: [string, number][], cells: (row: WorkflowRow) => ReactNode[]
}) {
  return (
    <section className="wf-group" aria-labelledby={id}>
      <header className="wf-group-head"><h2 id={id}>{title} <span>{rows.length}</span></h2></header>
      <div className="wf-table-box">
        <table className={`wf-table wf-table--${id}`} aria-labelledby={id}>
          <thead><tr>{columns.map(([name, width]) => <th key={name} scope="col" style={{ width: `${width}%` }}>{name}</th>)}<th scope="col" style={{ width: '3%' }}><span className="wf-hidden">Open</span></th></tr></thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.file ?? row.manifest.name}>
                <th scope="row">
                  <Link className="wf-name" href={`/workflows/${row.manifest.name}`}>{workflowLabel(row.manifest.name)}</Link>
                  <span className="wf-does">{STATE_NOTES[row.state] ?? row.manifest.description}</span>
                </th>
                {cells(row)}
                <td><ChevronRight size={16} aria-hidden="true" /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <ul className="wf-plist">
        {rows.map((row) => (
          <li key={row.file ?? row.manifest.name}>
            <div>
              <Link className="wf-name" href={`/workflows/${row.manifest.name}`}>{workflowLabel(row.manifest.name)}</Link>
              <div className="wf-facts">
                <RunStateLabel run={row.runs[0]} question={row.question} />
                <StartWhen manifest={row.manifest} schedule={row.schedule} isPaused={row.isPaused} />
              </div>
            </div>
            <ChevronRight size={16} aria-hidden="true" />
          </li>
        ))}
      </ul>
    </section>
  )
}

/** The examples of a new workflow, each a link that opens the editor with its file. */
export function ExampleCards({ current }: { current?: string }) {
  return (
    <div className="wf-examples">
      {EXAMPLES.map(({ Icon, title, text }) => (
        <Link key={title} className="druks-choice-card" href={`/workflows/new?example=${encodeURIComponent(title)}`} aria-current={current === title || undefined}>
          <Icon aria-hidden="true" />
          <span className="druks-choice-card__title">{title}</span>
          <span className="druks-choice-card__text">{text}</span>
        </Link>
      ))}
    </div>
  )
}
