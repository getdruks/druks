import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronRight, CircleCheck, CircleDashed, CircleX, Radar, X } from 'lucide-react'
import { Fragment, useEffect, useRef, useState } from 'react'
import { Link } from 'wouter'

import { api } from '../api/client'
import type { WatcherRow } from '../api/types'
import { appHome, appLabel } from '../apps/registry'
import { Button } from '../components/Control'
import { Page } from '../components/Page'
import { PageHeading } from '../components/PageHeading'
import { cronWords } from '../lib/cron'
import { dashboardPoll } from '../lib/dashboard'
import { absDay, calendarDaysSince, relTimeFromIso, secondsSince, secondsUntil } from '../lib/format'
import { useTimezone } from '../lib/preferences'
import { editPath, uncapitalize, watcherPath, workflowLabel } from '../lib/workflows'
import { WorkflowSearch } from './WorkflowsPage'
import '../agents.css'
import '../workflows.css'

const watchersKey = ['page', '', 'watchers']
const relativeTime = new Intl.RelativeTimeFormat('en')

function targetTitle(target: WatcherRow['targets'][number]) {
  if (target.kind === 'Workflow') return workflowLabel(target.name)
  const app = appLabel(target.name)
  return target.label ? `${app} · ${target.label}` : app
}

function pollTime(at: string) {
  const seconds = secondsUntil(at)
  if (seconds <= 0 && seconds > -60) return 'just now'
  const minutes = Math.ceil(seconds / 60)
  if (Math.abs(minutes) < 60) return relativeTime.format(minutes, 'minute')
  if (Math.abs(minutes) < 1440) return relativeTime.format(Math.trunc(minutes / 60), 'hour')
  return relativeTime.format(Math.trunc(minutes / 1440), 'day')
}

function pollFailure({ latestPoll, service }: WatcherRow) {
  return latestPoll?.failureCode === 'service_not_connected' ? `${service} is not connected` : latestPoll?.failure
}

function LatestPoll({ watcher, username }: { watcher: WatcherRow, username: string }) {
  const timeZone = useTimezone()
  const { latestPoll, pausedAt, pausedBy } = watcher
  if (watcher.isPaused) {
    const who = pausedBy === username ? 'you' : pausedBy
    let when = null
    if (pausedAt) {
      const date = new Date(pausedAt)
      const days = calendarDaysSince(date, timeZone)
      if (secondsSince(pausedAt) < 60) when = 'just now'
      else if (days < 1) when = relTimeFromIso(pausedAt)
      else if (days < 7) when = date.toLocaleDateString('en-GB', { timeZone, weekday: 'long' })
      else when = absDay(pausedAt, timeZone)
    }
    return <>
      <span className="wf-state wf-state--none"><CircleDashed size={16} aria-hidden="true" />Paused</span>
      <span className="wf-sub">{[who && `by ${who}`, when].filter(Boolean).join(', ')}</span>
    </>
  }
  if (watcher.isIdle || !latestPoll) {
    return <span className="wf-state wf-state--none"><CircleDashed size={16} aria-hidden="true" />{watcher.isIdle ? 'Does not run' : 'No polls yet'}</span>
  }
  const { isFailed, updatedAt } = latestPoll
  const failure = pollFailure(watcher)
  return <>
    {isFailed
      ? <span className="wf-state wf-state--failed"><CircleX size={16} aria-hidden="true" />Failed</span>
      : <span className="wf-state wf-state--finished"><CircleCheck size={16} aria-hidden="true" />Polled</span>}
    <span className="wf-sub">{failure && `${failure} · `}{relTimeFromIso(updatedAt)}</span>
  </>
}

function WatcherWindow({ watcher, onClose }: { watcher: WatcherRow, onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const client = useQueryClient()
  const { name, targets, isIdle, isPaused, latestPoll, nextPollAt } = watcher
  const failure = pollFailure(watcher)
  const change = useMutation({
    mutationFn: () => api.updateAppSettings({ workflowSettings: { [name]: { schedule_enabled: isPaused } } }),
    onSuccess: () => client.invalidateQueries({ queryKey: watchersKey }),
  })
  useEffect(() => { dialog.current!.showModal() }, [])

  const starts = targets.map((target, index) => {
    const href = target.kind === 'Workflow' ? `/workflows/${target.name}`
      : target.label ? `/apps/${target.name}/settings/details` : appHome(target.name)
    return <Fragment key={index}>
      {index > 0 && (index === targets.length - 1 ? ' and ' : ', ')}
      <Link className="druks-action-link" href={href}>{targetTitle(target)}</Link>
    </Fragment>
  })

  return (
    <dialog ref={dialog} className="druks-dialog agents-dialog agents-dialog--small wf-alarm nv-watch" aria-labelledby="watcher" onClose={onClose}>
      <header className="agents-dialog-head">
        <div>
          <h2 id="watcher">{workflowLabel(name)}</h2>
          {isIdle ? <p>Does not run</p> : (
            <p>Polls {watcher.service} {uncapitalize(cronWords(watcher.schedule))}{starts.length > 0 && <>, and starts {starts}</>}.</p>
          )}
        </div>
        <Button variant="quiet" size="compact" iconOnly aria-label="Close" title="Close" onClick={onClose}><X size={16} aria-hidden="true" /></Button>
      </header>
      <div className="agents-dialog-body">
        {isIdle && !starts.length && <p className="wf-state--failed">Nothing takes its event</p>}
        {!isIdle && (
          <dl>
            <div><dt>Next poll</dt><dd>{isPaused ? 'Paused' : nextPollAt ? pollTime(nextPollAt) : 'None'}</dd></div>
            <div><dt>Latest poll</dt><dd>
              {latestPoll ? <>
                {pollTime(latestPoll.updatedAt)}
                <p>{latestPoll.isFailed ? <><b>Failed.</b> {failure}{failure && !failure.endsWith('.') && '.'}</> : 'Polled.'}</p>
              </> : 'No polls yet'}
            </dd></div>
          </dl>
        )}
        {change.isError && <p className="mcp-error" role="alert">{change.error.message}</p>}
      </div>
      <footer className="agents-dialog-foot">
        <div>
          {!isIdle && <Button variant="quiet" size="compact" disabled={change.isPending} onClick={() => change.mutate()}>{isPaused ? 'Resume' : 'Pause'}</Button>}
          <Link className="druks-button druks-button--quiet druks-button--compact" href={watcher.isEditable ? editPath(watcher.file!) : watcherPath(name)}>Open the file</Link>
        </div>
        <Button variant="primary" size="compact" onClick={onClose}>Done</Button>
      </footer>
    </dialog>
  )
}

export function WatchersPage({ username }: { username: string }) {
  const watchers = useQuery({
    queryKey: watchersKey, queryFn: api.listWatchers, ...dashboardPoll,
    // The times change even when two reads give the same poll.
    notifyOnChangeProps: 'all',
  })
  const [search, setSearch] = useState('')
  const [open, setOpen] = useState<string | null>(null)
  const opened = watchers.data?.find((watcher) => watcher.name === open)
  const query = search.trim().toLowerCase()
  const shown = watchers.data?.filter((watcher) =>
    [watcher.name, workflowLabel(watcher.name), watcher.label, watcher.service, ...watcher.targets.map(targetTitle)]
      .some((value) => value.toLowerCase().includes(query)))
  return (
    <Page inset className="wf-page" header={
      <PageHeading
        className="agents-heading"
        title="Watchers"
        description="A watcher polls a service again and again, and starts workflows when something is new."
        icon={<Radar aria-hidden="true" />}
        actions={<WorkflowSearch label="Search watchers" value={search} onChange={setSearch} />}
      />
    }>
      {watchers.isPending && <p role="status">Loading watchers…</p>}
      {watchers.isError && <p role="alert">Could not load the watchers. <Button onClick={() => void watchers.refetch()}>Try again</Button></p>}
      {shown && (shown.length ? (
        <section className="wf-group" aria-label="Watchers">
          <div className="wf-table-box">
            <table className="wf-table wf-table--all wf-watchers" aria-label="Watchers">
              <thead><tr>
                <th scope="col" style={{ width: '32%' }}>Watcher</th>
                <th scope="col" style={{ width: '12%' }}>Service</th>
                <th scope="col" style={{ width: '16%' }}>How often</th>
                <th scope="col" style={{ width: '19%' }}>What it starts</th>
                <th scope="col" style={{ width: '18%' }}>Latest poll</th>
                <th scope="col" style={{ width: '3%' }}><span className="wf-hidden">Open</span></th>
              </tr></thead>
              <tbody>
                {shown.map((watcher) => (
                  <tr key={watcher.name} onClick={() => setOpen(watcher.name)}>
                    <th scope="row">
                      <button type="button" className="wf-name" aria-haspopup="dialog">{workflowLabel(watcher.name)}</button>
                      <span className="wf-does">{watcher.label}</span>
                    </th>
                    <td><span className="wf-line">{watcher.service}</span></td>
                    <td><span className="wf-line">{cronWords(watcher.schedule)}</span></td>
                    <td>{watcher.targets.length
                      ? watcher.targets.map((target, index) => <span className="wf-line" key={index}>{targetTitle(target)}</span>)
                      : <span className="wf-line wf-state--failed">Nothing takes its event</span>}</td>
                    <td><LatestPoll watcher={watcher} username={username} /></td>
                    <td><ChevronRight size={16} aria-hidden="true" /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ) : <p role="status">{search ? 'No matching watchers.' : 'No watchers yet.'}</p>)}
      {opened && <WatcherWindow key={opened.name} watcher={opened} onClose={() => setOpen(null)} />}
    </Page>
  )
}
