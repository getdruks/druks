import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { RefreshCw, Workflow } from 'lucide-react'
import { Link, useLocation, useSearch } from 'wouter'

import { api } from '../api/client'
import type { DashboardQuestion, DashboardRun, DashboardSection } from '../api/types'
import { appLabel, getAppUI } from '../apps/registry'
import { Select } from '../components/Control'
import { Page } from '../components/Page'
import { PageHeading } from '../components/PageHeading'
import { StartWorkflows } from '../components/WorkflowTable'
import { dashboardPoll, waitingQuery } from '../lib/dashboard'
import { workflowLabel } from '../lib/workflows'
import { httpUrl, initials, relTimeFromIso } from '../lib/format'
import { useFormatters } from '../lib/preferences'
import '../dashboard.css'

export function DashboardPage({ apps, isAdmin }: { apps: string[], isAdmin: boolean }) {
  const [, navigate] = useLocation()
  const app = new URLSearchParams(useSearch()).get('app') ?? ''
  const showWorkflows = !isAdmin && !app
  const workflows = useQuery({
    queryKey: ['page', '', 'workflows'],
    queryFn: api.listWorkflows,
    enabled: showWorkflows,
    ...dashboardPoll,
  })
  const counts = useQuery(waitingQuery)
  const overview = useQuery({
    queryKey: ['dashboard', 'overview', app],
    queryFn: () => api.dashboardOverview(app || undefined),
    placeholderData: keepPreviousData,
    ...dashboardPoll,
  })
  const { timezone } = useFormatters()
  const hour = Number(new Intl.DateTimeFormat('en', {
    timeZone: timezone, hour: 'numeric', hourCycle: 'h23',
  }).format(new Date()))
  const greeting = hour < 12 ? 'Good morning.' : hour < 18 ? 'Good afternoon.' : 'Good evening.'
  const data = counts.data && overview.data
  const error = overview.error ?? counts.error
  const questions = data?.questions ?? []
  const waiting = (app ? data?.needsYou.total : counts.data?.total) ?? 0
  const primary = data && (waiting ? 'needsYou' : data.failed.total ? 'failed' : data.running.total ? 'running' : null)
  const section = data && primary ? data[primary] : null
  const heading = primary === 'needsYou' ? 'Needs you' : primary === 'failed' ? 'Failed work' : 'Running work'
  const overflow = primary === 'needsYou' ? 'waiting' : primary === 'failed' ? 'failed' : 'running'
  const description = data ? (waiting
    ? `${waiting} ${waiting === 1 ? 'thing is' : 'things are'} waiting on you.`
    : data.failed.total
      ? `${data.failed.total} ${data.failed.total === 1 ? 'run failed' : 'runs failed'}.`
      : data.running.total
        ? `${data.running.total} ${data.running.total === 1 ? 'run is' : 'runs are'} running.`
        : app ? 'No current work for this app.' : 'Nothing needs you right now.') : undefined

  return (
    <Page inset className="dashboard">
      <PageHeading
        className="dashboard-heading"
        title={greeting}
        description={description}
        actions={
          <Select
            compact
            aria-label="Filter by app"
            value={app}
            onChange={(event) => navigate(event.target.value ? `/?app=${encodeURIComponent(event.target.value)}` : '/')}
          >
            <option value="">Everything</option>
            {apps.map((name) => <option key={name} value={name}>{appLabel(name)}</option>)}
            {app && !apps.includes(app) && <option value={app}>{appLabel(app)}</option>}
          </Select>
        }
      />
      {error && (
        <p className="dashboard-alert" role="alert">
          Could not refresh Dashboard. {error.message}{' '}
          {data ? 'This data is stale.' : 'No data is available.'}
          <button
            className="druks-button"
            disabled={overview.isFetching || counts.isFetching}
            onClick={() => {
              void overview.refetch()
              void counts.refetch()
            }}
          >
            <RefreshCw size={14} aria-hidden="true" /> Retry
          </button>
        </p>
      )}
      {!error && !data && <p role="status">Loading Dashboard…</p>}
      {data && <>
        {section ? (
          <section className="dashboard-primary" aria-label={heading}>
            {primary === 'needsYou' && questions.map((question, index) => (
              <QuestionCard key={question.id} question={question} isFirst={index === 0} />
            ))}
            {section.rows.map((row, index) => (
              <WorkCard key={row.run} row={row} isPending={primary === 'needsYou'} isFirst={index === 0 && !(primary === 'needsYou' && questions.length)} />
            ))}
            {section.total > section.rows.length && (
              <p className="dashboard-more">{section.total - section.rows.length} more {overflow}</p>
            )}
          </section>
        ) : <p className="dashboard-quiet">Your apps will put anything they need right here.</p>}
        <section className="dashboard-status" aria-label="Current status">
          <ul>
            {primary !== 'failed' && <StatusRow name="failed" section={data.failed} lastAt={data.lastFailedAt} />}
            {primary !== 'running' && <StatusRow name="running" section={data.running} lastAt={data.lastFinishedAt} />}
            {(primary === 'failed' || primary === 'running') && (
              <li className="dashboard-status-row dashboard-status-empty">
                <span className="dashboard-status-dot" aria-hidden="true" />
                <div><strong>No pending approvals</strong></div>
              </li>
            )}
          </ul>
        </section>
      </>}
      {showWorkflows && workflows.data && workflows.data.workflows.length > 0 && (
        <StartWorkflows rows={workflows.data.workflows} personal />
      )}
    </Page>
  )
}

function WorkCard({ row, isPending, isFirst }: { row: DashboardRun; isPending: boolean; isFirst: boolean }) {
  const isExternal = isPending && row.presentation === 'external'
  const destination = isExternal ? httpUrl(row.requestUrl) : runPath(row, isPending ? row.parkedAt! : undefined)
  const label = runLabel(row)
  const request = row.requestLabel || (row.presentation === 'in_app'
    ? (row.artifactTitle ? `Review: ${row.artifactTitle}` : 'Review')
    : 'Input requested')
  const isFailed = row.state === 'failed' || row.state === 'orphaned'
  const actionClass = `dashboard-action ${isPending && isFirst ? 'druks-button druks-button--primary' : 'druks-action-link'}`

  return (
    <article className={`dashboard-card${isFailed ? ' dashboard-card-failed' : ''}`} aria-label={label}>
      <span className="dashboard-app-mark" aria-hidden="true">
        {row.app ? appLabel(row.app).split(' ').slice(0, 2).map((word) => word[0]).join('') : <Workflow size={16} />}
      </span>
      <div className="dashboard-identity">
        <h2>{isPending ? request : label}</h2>
        {isPending && <p>{label}</p>}
        {isFailed && <p className="dashboard-failure">{row.failure || (row.state === 'orphaned'
          ? 'The workflow record is missing.' : 'No error detail was recorded.')}</p>}
        <p className="dashboard-meta">
          {row.app ? appLabel(row.app) : 'Workflow'} · {isPending ? 'asked' : 'updated'} <Age at={isPending ? row.parkedAt! : row.updatedAt} />
        </p>
      </div>
      {destination ? (isExternal ? (
        <a className={actionClass} href={destination} target="_blank" rel="noreferrer">Open</a>
      ) : (
        <Link className={actionClass} href={destination}>{isPending ? 'Review' : 'Open'}</Link>
      )) : (
        <span className="dashboard-unavailable">{isPending ? 'Review' : 'Run'} destination unavailable</span>
      )}
    </article>
  )
}

// A workflow of an App names its subject. The Workflows page names a workflow of a file by its file.
function runLabel(row: DashboardRun): string {
  return row.subjectKey || (row.app ? row.kind : workflowLabel(row.kind))
}

// The page of the subject of a run, or else the page of the run.
function runPath(row: DashboardRun, parkedAt?: string): string {
  const subject = row.subjectType && row.subjectId ? { type: row.subjectType, id: row.subjectId } : null
  return (subject && row.app && getAppUI(row.app)?.subjectPath?.(subject, { run: row.run, parkedAt })) || `/runs/${row.run}`
}

/** A question that an agent asked in one of the person's web chats. The answer goes in the chat. */
function QuestionCard({ question, isFirst }: { question: DashboardQuestion; isFirst: boolean }) {
  const agent = question.agent ?? 'The Bot'
  return (
    <article className="dashboard-card" aria-label={question.question}>
      <span className="dashboard-app-mark" aria-hidden="true">{initials(agent)}</span>
      <div className="dashboard-identity">
        <h2>{question.question}</h2>
        <p>{question.title ? `In your chat “${question.title}”` : `In your chat with ${agent}`}</p>
        <p className="dashboard-meta">{agent} · asked <Age at={question.askedAt} /></p>
      </div>
      <Link className={`dashboard-action ${isFirst ? 'druks-button druks-button--primary' : 'druks-action-link'}`} href={`/chat/${question.conversation}`}>Answer</Link>
    </article>
  )
}

function StatusRow({ name, section, lastAt }: {
  name: 'running' | 'failed'; section: DashboardSection; lastAt: string | null
}) {
  const labels = {
    failed: { total: `${section.total} failed`, empty: 'No current failures' },
    running: { total: `${section.total} running`, empty: 'Nothing running' },
  }
  const previews = section.rows.slice(0, 2)
  return (
    <li className={`dashboard-status-row dashboard-status-${section.total ? name : 'empty'}`}>
      <span className="dashboard-status-dot" aria-hidden="true" />
      <div>
        <strong>{section.total ? labels[name].total : labels[name].empty}</strong>
        {section.total > 0 && <p>
          {previews.map((row, index) => <span key={row.run}>{index > 0 && ' · '}<Link href={runPath(row)}>{runLabel(row)}</Link></span>)}
          {section.total > previews.length && ` and ${section.total - previews.length} more`}
        </p>}
        {section.total === 0 && lastAt && <p>
          {name === 'failed' ? 'Last failure' : 'Last run finished'} <Age at={lastAt} />
        </p>}
      </div>
    </li>
  )
}

function Age({ at }: { at: string }) {
  const { absTime } = useFormatters()
  return <time dateTime={at} title={absTime(at)}>{relTimeFromIso(at)}</time>
}
