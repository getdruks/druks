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
import { SearchField } from '../components/SearchField'
import { cronWords } from '../lib/cron'
import { dashboardPoll } from '../lib/dashboard'
import { absDay, calendarDaysSince, relTimeFromIso, secondsSince, timeAway } from '../lib/format'
import { useTimezone } from '../lib/preferences'
import { editPath, NOT_VALID, uncapitalize, watcherPath, workflowLabel } from '../lib/workflows'
import '../agents.css'
import '../workflows.css'

const watchersKey = ['page', '', 'watchers']

// Two files can give one name. The watcher of a service has no file.
const rowKey = (watcher: WatcherRow) => watcher.file ?? watcher.name

function targetTitle(target: WatcherRow['targets'][number]) {
  if (target.kind === 'Workflow') return workflowLabel(target.name)
  const app = appLabel(target.name)
  return target.label ? `${app} · ${target.label}` : app
}

function targetPath(target: WatcherRow['targets'][number]) {
  if (target.kind === 'Workflow') return `/workflows/${target.name}`
  return target.label ? `/apps/${target.name}/settings/details` : appHome(target.name)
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
  if (watcher.state === 'new' || !latestPoll) {
    const isWaiting = watcher.state === 'new' && watcher.targets.length > 0 && !watcher.problems.length
    return <>
      <span className="wf-state wf-state--none"><CircleDashed size={16} aria-hidden="true" />{watcher.state === 'new' ? 'Does not run' : 'No polls yet'}</span>
      {isWaiting && <span className="wf-sub">Runs after the next start of Druks</span>}
    </>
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
  const { name, state, problems, targets, isPaused, latestPoll, nextPollAt } = watcher
  const isNew = state === 'new'
  const isRefused = problems.length > 0
  const failure = pollFailure(watcher)
  const change = useMutation({
    mutationFn: () => api.updateAppSettings({ workflowSettings: { [name]: { schedule_enabled: isPaused } } }),
    onSuccess: () => client.invalidateQueries({ queryKey: watchersKey }),
  })
  useEffect(() => { dialog.current!.showModal() }, [])

  const nextPoll = nextPollAt ? timeAway(nextPollAt) : 'None'
  const starts = targets.map((target, index) => (
    <Fragment key={index}>
      {index > 0 && (index === targets.length - 1 ? ' and ' : ', ')}
      <Link className="druks-action-link" href={targetPath(target)}>{targetTitle(target)}</Link>
    </Fragment>
  ))

  return (
    <dialog ref={dialog} data-small className="dui-dialog wf-alarm nv-watch" aria-labelledby="watcher" onClose={onClose}>
      <header className="dui-dialog-head">
        <div>
          <h2 className="dui-dialog-title" id="watcher">{workflowLabel(name)}</h2>
          {isNew ? <p>Does not run</p> : (
            <p>Polls {watcher.service} {uncapitalize(cronWords(watcher.schedule))}{starts.length > 0 && <>, and starts {starts}</>}.</p>
          )}
        </div>
        <Button variant="quiet" size="compact" iconOnly aria-label="Close" title="Close" onClick={onClose}><X size={16} aria-hidden="true" /></Button>
      </header>
      <div className="dui-dialog-body">
        {isRefused && <div className="dui-refusal" role="alert"><strong className="wf-bad">{NOT_VALID}</strong>{problems.map((problem) => <p key={problem}>{problem}</p>)}</div>}
        {isNew && !starts.length && <p className="wf-state--failed">Nothing takes its event</p>}
        {isNew && starts.length > 0 && !isRefused && <p>Druks runs this watcher after its next start.</p>}
        {state === 'changed' && !isRefused && <p>Druks runs the change after its next start.</p>}
        {state === 'removed' && <p>This watcher was removed or was replaced. Druks stops it at its next start.</p>}
        {!isNew && (
          <dl>
            <div><dt>Next poll</dt><dd>{isPaused ? 'Paused' : nextPoll}</dd></div>
            <div><dt>Latest poll</dt><dd>
              {latestPoll ? <>
                {timeAway(latestPoll.updatedAt)}
                <p>{latestPoll.isFailed ? <><b>Failed.</b> {failure}{failure && !failure.endsWith('.') && '.'}</> : 'Polled.'}</p>
              </> : 'No polls yet'}
            </dd></div>
          </dl>
        )}
        {change.isError && <p className="mcp-error" role="alert">{change.error.message}</p>}
      </div>
      <footer className="dui-form-submit">
        <div>
          {!isNew && <Button variant="quiet" size="compact" disabled={change.isPending} onClick={() => change.mutate()}>{isPaused ? 'Resume' : 'Pause'}</Button>}
          {state !== 'removed' && <Link className="druks-button druks-button--quiet druks-button--compact" href={watcher.isEditable ? editPath(watcher.file!) : watcherPath(name)}>Open the file</Link>}
        </div>
        <Button variant="quiet" onClick={onClose}>Close</Button>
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
  const opened = watchers.data?.find((watcher) => rowKey(watcher) === open)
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
        actions={<SearchField label="Search watchers" value={search} onChange={setSearch} />}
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
                  <tr key={rowKey(watcher)} onClick={() => setOpen(rowKey(watcher))}>
                    <th scope="row">
                      <button type="button" className="wf-name" aria-haspopup="dialog">{workflowLabel(watcher.name)}</button>
                      {watcher.problems.length
                        ? <span className="wf-does wf-bad">{NOT_VALID}</span>
                        : <span className="wf-does">{watcher.label}</span>}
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
      {opened && <WatcherWindow key={rowKey(opened)} watcher={opened} onClose={() => setOpen(null)} />}
    </Page>
  )
}
