import { useQuery } from '@tanstack/react-query'
import { Plus, Search, Waypoints, Workflow } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'wouter'

import { api } from '../api/client'
import { Button } from '../components/Control'
import { Page } from '../components/Page'
import { PageHeading } from '../components/PageHeading'
import { WorkflowMap } from '../components/WorkflowMap'
import { ExampleCards, RunBars, StartWhen } from '../components/WorkflowParts'
import { LatestRun, StartWorkflows, WorkflowTable } from '../components/WorkflowTable'
import { workflowMapQuery } from '../lib/workflows'
import { initials } from '../lib/format'
import '../agents.css'
import '../workflows.css'

export function WorkflowSearch({ label, value, onChange }: {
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
  const [search, setSearch] = useState('')
  const workflows = listed.data?.workflows ?? []
  const shown = workflows.filter((row) => `${row.manifest.name} ${row.manifest.description ?? ''}`.toLowerCase().includes(search.toLowerCase()))
  const isEmpty = listed.isSuccess && !workflows.length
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
    </Page>
  )
}
