import { ChevronRight } from 'lucide-react'
import type { ReactNode } from 'react'
import { Link } from 'wouter'

import type { WorkflowRow } from '../api/types'
import { relTimeFromIso } from '../lib/format'
import { STATE_NOTES, workflowLabel } from '../lib/workflows'
import { RunStateLabel, StartWhen } from './WorkflowParts'
import '../workflows.css'

/** The workflows that a person starts. With ``personal``, each row has their own last run. */
export function StartWorkflows({ rows, personal = false }: { rows: WorkflowRow[], personal?: boolean }) {
  const shown = personal ? rows.map((row) => ({ ...row, runs: row.yourLastRun ? [row.yourLastRun] : [] })) : rows
  return <WorkflowTable id="yours" title="Start a workflow" rows={shown} columns={[['Workflow', 52], ['Inputs', 24], [personal ? 'Your last run' : 'Latest run', 20.5]]} cells={(row) => [
    <td key="inputs">{row.manifest.inputs?.map((input) => (input.label ?? workflowLabel(input.name)) + (input.optional ? ' (optional)' : '')).join(', ') || 'None'}</td>,
    <LatestRun key="latest" row={row} />,
  ]} />
}

export function LatestRun({ row }: { row: WorkflowRow }) {
  return <td><RunStateLabel run={row.runs[0]} question={row.question} />{row.runs[0] && <span className="wf-sub">{relTimeFromIso(row.runs[0].updatedAt)}</span>}</td>
}

/** A table whose whole row opens the workflow. On a phone, each row is a list item. */
export function WorkflowTable({ id, title, rows, columns, cells }: {
  id: string, title?: string, rows: WorkflowRow[], columns: [string, number][], cells: (row: WorkflowRow) => ReactNode[]
}) {
  // A table with no title of its own is the table of the page.
  const label = title ? { 'aria-labelledby': id } : { 'aria-label': 'Workflows' }
  return (
    <section className="wf-group" {...label}>
      {title && <header className="wf-group-head"><h2 id={id}>{title} <span>{rows.length}</span></h2></header>}
      <div className="wf-table-box">
        <table className={`wf-table wf-table--${id}`} {...label}>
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
                <StartWhen manifest={row.manifest} schedule={row.schedule} isPaused={row.isPaused} isAdmin={id === 'all'} />
              </div>
            </div>
            <ChevronRight size={16} aria-hidden="true" />
          </li>
        ))}
      </ul>
    </section>
  )
}
