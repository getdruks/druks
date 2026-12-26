import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, Inbox } from 'lucide-react'
import { Fragment, useContext, useEffect, useState } from 'react'
import { Link } from 'wouter'

import { api } from '../api/client'
import type { ActivityLine, App, InboxDone, InboxItem, InboxNotice, InboxUpdate } from '../api/types'
import { appHome, appLabel, getAppUI } from '../apps/registry'
import { Markdown } from '../components/Markdown'
import { Page } from '../components/Page'
import { GateControls, RetryWorkflow } from '../druksui/GateControls'
import { LinkControl } from '../druksui/LinkControl'
import { PagesContext } from '../druksui/pages'
import { SubjectActivity } from '../druksui/RunBlocks'
import { dashboardPoll, doneQuery, inboxQuery, updatesQuery } from '../lib/dashboard'
import { eventLine } from '../lib/feed'
import { calendarDaysSince, clockTime } from '../lib/format'
import { subscriptionPlan } from '../lib/harnessDisplay'
import { useFormatters } from '../lib/preferences'
import { ActionMessageContext } from '../lib/shell'
import { connectPath, editPath } from '../lib/workflows'
import '../workflows.css'
import './InboxPage.css'

function isDone(item: InboxItem | InboxUpdate | InboxDone): item is InboxDone {
  return 'doneAt' in item
}

function itemId(item: InboxItem | InboxUpdate | InboxDone) {
  if ('doneAt' in item) return item.id
  if ('file' in item) return item.file
  if ('collection' in item) return item.collection
  return 'run' in item ? item.run : item.id
}

function updateText(item: InboxUpdate, timezone: string) {
  const { title } = item
  if ('conversation' in item) {
    const body = 'Its result is in the chat.'
    return { title, source: 'Chat', action: `Finished. ${body}`, heading: 'The workflow finished', body }
  }
  if ('file' in item) {
    const count = item.problems.length
    const issues = count === 1 ? '1 problem' : `${count} problems`
    return {
      title, source: item.kind ?? 'Workflow',
      action: count ? `Not valid. ${item.file} has ${issues}.` : 'Does not run. No workflow takes its event.',
      heading: count ? 'The file is not valid' : 'The watcher does not run',
      body: count ? item.file : 'No workflow takes its event.',
    }
  }
  if ('collection' in item) {
    return {
      title, source: 'Skills', action: `Did not sync. ${item.syncFailure}`,
      heading: 'The collection did not sync',
      body: `A push to ${title} did not update its skills, so they stay as they were. ${item.syncFailure}`,
    }
  }
  const source = item.app ? appLabel(item.app) : 'Workflow'
  if (item.resumesAt) {
    const provider = item.provider ? ` of ${subscriptionPlan(item.provider)}` : ''
    const action = `Waits for the usage limit${provider}, until ${clockTime(item.resumesAt, timezone)}`
    return { title, source, action, heading: 'The workflow waits', body: action }
  }
  const body = item.failure || 'Druks did not record a reason.'
  return { title, source, action: `Failed. ${body}`, heading: 'The workflow failed', body }
}

function UpdateCard({ item }: { item: InboxUpdate }) {
  const { timezone, absDay, clockTime } = useFormatters()
  const { heading, body } = updateText(item, timezone)
  const failure = 'run' in item && !item.resumesAt ? item : undefined
  const events = useQuery({
    queryKey: ['runEvents', failure?.run],
    queryFn: () => api.runEvents(failure!.run),
    enabled: Boolean(failure),
  })
  const lines: ActivityLine[] = []
  if (failure && events.data) {
    for (const event of events.data) {
      const { label, context, tone } = eventLine(event)
      lines.push({ when: event.at, text: context || label, mark: tone === 'negative' ? 'failure' : 'app' })
    }
    // Workflows without a row do not write failure events.
    if (!events.data.some(event => event.topic === 'workflow.failed')) {
      lines.unshift({ when: failure.at, text: body, mark: 'failure' })
    }
    if (failure.startedBy === 'schedule' && !events.data.some(event => event.topic === 'workflow.scheduled')) {
      lines.push({ when: failure.startedAt, text: 'Druks started the workflow on its schedule.', mark: 'app' })
    }
  }
  return (
    <>
      <h2 className="ib-h">{item.title}</h2>
      <section className={'run' in item && item.resumesAt ? 'dui-decision dui-question' : 'dui-workflow-failure'}>
        <header>
          <h2>{heading}</h2>
          <time dateTime={item.at}>
            {calendarDaysSince(new Date(item.at), timezone) === 0 ? 'today' : absDay(item.at)}
            {' '}{clockTime(item.at)}
          </time>
        </header>
        <p className="ib-body">{body}</p>
        {'file' in item && item.problems.length > 0 && (
          <ul>{item.problems.map((problem, index) => <li key={index}>{problem}</li>)}</ul>
        )}
        {failure && (failure.reconnect || failure.canRetry) && (
          <div className="review-controls">
            {failure.reconnect && failure.workflow && (
              <a className="druks-button druks-button--primary druks-button--compact" href={connectPath(failure.reconnect.slug, failure.workflow)}>
                Sign in to {failure.reconnect.title}
              </a>
            )}
            {failure.canRetry && <RetryWorkflow run={failure.run} label="Start it again" primary={!failure.reconnect} />}
          </div>
        )}
      </section>
      {failure && (
        <section className="druks-panel wf-card">
          <header className="wf-card-head"><h2>What happened</h2></header>
          {events.isPending && <p role="status">Loading events…</p>}
          {events.isError && <p role="alert">{events.error.message}</p>}
          {events.data && <SubjectActivity lines={lines} />}
        </section>
      )}
    </>
  )
}

function noticeText(notice: InboxNotice, timezone: string) {
  const message = { source: 'Druks', body: notice.body }
  if (notice.reason === 'browser.shared_profile_signed_out') {
    return {
      ...message,
      title: `Shared profile for ${notice.loginName} signed out`,
      action: 'Sign in again',
      heading: `Sign in to ${notice.loginName} again`,
      section: 'Browsers', sectionPath: '/browsers', page: notice.loginName,
      path: `/browsers/profiles/${notice.profileId}/login`, button: 'Open sign-in window',
    }
  }
  const plan = subscriptionPlan(notice.loginName)
  const providers = {
    ...message,
    section: 'Settings', sectionPath: '/settings', page: 'Providers',
    path: '/settings/providers', button: 'Open Providers',
  }
  if (notice.reason === 'subscription.disconnected') {
    return {
      ...providers,
      title: `${plan} subscription disconnected`,
      action: 'Reconnect the subscription',
      heading: `Reconnect your ${plan} subscription`,
    }
  }
  const day = new Date(notice.loginExpiresAt).toLocaleDateString('en-GB', {
    timeZone: timezone, day: 'numeric', month: 'short',
  })
  return {
    ...providers,
    title: `${plan} login ${'doneAt' in notice && Date.parse(notice.loginExpiresAt) < Date.now() ? 'expired' : 'expires'} on ${day}`,
    action: 'Sign in again',
    heading: `Sign in to ${plan} again`,
  }
}

function doneText(item: InboxDone, username: string, timezone: string) {
  const person = item.username === username ? 'You' : item.username
  if ('reason' in item) {
    const { source, title, heading } = noticeText(item, timezone)
    const action = `${person} signed in again`
    return { source, title, heading, action, detail: action, badge: 'Signed in' }
  }
  const object = (item.artifactTitle ?? item.subjectLabel ?? 'workflow').toLowerCase()
  const question = {
    source: item.app ? appLabel(item.app) : 'Workflow',
    title: item.title,
    heading: item.question ?? (item.artifactTitle ? `Review: ${item.artifactTitle}` : 'Review'),
  }
  if (item.action === 'request_changes') {
    const changes = person ? `${person} asked for changes` : 'Changes were requested'
    return { ...question, badge: 'Changes requested', action: `${changes} to the ${object}`, detail: changes }
  }
  if (item.isApproval) {
    const rejected = item.action === 'stop'
    const verb = rejected ? 'rejected' : 'approved'
    return {
      ...question, badge: rejected ? 'Rejected' : 'Approved',
      action: person ? `${person} ${verb} the ${object}` : `The ${object} was ${verb}`,
      detail: person ? `${person} ${verb} it` : `It was ${verb}`,
    }
  }
  if (item.action === 'stop' || item.action === 'continue') {
    const verb = item.action === 'stop' ? 'stopped' : 'continued'
    const action = person ? `${person} ${verb} the workflow` : `The workflow was ${verb}`
    return { ...question, badge: item.action === 'stop' ? 'Stopped' : 'Continued', action, detail: action }
  }
  const answer = item.action?.replaceAll('_', ' ')
  const badge = answer ? answer.charAt(0).toUpperCase() + answer.slice(1) : 'Answered'
  const action = person ? `${person} answered` : 'The question was answered'
  return { ...question, badge, action: answer ? `${action} ${answer}` : action, detail: action }
}

function DoneCard({ item, username }: { item: InboxDone; username: string }) {
  const { timezone, clockTime, dayAndTime } = useFormatters()
  const { heading, badge, detail } = doneText(item, username, timezone)
  const artifactId = 'run' in item ? item.artifactId : null
  const artifact = useQuery({
    queryKey: ['artifact', artifactId],
    queryFn: () => api.artifact(artifactId!),
    enabled: Boolean(artifactId),
  })
  function when(time: string) {
    return calendarDaysSince(new Date(time), timezone) === 0 ? `today at ${clockTime(time)}` : `on ${dayAndTime(time)}`
  }
  return (
    <section className="dui-decision dui-question">
      <header>
        <h2>{heading}</h2>
        <time dateTime={item.askedAt}>Asked {when(item.askedAt)}</time>
      </header>
      {'reason' in item ? <p className="ib-body">{item.body}</p> : (
        <>
          {item.context && <Markdown source={item.context} />}
          {item.editableTexts.map((text) => (
            <div key={text.name}>
              <strong>{text.label}</strong>
              {text.type === 'markdown' ? <Markdown source={text.value} /> : <p className="ib-body">{text.value}</p>}
            </div>
          ))}
          {artifactId && artifact.isPending && <p role="status">Loading document…</p>}
          {artifact.isError && <p role="alert">Could not read the document. {artifact.error.message}</p>}
          {artifact.data && <Markdown source={artifact.data.content} />}
          {item.questions.map(({ id, prompt, options }) => (
            <div key={id}>
              <strong>{prompt}</strong>
              {options.length ? (
                <ul>
                  {options.map(option => (
                    <li key={option.id}>
                      {option.label}{option.recommended && ' (recommended)'}
                      {option.id === item.answers[id] && <strong> (selected)</strong>}
                    </li>
                  ))}
                </ul>
              ) : <p className="ib-body">{item.answers[id]}</p>}
            </div>
          ))}
        </>
      )}
      <footer className="review-controls">
        <span className={`druks-badge druks-badge--tinted${badge === 'Approved' ? ' druks-badge--success' : ''}`}>{badge}</span>
        <time dateTime={item.doneAt}>{detail} {when(item.doneAt)}.</time>
      </footer>
      {'note' in item && item.note && <p className="ib-body">{item.note}</p>}
    </section>
  )
}

export function InboxPage({ apps, active, username }: { apps?: App[], active: boolean, username: string }) {
  const inbox = useQuery({ ...inboxQuery, ...dashboardPoll })
  const updates = useQuery({ ...updatesQuery, ...dashboardPoll })
  const [tab, setTab] = useState('needs-you')
  const done = useInfiniteQuery({
    ...doneQuery, enabled: active && tab === 'done',
    select: data => data.pages.flatMap(page => page.items),
  })
  const selected = tab === 'done' ? done : tab === 'updates' ? updates : inbox
  const client = useQueryClient()
  const { showMessage } = useContext(ActionMessageContext)
  const { timezone, absDay, clockTime, dayAndTime } = useFormatters()
  const [wide] = useState(() => window.matchMedia('(min-width: 900px)'))
  const [split, setSplit] = useState(wide.matches)
  useEffect(() => {
    const resize = () => setSplit(wide.matches)
    wide.addEventListener('change', resize)
    return () => wide.removeEventListener('change', resize)
  }, [wide])

  const items: (InboxItem | InboxUpdate | InboxDone)[] = selected.data ?? []
  // When the open item leaves the list, open the item that took its place.
  const [open, setOpen] = useState<{ id: string, at: number }>()
  const picked = items.find((item) => itemId(item) === open?.id)
  const current = picked ?? (split ? items[Math.min(open?.at ?? 0, items.length - 1)] : undefined)
  const at = current ? items.indexOf(current) : -1
  if (current && (open?.id !== itemId(current) || open.at !== at)) {
    setOpen({ id: itemId(current), at })
  }
  const workflow = current && 'run' in current ? current : undefined
  const notice = current && 'reason' in current ? noticeText(current, timezone) : undefined
  const { mutate: markRead } = useMutation({
    mutationFn: ({ id }: { id: string, queryKey: string[] }) => api.markNotificationRead(id),
    onSuccess: (_, { id, queryKey }) => {
      client.setQueryData<(InboxItem | InboxUpdate)[]>(queryKey, (items) =>
        items?.map((item) => 'unreadNotification' in item && item.unreadNotification === id
          ? { ...item, unreadNotification: null } : item),
      )
    },
  })
  const unread = active && current && 'unreadNotification' in current && current.unreadNotification
  const queryKey = tab === 'done' ? doneQuery.queryKey : tab === 'updates' ? updatesQuery.queryKey : inboxQuery.queryKey
  useEffect(() => {
    if (unread) markRead({ id: unread, queryKey })
  }, [unread, markRead, queryKey])

  const app = apps?.find(({ name }) => name === workflow?.app)
  const row = workflow?.app && workflow.subjectType && workflow.subjectId
    ? getAppUI(workflow.app)?.subjectPath?.(
        { type: workflow.subjectType, id: workflow.subjectId },
        { run: workflow.run, parkedAt: 'askedAt' in workflow && !('doneAt' in workflow) ? workflow.askedAt : undefined },
      )
    : undefined

  const destination = workflow && 'workflow' in workflow && workflow.workflow
    ? `/workflows/${workflow.workflow}` : row ?? `/runs/${workflow?.run}`

  function onAnswer(answered: InboxItem, message: string) {
    client.setQueryData<InboxItem[]>(inboxQuery.queryKey, (items) =>
      items?.filter((item) => itemId(item) !== itemId(answered) || item.askedAt !== answered.askedAt),
    )
    showMessage({ role: 'status', text: message })
  }

  return (
    <Page inset>
      <header className="wf-detail-head">
        <div>
          <h1>Inbox</h1>
          <p>What needs you, what happened, and what is done.</p>
        </div>
      </header>
      {selected.isPending && <p role="status">Loading Inbox…</p>}
      {selected.isError && (
        <p role="alert">
          Could not read the Inbox. {selected.error.message}{' '}
          <button className="druks-button" disabled={selected.isFetching} onClick={() => void (tab === 'done' && done.isFetchNextPageError ? done.fetchNextPage() : selected.refetch())}>Retry</button>
        </p>
      )}
      {(inbox.data || updates.data || done.data || selected.isError) && (
        <div className="ib">
          {(split || !current) && (
            <div>
              <div className="druks-tabs" role="tablist" aria-label="Inbox">
                {[
                  { id: 'needs-you', label: 'Needs you', count: inbox.data?.length },
                  { id: 'updates', label: 'Updates', count: updates.data?.length },
                  { id: 'done', label: 'Done' },
                ].map(({ id, label, count }) => (
                  <button key={id} className="druks-tab" role="tab" aria-selected={tab === id} id={id}
                    onClick={() => { setTab(id); setOpen(undefined) }}>
                    {label}{count ? <>{' '}<span className="ib-n">{count}</span></> : null}
                  </button>
                ))}
              </div>
              {selected.data && <div role="tabpanel" aria-labelledby={tab}>
                {!items.length && split && <p className="dim">{tab === 'done' ? 'Nothing done yet.' : tab === 'updates' ? 'No updates.' : 'Nothing needs you.'}</p>}
                {items.map((item, index) => {
                  const chat = 'conversation' in item
                  const { source, title, action } = 'doneAt' in item ? doneText(item, username, timezone)
                    : 'at' in item ? updateText(item, timezone) : 'reason' in item ? noticeText(item, timezone) : {
                    source: chat ? 'Chat' : item.app ? appLabel(item.app) : 'Workflow',
                    title: item.title, action: chat ? 'Answer in Chat' : item.question,
                  }
                  const time = 'doneAt' in item ? item.doneAt : 'at' in item ? item.at : item.askedAt
                  const days = calendarDaysSince(new Date(time), timezone)
                  const timestamp = dayAndTime(time)
                  const when = days === 0 ? clockTime(time) : days === 1 ? 'Yesterday' : timestamp.split(',')[0]
                  const finished = chat && 'at' in item
                  const bad = 'at' in item && !finished && !('resumesAt' in item && item.resumesAt)
                  const content = (
                    <>
                      <span className="ib-src">
                        <span>{source}</span>
                        <time dateTime={time} title={timestamp}>{when}</time>
                      </span>
                      <span className="ib-title">
                        {(finished || 'unreadNotification' in item && item.unreadNotification) && <i className="ib-dot" aria-label="Not read" />}
                        {title}
                      </span>
                      <span className={bad ? 'ib-ask bad' : 'ib-ask'}>{action}</span>
                    </>
                  )
                  const className = item === current ? 'ib-item on' : 'ib-item'
                  return chat ? (
                    <Link key={item.id} className={className} href={`/chat/${item.conversation}`}>{content}</Link>
                  ) : (
                    <button key={itemId(item)} className={className} aria-pressed={item === current} onClick={() => setOpen({ id: itemId(item), at: index })}>
                      {content}
                    </button>
                  )
                })}
                {tab === 'done' && done.hasNextPage && (
                  <button className="ib-item" disabled={done.isFetching} onClick={() => void done.fetchNextPage()}>
                    {done.isFetchingNextPage ? 'Loading older items…' : 'Load older items'}
                  </button>
                )}
              </div>}
            </div>
          )}
          {current ? (
            <div className="ib-d" key={itemId(current)}>
              {!split && (
                <button className="druks-button druks-button--quiet druks-button--compact" onClick={() => setOpen(undefined)}>
                  <ArrowLeft size={16} aria-hidden="true" /> Back to the list
                </button>
              )}
              {notice && 'reason' in current && (
                <>
                  <div className="ib-top">
                    <nav className="nv-path" aria-label="Breadcrumb">
                      <Link href={notice.sectionPath}>{notice.section}</Link>
                      <span aria-hidden="true">/</span>
                      <Link href={notice.path}>{notice.page}</Link>
                    </nav>
                  </div>
                  <h2 className="ib-h">{notice.title}</h2>
                  {isDone(current) ? <DoneCard item={current} username={username} /> : <section className="dui-decision dui-question">
                    <header>
                      <h2>{notice.heading}</h2>
                      <time dateTime={current.askedAt}>
                        {calendarDaysSince(new Date(current.askedAt), timezone) === 0 ? 'today' : absDay(current.askedAt)}
                        {' '}{clockTime(current.askedAt)}
                      </time>
                    </header>
                    <p className="ib-body">{notice.body}</p>
                    <div className="review-controls">
                      <Link className="druks-button druks-button--primary" href={notice.path}>{notice.button}</Link>
                    </div>
                  </section>}
                </>
              )}
              {'conversation' in current && (
                <>
                  <h2 className="ib-h">{current.title}</h2>
                  {'at' in current ? (
                    <>
                      <p className="ib-body">The workflow finished. Its result is in the chat.</p>
                      <Link className="druks-button" href={`/chat/${current.conversation}`}>Open the chat</Link>
                    </>
                  ) : (
                    <Link className="druks-button" href={`/chat/${current.conversation}`}>Answer in Chat</Link>
                  )}
                </>
              )}
              {'at' in current && !('run' in current) && !('conversation' in current) && (
                <>
                  <div className="ib-top">
                    {'file' in current ? (
                      <>
                        <nav className="nv-path" aria-label="Breadcrumb">
                          {current.kind === 'Watcher' ? <Link href="/watchers">Watchers</Link> : <Link href="/workflows">Workflows</Link>}
                          <span aria-hidden="true">/</span>
                          <Link href={editPath(current.file)}>{current.file}</Link>
                        </nav>
                        <Link className="druks-button druks-button--compact" href={editPath(current.file)}>Open the file</Link>
                      </>
                    ) : (
                      <>
                        <nav className="nv-path" aria-label="Breadcrumb">
                          <Link href="/settings">Settings</Link><span aria-hidden="true">/</span>
                          <Link href="/settings/skills">Skills</Link>
                        </nav>
                        <Link className="druks-button druks-button--compact" href="/settings/skills">Open Skills</Link>
                      </>
                    )}
                  </div>
                  <UpdateCard item={current} />
                </>
              )}
              {'run' in current && (
                <PagesContext.Provider value={{
                  app: current.app ?? '', pages: app?.pages ?? [], operations: app?.operations ?? [],
                  question: 'question' in current && !('doneAt' in current) ? { onAnswer: (message) => onAnswer(current, message) } : undefined,
                }}>
                  <div className="ib-top">
                    <nav className="nv-path" aria-label="Breadcrumb">
                      {current.app && (
                        <>
                          <Link href={appHome(current.app)}>{appLabel(current.app)}</Link>
                          <span aria-hidden="true">/</span>
                        </>
                      )}
                      {!current.app && ('at' in current || 'doneAt' in current) && (
                        <><Link href="/workflows">Workflows</Link><span aria-hidden="true">/</span></>
                      )}
                      {current.parents.map((parent, index) => (
                        <Fragment key={index}>
                          <LinkControl link={parent} className="" />
                          <span aria-hidden="true">/</span>
                        </Fragment>
                      ))}
                      <Link href={destination}>{current.title}</Link>
                    </nav>
                    <Link className="druks-button druks-button--compact" href={destination}>
                      Open the {row && 'subjectLabel' in current && current.subjectLabel ? current.subjectLabel.toLowerCase() : 'workflow'}
                    </Link>
                  </div>
                  {'doneAt' in current ? <DoneCard item={current} username={username} />
                    : 'at' in current ? <UpdateCard item={current} /> : <GateControls key={current.askedAt} run={current.run} />}
                </PagesContext.Provider>
              )}
            </div>
          ) : selected.data && !items.length && (tab !== 'needs-you' ? (
            <div className="ib-none"><h2>{tab === 'done' ? 'Nothing done yet' : 'No updates'}</h2></div>
          ) : (
            <div className="ib-none">
              <Inbox size={28} aria-hidden="true" />
              <h2>Nothing needs you</h2>
              <p>When a workflow or an agent asks you something, the question shows here, and you answer it here.</p>
              <div>
                <Link className="druks-button druks-button--primary" href="/workflows">Start a workflow</Link>
                <Link className="druks-button" href="/chat">Open Chat</Link>
              </div>
            </div>
          ))}
        </div>
      )}
    </Page>
  )
}
