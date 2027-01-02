import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, Inbox } from 'lucide-react'
import { Fragment, useContext, useEffect, useState } from 'react'
import { Link } from 'wouter'

import { api } from '../api/client'
import type { ActivityLine, App, InboxDone, NeedsYouItem, InboxNotice, InboxUpdate } from '../api/types'
import { appHome, appLabel, getAppUI } from '../apps/registry'
import { Markdown } from '../components/Markdown'
import { Page } from '../components/Page'
import { GateControls, RetryWorkflow } from '../druksui/GateControls'
import { LinkControl } from '../druksui/LinkControl'
import { PagesContext } from '../druksui/pages'
import { SubjectActivity } from '../druksui/RunBlocks'
import { dashboardPoll } from '../lib/dashboard'
import { eventLine } from '../lib/feed'
import { calendarDaysSince, clockTime, dayAndTime, taskWords } from '../lib/format'
import { subscriptionPlan } from '../lib/harnessDisplay'
import { doneQuery, needsYouQuery, refreshInbox, updatesQuery } from '../lib/inbox'
import { useFormatters } from '../lib/preferences'
import { ActionMessageContext } from '../lib/shell'
import { connectPath, editPath } from '../lib/workflows'
import '../workflows.css'
import './InboxPage.css'

type InboxItem = NeedsYouItem | InboxUpdate | InboxDone
type ItemWith<Field extends string> = Extract<InboxItem, Record<Field, unknown>>

const TABS = [
  { id: 'needs-you', label: 'Needs you', queryKey: needsYouQuery.queryKey, emptyText: 'Nothing needs you' },
  { id: 'updates', label: 'Updates', queryKey: updatesQuery.queryKey, emptyText: 'No updates' },
  { id: 'done', label: 'Done', queryKey: doneQuery.queryKey, emptyText: 'Nothing done yet' },
] as const

function itemId(item: InboxItem) {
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
    const source = item.kind ?? 'Workflow'
    const count = item.problems.length
    if (!count) {
      const body = 'Nothing takes its event.'
      return { title, source, action: `Does not run. ${body}`, heading: 'The watcher does not run', body }
    }
    const problems = count === 1 ? '1 problem' : `${count} problems`
    if (!item.kind) {
      const body = `Correct ${item.file}, then install it with druks apps install.`
      return { title, source: 'Files', action: `Not installed. ${item.file} has ${problems}.`, heading: 'Druks refused the file', body }
    }
    if (item.kind === 'Agent') {
      return { title, source, action: `${item.file} has ${problems}.`, heading: 'Check the agent or its file', body: item.file }
    }
    return { title, source, action: `Not valid. ${item.file} has ${problems}.`, heading: 'The file is not valid', body: item.file }
  }
  if ('collection' in item) {
    return {
      title, source: 'Skills', action: `Did not sync. ${item.syncFailure}`,
      heading: 'The collection did not sync',
      body: `Druks could not sync ${title}, so its skills stay as they were. ${item.syncFailure}`,
    }
  }
  const source = item.app ? appLabel(item.app) : 'Workflow'
  if (item.phase === 'waiting_for_credit') {
    const key = `the ${item.provider} API key`
    const body = `The credit of ${key} is used up. An admin can add credit at ${item.provider}, or enter another key in Settings → Providers. The workflow then continues by itself.`
    return { title, source, action: `Waits for credit on ${key}`, heading: 'The workflow waits', body }
  }
  if (item.resumesAt) {
    const provider = item.provider ? ` of ${subscriptionPlan(item.provider)}` : ''
    const isToday = calendarDaysSince(new Date(item.resumesAt), timezone) === 0
    const until = isToday ? clockTime(item.resumesAt, timezone) : dayAndTime(item.resumesAt, timezone)
    const action = `Waits for the usage limit${provider}, until ${until}`
    return { title, source, action, heading: 'The workflow waits', body: action }
  }
  const body = item.failure || 'Druks did not record a reason.'
  return { title, source, action: `Failed. ${body}`, heading: 'The workflow failed', body }
}

function DayAndTime({ time }: { time: string }) {
  const { timezone, absDay, clockTime } = useFormatters()
  const isToday = calendarDaysSince(new Date(time), timezone) === 0
  return <time dateTime={time}>{isToday ? 'today' : absDay(time)} {clockTime(time)}</time>
}

function UpdateCard({ item }: { item: InboxUpdate }) {
  const { timezone } = useFormatters()
  const { heading, body } = updateText(item, timezone)
  const failure = 'run' in item && !item.phase ? item : undefined
  const task = 'run' in item ? taskWords(item) : ''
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
      {task && <p className="run-task" title={task}>{task}</p>}
      <section className={'run' in item && item.phase ? 'dui-decision dui-question' : 'dui-workflow-failure'}>
        <header>
          <h2>{heading}</h2>
          <DayAndTime time={item.at} />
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
      title: `Shared profile for ${notice.loginLabel} signed out`,
      action: 'Sign in again',
      heading: `Sign in to ${notice.loginLabel} again`,
      section: 'Browsers', sectionPath: '/browsers', page: notice.loginLabel,
      path: `/browsers/profiles/${notice.profileId}/login`, button: 'Open sign-in window',
    }
  }
  if (notice.reason === 'service.signed_out') {
    return {
      ...message,
      title: `${notice.loginLabel} signed out`,
      action: 'Reconnect the account',
      heading: `Reconnect your ${notice.loginLabel} account`,
      section: 'Settings', sectionPath: '/settings', page: 'Connections',
      path: '/settings/connections', button: 'Open Connections',
    }
  }
  const plan = subscriptionPlan(notice.loginLabel)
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
  const day = notice.loginExpiresAt && new Date(notice.loginExpiresAt).toLocaleDateString('en-GB', {
    timeZone: timezone, day: 'numeric', month: 'short',
  })
  return {
    ...providers,
    title: day ? `${plan} login expires on ${day}` : `${plan} login was about to expire`,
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
  const object = item.artifactTitle ?? item.subjectLabel ?? 'workflow'
  const question = {
    source: item.app ? appLabel(item.app) : 'Workflow',
    title: item.title,
    heading: item.question ?? (item.artifactTitle ? `Review: ${item.artifactTitle}` : 'Review'),
  }
  if (item.action === 'request_changes') {
    const changes = person ? `${person} asked for changes` : 'Changes were requested'
    return { ...question, badge: 'Changes requested', action: `${changes} to the ${object}`, detail: changes }
  }
  const changed = Object.values(item.changedFields).join(', ')
  if (changed) {
    const action = `${person ? `${person} chose Approve` : 'Approve was chosen'}, but ${changed} changed`
    return { ...question, badge: 'Not approved', action, detail: action }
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
        <time dateTime={item.askedAt}>{'reason' in item ? 'Sent' : 'Asked'} {when(item.askedAt)}</time>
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

function itemText(item: InboxItem, username: string, timezone: string): { source: string, title: string, action: string } {
  if ('doneAt' in item) return doneText(item, username, timezone)
  if ('at' in item) return updateText(item, timezone)
  if ('reason' in item) return noticeText(item, timezone)
  if ('agentId' in item) return { source: 'Agents', title: item.agentName, action: 'Review a lesson' }
  if ('conversation' in item) return { source: 'Chat', title: item.title, action: 'Answer in Chat' }
  return { source: item.app ? appLabel(item.app) : 'Workflow', title: item.title, action: item.question }
}

function itemTime(item: InboxItem) {
  if ('doneAt' in item) return item.doneAt
  return 'at' in item ? item.at : item.askedAt
}

function ItemRow({ item, isOpen, username, onOpen }: {
  item: InboxItem, isOpen: boolean, username: string, onOpen: () => void
}) {
  const { timezone, clockTime, dayAndTime } = useFormatters()
  const { source, title, action } = itemText(item, username, timezone)
  const task = 'run' in item && 'at' in item ? taskWords(item) : ''
  const time = itemTime(item)
  const timestamp = dayAndTime(time)
  const days = calendarDaysSince(new Date(time), timezone)
  let when = timestamp.split(',')[0]
  if (days === 0) when = clockTime(time)
  else if (days === 1) when = 'Yesterday'
  const isResult = 'conversation' in item && 'at' in item
  const isWaiting = 'phase' in item && Boolean(item.phase)
  const isProblem = 'at' in item && !isResult && !isWaiting
  const isUnread = isResult || ('unreadNotification' in item && Boolean(item.unreadNotification))
  const className = isOpen ? 'ib-item on' : 'ib-item'
  const content = (
    <>
      <span className="ib-src">
        <span>{source}</span>
        <time dateTime={time} title={timestamp}>{when}</time>
      </span>
      <span className="ib-title">
        {isUnread && <i className="ib-dot" aria-label="Not read" />}
        {title}
      </span>
      {task && <span className="ib-ask">{task}</span>}
      <span className={isProblem ? 'ib-ask bad' : 'ib-ask'}>{action}</span>
    </>
  )
  if ('conversation' in item) return <Link className={className} href={`/chat/${item.conversation}`}>{content}</Link>
  return <button className={className} aria-pressed={isOpen} onClick={onOpen}>{content}</button>
}

function NoticeDetail({ item, username }: { item: ItemWith<'reason'>, username: string }) {
  const { timezone } = useFormatters()
  const notice = noticeText(item, timezone)
  return (
    <>
      <div className="ib-top">
        <nav className="nv-path" aria-label="Breadcrumb">
          <Link href={notice.sectionPath}>{notice.section}</Link>
          <span aria-hidden="true">/</span>
          <Link href={notice.path}>{notice.page}</Link>
        </nav>
      </div>
      <h2 className="ib-h">{notice.title}</h2>
      {'doneAt' in item ? <DoneCard item={item} username={username} /> : (
        <section className="dui-decision dui-question">
          <header>
            <h2>{notice.heading}</h2>
            <DayAndTime time={item.askedAt} />
          </header>
          <p className="ib-body">{notice.body}</p>
          <div className="review-controls">
            <Link className="druks-button druks-button--primary" href={notice.path}>{notice.button}</Link>
          </div>
        </section>
      )}
    </>
  )
}

function LessonDetail({ item, onAnswer }: { item: ItemWith<'agentId'>, onAnswer: DetailProps['onAnswer'] }) {
  const client = useQueryClient()
  const decision = useMutation({
    mutationFn: (action: 'accept' | 'decline') => api.changeLesson(item.agentId, item.id, action),
    onSuccess: (_, action) => {
      onAnswer(item, action === 'accept' ? 'Lesson accepted.' : 'Lesson declined.')
      refreshInbox(client)
      void client.invalidateQueries({ queryKey: ['agentLessons', item.agentId] })
    },
  })
  return (
    <>
      <h2 className="ib-h">{item.agentName}</h2>
      <section className="dui-decision dui-question">
        <header>
          <h2>Proposed lesson</h2>
          <DayAndTime time={item.askedAt} />
        </header>
        <p className="ib-body">{item.text}</p>
        <p>Corrected by {item.correctedBy}</p>
        {item.isFlagged && <p>The conversation read outside content. Accept the lesson on the agent page, which shows what it read.</p>}
        {item.replaces.length > 0 && <p>It replaces accepted lessons. Accept it on the agent page, which shows them.</p>}
        <div className="review-controls">
          {!item.isFlagged && item.replaces.length === 0 && <button className="druks-button druks-button--primary" disabled={decision.isPending} onClick={() => decision.mutate('accept')}>Accept</button>}
          <button className="druks-button" disabled={decision.isPending} onClick={() => decision.mutate('decline')}>Decline</button>
          <Link className="druks-button" href={`/agents/${item.agentId}?lesson=${item.id}`}>Open on the agent page</Link>
        </div>
        {decision.isError && <p role="alert">{decision.error.message}</p>}
      </section>
    </>
  )
}

function ChatDetail({ item }: { item: ItemWith<'conversation'> }) {
  const isResult = 'at' in item
  return (
    <>
      <h2 className="ib-h">{item.title}</h2>
      {isResult && <p className="ib-body">The workflow finished. Its result is in the chat.</p>}
      <Link className="druks-button" href={`/chat/${item.conversation}`}>{isResult ? 'Open the chat' : 'Answer in Chat'}</Link>
    </>
  )
}

const FILE_LISTS: Record<string, { href: string; name: string }> = {
  Agent: { href: '/agents', name: 'Agents' },
  Watcher: { href: '/watchers', name: 'Watchers' },
}

function FileDetail({ item }: { item: ItemWith<'file'> }) {
  // No page opens an Agent file, or a file that is not installed.
  const hasPage = item.kind !== null && item.kind !== 'Agent'
  const list = FILE_LISTS[item.kind ?? ''] ?? { href: '/workflows', name: 'Workflows' }
  return (
    <>
      <div className="ib-top">
        <nav className="nv-path" aria-label="Breadcrumb">
          <Link href={list.href}>{list.name}</Link>
          <span aria-hidden="true">/</span>
          {hasPage ? <Link href={editPath(item.file)}>{item.file}</Link> : <span>{item.file}</span>}
        </nav>
        {hasPage && <Link className="druks-button druks-button--compact" href={editPath(item.file)}>Open the file</Link>}
      </div>
      <UpdateCard item={item} />
    </>
  )
}

function SkillsDetail({ item }: { item: ItemWith<'collection'> }) {
  return (
    <>
      <div className="ib-top">
        <nav className="nv-path" aria-label="Breadcrumb">
          <Link href="/settings">Settings</Link>
          <span aria-hidden="true">/</span>
          <Link href="/settings/skills">Skills</Link>
        </nav>
        <Link className="druks-button druks-button--compact" href="/settings/skills">Open Skills</Link>
      </div>
      <UpdateCard item={item} />
    </>
  )
}

interface DetailProps {
  apps?: App[]
  username: string
  isClosed: boolean
  onAnswer: (question: NeedsYouItem, message: string) => void
}

function WorkflowDetail({ item, apps, username, isClosed, onAnswer }: DetailProps & { item: ItemWith<'run'> }) {
  const app = apps?.find(({ name }) => name === item.app)
  const question = 'question' in item && !('doneAt' in item) ? item : undefined
  const rowPath = item.app && item.subjectType && item.subjectId
    ? getAppUI(item.app)?.subjectPath?.(
        { type: item.subjectType, id: item.subjectId },
        { run: item.run, parkedAt: question?.askedAt },
      )
    : undefined
  const workflowPath = 'workflow' in item && item.workflow ? `/workflows/${item.workflow}` : undefined
  const destination = workflowPath ?? rowPath ?? `/runs/${item.run}`
  return (
    <PagesContext.Provider value={{
      app: item.app ?? '', pages: app?.pages ?? [], operations: app?.operations ?? [],
      question: question && { onAnswer: (message) => onAnswer(question, message) },
    }}>
      <div className="ib-top">
        <nav className="nv-path" aria-label="Breadcrumb">
          {item.app && (
            <>
              <Link href={appHome(item.app)}>{appLabel(item.app)}</Link>
              <span aria-hidden="true">/</span>
            </>
          )}
          {!item.app && !question && (
            <>
              <Link href="/workflows">Workflows</Link>
              <span aria-hidden="true">/</span>
            </>
          )}
          {item.parents.map((parent, index) => (
            <Fragment key={index}>
              <LinkControl link={parent} className="" />
              <span aria-hidden="true">/</span>
            </Fragment>
          ))}
          <Link href={destination}>{item.title}</Link>
        </nav>
        <div>
          <Link className="druks-button druks-button--compact" href={destination}>
            Open the {rowPath && item.subjectLabel ? item.subjectLabel : 'workflow'}
          </Link>
          {question?.conversationId && <Link className="druks-button druks-button--compact" href={`/chat/${question.conversationId}`}>Open the chat</Link>}
        </div>
      </div>
      {'doneAt' in item && <DoneCard item={item} username={username} />}
      {'at' in item && <UpdateCard item={item} />}
      {isClosed && <p role="status">This question no longer waits for an answer.</p>}
      {question && <GateControls key={question.askedAt} run={question.run} expected={question.askedAt} />}
    </PagesContext.Provider>
  )
}

function ItemDetail({ item, ...props }: DetailProps & { item: InboxItem }) {
  if ('reason' in item) return <NoticeDetail item={item} username={props.username} />
  if ('agentId' in item) return <LessonDetail item={item} onAnswer={props.onAnswer} />
  if ('conversation' in item) return <ChatDetail item={item} />
  if ('file' in item) return <FileDetail item={item} />
  if ('collection' in item) return <SkillsDetail item={item} />
  return <WorkflowDetail item={item} {...props} />
}

function NothingNeedsYou() {
  return (
    <div className="ib-none">
      <Inbox size={28} aria-hidden="true" />
      <h2>Nothing needs you</h2>
      <p>When a workflow or an agent asks you something, the question shows here, and you answer it here.</p>
      <div>
        <Link className="druks-button druks-button--primary" href="/workflows">Start a workflow</Link>
        <Link className="druks-button" href="/chat">Open Chat</Link>
      </div>
    </div>
  )
}

function useIsWide() {
  const [query] = useState(() => window.matchMedia('(min-width: 900px)'))
  const [isWide, setIsWide] = useState(query.matches)
  useEffect(() => {
    const update = () => setIsWide(query.matches)
    query.addEventListener('change', update)
    return () => query.removeEventListener('change', update)
  }, [query])
  return isWide
}

export function InboxPage({ apps, active, username }: { apps?: App[], active: boolean, username: string }) {
  const client = useQueryClient()
  const { showMessage } = useContext(ActionMessageContext)
  const isWide = useIsWide()
  const [tab, setTab] = useState<(typeof TABS)[number]>(TABS[0])
  const needsYou = useQuery({ ...needsYouQuery, ...dashboardPoll })
  const updates = useQuery({ ...updatesQuery, ...dashboardPoll })
  const done = useInfiniteQuery({
    ...doneQuery, enabled: active && tab.id === 'done',
    select: data => data.pages.flatMap(page => page.items),
  })
  const lists = { 'needs-you': needsYou, updates, done }
  const list = lists[tab.id]
  const items: InboxItem[] = list.data ?? []

  // When the open item leaves the list, open the item that took its place. A workflow question
  // that the person did not answer stays, because the person can have a draft in it.
  const [open, setOpen] = useState<{ id: string, at: number, question?: NeedsYouItem }>()
  const picked = items.find((item) => itemId(item) === open?.id)
  const successor = isWide ? items[Math.min(open?.at ?? 0, items.length - 1)] : undefined
  const current = picked ?? open?.question ?? successor
  const isClosed = Boolean(current && !items.includes(current))
  if (current && !isClosed) {
    const at = items.indexOf(current)
    const question = 'question' in current && !('doneAt' in current) ? current : undefined
    if (open?.id !== itemId(current) || open.at !== at || open.question !== question) {
      setOpen({ id: itemId(current), at, question })
    }
  }

  const { mutate: markRead } = useMutation({
    mutationFn: ({ id }: { id: string, queryKey: string[] }) => api.markNotificationRead(id),
    onSuccess: (_, { id, queryKey }) => {
      client.setQueryData<(NeedsYouItem | InboxUpdate)[]>(queryKey, (items) =>
        items?.map((item) => 'unreadNotification' in item && item.unreadNotification === id
          ? { ...item, unreadNotification: null } : item),
      )
    },
  })
  const unread = active && current && 'unreadNotification' in current && current.unreadNotification
  useEffect(() => {
    if (unread) markRead({ id: unread, queryKey: tab.queryKey })
  }, [unread, markRead, tab])

  function onAnswer(answered: NeedsYouItem, message: string) {
    const left = client.setQueryData<NeedsYouItem[]>(needsYouQuery.queryKey, (items) =>
      items?.filter((item) => itemId(item) !== itemId(answered) || item.askedAt !== answered.askedAt),
    )
    const next = isWide && left?.[Math.min(open?.at ?? 0, left.length - 1)]
    if ('run' in answered && next && 'run' in next) message += ' Another question is below.'
    setOpen((open) => open?.id === itemId(answered) ? { ...open, question: undefined } : open)
    showMessage({ role: message.includes(' is not valid:') ? 'alert' : 'status', text: message })
  }

  function retry() {
    if (tab.id === 'done' && done.isFetchNextPageError) void done.fetchNextPage()
    else void list.refetch()
  }

  return (
    <Page inset>
      <header className="wf-detail-head">
        <div>
          <h1>Inbox</h1>
          <p>What needs you, what happened, and what is done.</p>
        </div>
      </header>
      {list.isPending && <p role="status">Loading Inbox…</p>}
      {list.isError && (
        <p role="alert">
          Could not read the Inbox. {list.error.message}{' '}
          <button className="druks-button" disabled={list.isFetching} onClick={retry}>Retry</button>
        </p>
      )}
      {(needsYou.data || updates.data || done.data || list.isError) && (
        <div className="ib">
          {(isWide || !current) && (
            <div>
              <div className="druks-tabs" role="tablist" aria-label="Inbox">
                {TABS.map((entry) => {
                  const count = entry.id !== 'done' && lists[entry.id].data?.length
                  return (
                    <button key={entry.id} className="druks-tab" role="tab" aria-selected={tab === entry} id={entry.id}
                      onClick={() => { setTab(entry); setOpen(undefined) }}>
                      {entry.label}{count ? <>{' '}<span className="ib-n">{count}</span></> : null}
                    </button>
                  )
                })}
              </div>
              {list.data && (
                <div role="tabpanel" aria-labelledby={tab.id}>
                  {!items.length && isWide && <p className="dim">{`${tab.emptyText}.`}</p>}
                  {items.map((item, index) => (
                    <ItemRow
                      key={itemId(item)}
                      item={item}
                      isOpen={item === current}
                      username={username}
                      onOpen={() => setOpen({ id: itemId(item), at: index })}
                    />
                  ))}
                  {tab.id === 'done' && done.hasNextPage && (
                    <button className="ib-item" disabled={done.isFetching} onClick={() => void done.fetchNextPage()}>
                      {done.isFetchingNextPage ? 'Loading older items…' : 'Load older items'}
                    </button>
                  )}
                </div>
              )}
            </div>
          )}
          {current && (
            <div className="ib-d" key={itemId(current)}>
              {!isWide && (
                <button className="druks-button druks-button--quiet druks-button--compact" onClick={() => setOpen(undefined)}>
                  <ArrowLeft size={16} aria-hidden="true" /> Back to the list
                </button>
              )}
              <ItemDetail item={current} apps={apps} username={username} isClosed={isClosed} onAnswer={onAnswer} />
            </div>
          )}
          {!current && list.data && !items.length && (
            tab.id === 'needs-you' ? <NothingNeedsYou /> : <div className="ib-none"><h2>{tab.emptyText}</h2></div>
          )}
        </div>
      )}
    </Page>
  )
}
