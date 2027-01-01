import { Fragment, useEffect, useRef, useState } from 'react'
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, Check, ChevronDown, ChevronRight, CircleCheck, CircleHelp, Copy, Ellipsis, Hash, Lock, MessageSquare, Pencil, Plus, Users } from 'lucide-react'
import { Link, useLocation, useSearch } from 'wouter'

import { api, ApiError } from '../api/client'
import type { Account, AgentChat, AgentLesson, AgentSchedule, ScheduleResult, RunSummary } from '../api/types'
import { AgentDeleteDialog } from '../components/AgentDeleteDialog'
import { Button, Textarea } from '../components/Control'
import { Menu } from '../components/Menu'
import { Markdown } from '../components/Markdown'
import { Page } from '../components/Page'
import { ScheduleWindow } from '../components/ScheduleWindow'
import { RelTime } from '../components/RelTime'
import { canEditAgent, serviceSignIn } from '../lib/agents'
import { cronWords, scheduleCadence } from '../lib/cron'
import { calendarDaysSince, clockTime, initials, money } from '../lib/format'
import { harnessLabel, payerLabel } from '../lib/harnessDisplay'
import { refreshInbox } from '../lib/inbox'
import { useTimezone } from '../lib/preferences'
import { ToolRow } from './ChatPage'
import { callWords, refreshSchedules, reportPlace, scheduleEntry, scheduleName } from '../lib/schedules'
import { uncapitalize, workflowAgent } from '../lib/workflows'
import '../agents.css'

function dayLabel(at: string, timeZone: string, withTime = false) {
  const date = new Date(at)
  const age = calendarDaysSince(date, timeZone)
  const day = age === 0 ? 'Today' : age === 1 ? 'Yesterday'
    : new Intl.DateTimeFormat('en-GB', age < 7 && withTime
      ? { timeZone, weekday: 'long' } : { timeZone, day: 'numeric', month: 'long' }).format(date)
  return withTime ? `${day} ${clockTime(at, timeZone)}` : day
}

function ResultText({ result }: { result: ScheduleResult | null }) {
  if (!result) return <span className="agents-no-run">No run yet</span>
  switch (result.state) {
    case 'skipped': return <span className="agents-failure">Did not start. {result.text}</span>
    case 'orphaned':
    case 'failed': return <span className="agents-failure">Failed.{result.text && ` ${result.text}`}</span>
    case 'finished': return <span>{result.text ?? 'Finished'}</span>
    case 'parked': return <span>Waits for an answer</span>
    case 'cancelled': return <span>Cancelled</span>
    default: return <span>Running</span>
  }
}

function ResultLinks({ result }: { result: ScheduleResult }) {
  if (!result.conversationId && !result.threadUrl) return null
  return <div className="agents-result-links">
    {result.conversationId && <Link className="druks-action-link" href={`/chat/${result.conversationId}`}>Open chat</Link>}
    {result.threadUrl && <a className="druks-action-link" href={result.threadUrl} target="_blank" rel="noreferrer">Open in Slack</a>}
  </div>
}

function ScheduleRow({ schedule, index, result }: { schedule: AgentSchedule; index: number; result: ScheduleResult | null }) {
  const [isOpen, setIsOpen] = useState(false)
  const timezone = useTimezone()
  const item = schedule.forEach[index]
  const name = item && callWords(item)
  const history = useInfiniteQuery({
    queryKey: ['scheduleRuns', schedule.id, index, item],
    queryFn: ({ pageParam }) => api.scheduleRuns(schedule.id, index, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.nextCursor,
    enabled: isOpen,
    refetchInterval: 30_000,
  })
  const mark = isOpen ? <ChevronDown size={16} aria-hidden="true" /> : <ChevronRight size={16} aria-hidden="true" />
  return <li>
    <button className="agents-schedule-row" type="button" disabled={!result} aria-expanded={isOpen} onClick={() => setIsOpen(!isOpen)}>
      {item && <code>{name || `Call ${index + 1}`}</code>}
      <ResultText result={result} />
      {result && <><time dateTime={result.createdAt}>{dayLabel(result.createdAt, timezone, true)}</time>{mark}</>}
    </button>
    {result && <ResultLinks result={result} />}
    {isOpen && <div className="agents-history">
      {history.isPending && <p role="status">Loading runs…</p>}
      {history.isSuccess && !history.data.pages.some((page) => page.runs.length) && <p>This call started no run.</p>}
      {history.isError && <p role="alert">Could not load the runs. <Button onClick={() => void (history.isFetchNextPageError ? history.fetchNextPage() : history.refetch())}>Try again</Button></p>}
      <ul>{history.data?.pages.flatMap((page) => page.runs).map((run) => {
        const when = <time dateTime={run.createdAt}>{dayLabel(run.createdAt, timezone, true)}</time>
        return <li key={run.runId ?? run.createdAt}>
          {run.runId ? <Link href={`/runs/${run.runId}`}>{when}</Link> : when}
          <div>
            <ResultText result={run} />
            <ResultLinks result={run} />
          </div>
        </li>
      })}</ul>
      <div>
        {history.hasNextPage && <button className="druks-action-link" disabled={history.isFetchingNextPage} onClick={() => void history.fetchNextPage()}>Older runs</button>}
        {!schedule.channel && schedule.conversationId && <Link className="druks-action-link" href={`/chat/${schedule.conversationId}`}>Reply in Chat</Link>}
      </div>
    </div>}
  </li>
}

function AddItem({ schedule }: { schedule: AgentSchedule }) {
  const client = useQueryClient()
  const [text, setText] = useState<string | null>(null)
  const add = useMutation({
    mutationFn: (item: string) => api.changeSchedule(schedule.id, {
      tool: schedule.tool, arguments: schedule.arguments!, cron: schedule.cron, for_each: [...schedule.forEach, { item }],
    }),
    onSuccess: async () => {
      await refreshSchedules(client)
      setText(null)
    },
  })
  if (text === null) return <li>
    <button type="button" className="agents-add-item" onClick={() => setText('')}><Plus size={16} aria-hidden="true" />Add another</button>
  </li>
  return <li>
    <form className="agents-add-form" onSubmit={(event) => {
      event.preventDefault()
      if (text.trim() && !add.isPending) add.mutate(text.trim())
    }}>
      <label><Plus size={16} aria-hidden="true" />
        <input aria-label="Add another" autoFocus value={text} disabled={add.isPending} onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Escape') {
              event.preventDefault()
              add.reset()
              setText(null)
            }
          }} />
      </label>
      {text.trim() && <button type="submit" disabled={add.isPending}>Add “{text.trim()}”</button>}
      {add.isError && <p role="alert">{add.error.message}</p>}
    </form>
  </li>
}

function ChatRow({ chat }: { chat: AgentChat }) {
  const timezone = useTimezone()
  return <li className="agents-item">
    <span className="agents-item-text">
      <Link href={`/chat/${chat.id}`}>{chat.title ?? 'New conversation'}</Link>
      <span>{[chat.channel && `In ${chat.channel}`, chat.reply].filter(Boolean).join(' · ')}</span>
    </span>
    <time dateTime={chat.lastMessageAt}>{dayLabel(chat.lastMessageAt, timezone)}</time>
  </li>
}

function LessonItem({ agentId, lesson, accepted, canEdit, account, isSelected = false }: { agentId: string; lesson: AgentLesson; accepted: AgentLesson[]; canEdit: boolean; account: Account; isSelected?: boolean }) {
  const client = useQueryClient()
  const item = useRef<HTMLLIElement>(null)
  useEffect(() => {
    if (isSelected) item.current?.scrollIntoView({ block: 'center' })
  }, [isSelected])
  const [text, setText] = useState<string | null>(null)
  const change = useMutation({
    mutationFn: ({ action, edited }: { action: Parameters<typeof api.changeLesson>[2]; edited?: string }) => api.changeLesson(agentId, lesson.id, action, edited),
    onSuccess: async () => {
      setText(null)
      if (isProposed) refreshInbox(client)
      await client.invalidateQueries({ queryKey: ['agentLessons', agentId] })
      // A move adds the lesson's text to the instructions.
      await client.invalidateQueries({ queryKey: ['agents', agentId] })
    },
  })
  const isProposed = lesson.state === 'proposed'
  const person = (who: Account) => who.id === account.id ? 'you' : who.username
  const replaced = accepted.filter((entry) => lesson.replaces.includes(entry.id))
  const isStale = isProposed && replaced.length < lesson.replaces.length
  const isBusy = change.isPending
  const outsideRead = lesson.outsideRead
  return <li className="agents-lesson" ref={item} aria-current={isSelected || undefined}>
    {text === null ? <p>{lesson.text}</p> : <form className="agents-lesson-form" onSubmit={(event) => {
      event.preventDefault()
      if (text.trim()) change.mutate({ action: isProposed ? 'accept' : 'edit', edited: text.trim() })
    }}>
      <Textarea aria-label="Lesson" rows={3} autoFocus value={text} disabled={isBusy} onChange={(event) => setText(event.target.value)} />
      <div className="agents-lesson-actions">
        <Button type="submit" variant="primary" size="compact" disabled={isBusy || !text.trim()}>{isProposed ? 'Accept' : 'Save'}</Button>
        <Button size="compact" disabled={isBusy} onClick={() => { change.reset(); setText(null) }}>Cancel</Button>
      </div>
    </form>}
    <span className="agents-lesson-meta">
      {[`Corrected by ${person(lesson.correctedBy)}`, lesson.decidedBy && `accepted by ${person(lesson.decidedBy)}`, lesson.isEdited && 'edited'].filter(Boolean).join(' · ')}
      {lesson.conversationId && <> · <Link href={`/chat/${lesson.conversationId}`}>Open the conversation</Link></>}
    </span>
    {lesson.isFlagged && <span className="druks-badge druks-badge--tinted">The conversation read outside content</span>}
    {outsideRead && <ToolRow call={{ toolCallId: lesson.id, title: outsideRead.title, rawInput: outsideRead.input }} isInputOnly />}
    {isStale && <span className="agents-lesson-meta">It replaces a lesson that changed after it was proposed. Decline it, and a later review can propose its rule again.</span>}
    {!isStale && isProposed && replaced.length > 0 && <div className="agents-lesson-replaces">
      <span>It replaces:</span>
      <ul>{replaced.map((entry) => <li key={entry.id}>{entry.text}</li>)}</ul>
    </div>}
    {canEdit && text === null && <div className="agents-lesson-actions">
      {isProposed ? <>
        {!isStale && <>
          <Button variant="primary" size="compact" disabled={isBusy} onClick={() => change.mutate({ action: 'accept' })}>Accept</Button>
          <Button size="compact" disabled={isBusy} onClick={() => setText(lesson.text)}>Edit</Button>
        </>}
        <Button size="compact" disabled={isBusy} onClick={() => change.mutate({ action: 'decline' })}>Decline</Button>
      </> : <>
        <Button size="compact" disabled={isBusy} onClick={() => setText(lesson.text)}>Edit</Button>
        <Button size="compact" disabled={isBusy} onClick={() => change.mutate({ action: 'retire' })}>Retire</Button>
        {lesson.replaces.length > 0 && <Button size="compact" disabled={isBusy} onClick={() => change.mutate({ action: 'roll-back' })}>Roll back</Button>}
        <Button size="compact" disabled={isBusy} onClick={() => change.mutate({ action: 'move' })}>Move to instructions</Button>
      </>}
    </div>}
    {change.isError && <p role="alert">{change.error.message}</p>}
  </li>
}

function PastLesson({ lesson, account }: { lesson: AgentLesson; account: Account }) {
  const person = (who: Account) => who.id === account.id ? 'you' : who.username
  const outcome = lesson.state === 'declined' && lesson.decidedBy && lesson.decidedAt
    ? <>Declined by {person(lesson.decidedBy)} <RelTime iso={lesson.decidedAt} /></>
    : lesson.state === 'moved' && lesson.retiredBy && lesson.retiredAt
      ? <>Corrected by {person(lesson.correctedBy)}{lesson.decidedBy && ` · accepted by ${person(lesson.decidedBy)}`} · moved to the instructions by {person(lesson.retiredBy)} <RelTime iso={lesson.retiredAt} /></>
      : lesson.retiredBy && lesson.retiredAt
        ? <>Retired by {person(lesson.retiredBy)} <RelTime iso={lesson.retiredAt} /></>
        : 'Replaced by a newer lesson'
  return <li className="agents-lesson">
    <p>{lesson.text}</p>
    <span className="agents-lesson-meta">{outcome}</span>
  </li>
}

function RunOrigin({ run, account }: { run: Pick<RunSummary, 'accountUsername' | 'room' | 'channel' | 'scheduleId' | 'scheduleCron'>; account: Account }) {
  if (run.scheduleId) {
    const name = run.scheduleCron ? scheduleCadence(run.scheduleCron).name : ''
    return <>on its {name && `${name} `}schedule</>
  }
  return <>asked by {run.accountUsername === account.username ? 'you' : run.accountUsername} in {run.room ?? run.channel ?? 'Chat'}</>
}

export function AgentPage({ id, account }: { id: string; account: Account }) {
  const queryClient = useQueryClient()
  const [, navigate] = useLocation()
  const search = useSearch()
  const [createdId] = useState(() => new URLSearchParams(search).get('created') === '1' ? id : null)
  const isCreated = createdId === id
  const [selectedLesson] = useState(() => new URLSearchParams(search).get('lesson'))
  const timezone = useTimezone()
  const agentQuery = useQuery({ queryKey: ['agents', id], queryFn: () => api.agent(id), refetchInterval: 30_000 })
  const hasAgent = agentQuery.isSuccess
  const schedulesQuery = useQuery({ queryKey: ['agentSchedules', id], queryFn: () => api.agentSchedules(id), enabled: hasAgent, refetchInterval: 30_000 })
  const servicesQuery = useQuery({ queryKey: ['agentServices'], queryFn: api.agentServices, enabled: hasAgent })
  const waitingQuery = useQuery({ queryKey: ['agentWaiting', id], queryFn: () => api.agentWaiting(id), enabled: hasAgent, refetchInterval: 30_000 })
  const lessonsQuery = useQuery({ queryKey: ['agentLessons', id], queryFn: () => api.agentLessons(id), enabled: hasAgent, refetchInterval: 30_000 })
  const chats = useQuery({ queryKey: ['agentConversations', id], queryFn: () => api.agentConversations(id), enabled: hasAgent, refetchInterval: 30_000 })
  const current = chats.data?.find((chat) => chat.isCurrent)
  const older = chats.data?.filter((chat) => !chat.isCurrent) ?? []
  const [isShowingOlder, setIsShowingOlder] = useState(false)
  const [isShowingPast, setIsShowingPast] = useState(false)
  const [openId, setOpenId] = useState('')
  const [busyId, setBusyId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [menu, setMenu] = useState<HTMLButtonElement | null>(null)
  const [isDeleting, setIsDeleting] = useState(false)
  const [isShowingAll, setIsShowingAll] = useState(false)
  const [isCopied, setIsCopied] = useState(false)
  const [isFolded, setIsFolded] = useState(false)
  const instructionText = useRef<HTMLDivElement>(null)
  const agent = agentQuery.data
  const waiting = waitingQuery.data ?? []
  const schedules = schedulesQuery.data ?? []
  const lessons = lessonsQuery.data ?? []
  const proposals = lessons.filter((lesson) => lesson.state === 'proposed')
  const accepted = lessons.filter((lesson) => lesson.state === 'accepted')
  const past = lessons.filter((lesson) => lesson.state === 'declined' || lesson.state === 'retired' || lesson.state === 'moved')
  const openSchedule = schedules.find((schedule) => schedule.id === openId)
  const canEdit = agent && canEditAgent(account, agent)
  const chatPath = `/chat?agent=${encodeURIComponent(id)}`
  const handle = `@Druks ${agent?.name ?? ''}`

  useEffect(() => {
    const params = new URLSearchParams(search)
    if (params.has('created')) {
      params.delete('created')
      navigate(`/agents/${id}${params.size ? `?${params}` : ''}`, { replace: true })
    }
  }, [id, navigate, search])

  useEffect(() => {
    const element = instructionText.current
    if (element) {
      const measure = () => setIsFolded(element.scrollHeight > element.clientHeight)
      measure()
      const observer = new ResizeObserver(measure)
      observer.observe(element)
      return () => observer.disconnect()
    }
    return undefined
  }, [agent?.instructions, isShowingAll])

  function closeMenu() {
    menu?.focus()
    setMenu(null)
  }

  async function toggleSchedule(schedule: AgentSchedule) {
    setBusyId(schedule.id)
    setError(null)
    try {
      await api.setScheduleEnabled(schedule.id, !schedule.isEnabled)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      await refreshSchedules(queryClient)
      setBusyId(null)
    }
  }

  async function copyHandle() {
    try {
      await navigator.clipboard.writeText(handle)
      setIsCopied(true)
    } catch {
      setError('Could not copy the handle. Select it and copy it.')
    }
  }

  const isMissing = agentQuery.error instanceof ApiError && agentQuery.error.status === 404
  if (!agent || isMissing) return <Page inset>
    <Link className="agents-crumb" href="/agents"><ArrowLeft size={16} aria-hidden="true" />Agents</Link>
    {agentQuery.isPending && <p role="status">Loading agent…</p>}
    {agentQuery.isError && <p role="alert">{agentQuery.error.message} <Button onClick={() => void agentQuery.refetch()}>Try again</Button></p>}
  </Page>

  return <Page inset className="agent-detail-page">
    <Link className="agents-crumb" href="/agents"><ArrowLeft size={16} aria-hidden="true" />Agents</Link>
    <header className="agents-detail-head">
      <span className="druks-avatar druks-avatar--large" aria-hidden="true">{agent.picture ? <img src={agent.picture.url} alt="" /> : initials(agent.name)}</span>
      <div>
        <h1>{agent.name}</h1>
        <p>{agent.description}</p>
        <div className="agents-detail-meta">
          <span className="druks-badge druks-badge--tinted">{agent.isPrivate ? <Lock size={16} aria-hidden="true" /> : <Users size={16} aria-hidden="true" />}{agent.isPrivate ? 'Only you' : 'Everyone'}</span>
          {agent.channelName && <span className="druks-badge druks-badge--tinted"><Hash size={16} aria-hidden="true" />{agent.channelName}</span>}
          {agent.owner && agent.ownerId !== account.id && <span className="agents-person"><span className="druks-avatar druks-avatar--small" aria-hidden="true">{initials(agent.owner.username)}</span><span>Owned by {agent.owner.username}</span></span>}
          <span className="agents-week">{isCreated && !agent.activity.lastAskAt ? 'New · no runs yet' : <>Last 7 days: <strong>{agent.activity.runs}</strong> {agent.activity.runs === 1 ? 'run' : 'runs'} · <strong>{money(agent.activity.costUsd)}</strong> · <strong>{agent.activity.people}</strong> {agent.activity.people === 1 ? 'person' : 'people'}</>}</span>
        </div>
      </div>
      <div className="agents-detail-actions">
        <Link className="druks-button druks-button--primary" href={chatPath}><MessageSquare size={16} aria-hidden="true" />Chat</Link>
        {canEdit && <>
          <Link className="druks-button" href={`/agents/${id}/edit`}><Pencil size={16} aria-hidden="true" />Edit</Link>
          <Button variant="quiet" iconOnly aria-label="More" title="More" aria-expanded={Boolean(menu)} disabled={Boolean(busyId)} onClick={(event) => setMenu(menu ? null : event.currentTarget)}><Ellipsis size={16} aria-hidden="true" /></Button>
        </>}
        {!canEdit && <Link className="druks-button" href={`/agents/new?duplicate=${encodeURIComponent(id)}`}><Copy size={16} aria-hidden="true" />Duplicate</Link>}
        {menu && <Menu anchor={menu} onClose={closeMenu} className="agents-menu">
          <Link className="druks-button druks-button--quiet" href={`/agents/new?duplicate=${encodeURIComponent(id)}`} onClick={closeMenu}>Duplicate</Link>
          <Button variant="danger" onClick={() => { closeMenu(); setIsDeleting(true) }}>Delete</Button>
        </Menu>}
      </div>
    </header>
    {error && <p role="alert" className="mcp-error">{error}</p>}
    {agentQuery.isError && <p role="alert">Could not refresh this agent. {agentQuery.error.message} <Button onClick={() => void agentQuery.refetch()}>Try again</Button></p>}
    {isCreated && <div className="druks-callout druks-callout--success agents-callout agents-detail-callout" role="status">
      <CircleCheck size={20} aria-hidden="true" /><div><strong>{agent.name} is ready</strong><span>Talk to it in Chat, or write {handle} in any Slack channel.{agent.channelName && ` In #${agent.channelName}, @Druks alone reaches it.`}</span></div>
      <Link className="druks-button druks-button--primary druks-button--compact" href={chatPath}>Chat now</Link>
    </div>}
    {waitingQuery.isError && <p role="alert">Could not load the runs that wait for you. <Button onClick={() => void waitingQuery.refetch()}>Try again</Button></p>}
    {waiting.map((run) => <div key={run.id} className="druks-callout druks-callout--info agents-callout agents-detail-callout" role="status">
      <CircleHelp size={20} aria-hidden="true" /><div><strong>It waits for your answer</strong><span>{run.inputRequest?.label ?? run.task ?? run.label} · <RunOrigin run={run} account={account} /> · <RelTime iso={run.updatedAt} /></span></div>
      <Link className="druks-button druks-button--primary druks-button--compact" href={`/runs/${run.id}`}>Answer</Link>
    </div>)}
    <div className="agents-detail-columns"><div className="agents-detail-main">
      <section className="druks-panel agents-card" aria-labelledby="agent-schedules">
        <div className="druks-section-header">
          <h2 id="agent-schedules">Schedules</h2>
          <Button size="compact" aria-label="New schedule" onClick={() => setOpenId('new')}><Plus size={16} aria-hidden="true" />New</Button>
        </div>
        {schedulesQuery.isPending && <p role="status">Loading schedules…</p>}
        {schedulesQuery.isError && <p role="alert">Could not load the schedules. <Button onClick={() => void schedulesQuery.refetch()}>Try again</Button></p>}
        {schedulesQuery.isSuccess && !schedules.length && <p className="agents-card-empty">No schedules yet.</p>}
        {schedules.map((schedule) => {
          const title = scheduleName(schedule)
          const isOwner = schedule.accountId === account.id
          return <Fragment key={schedule.id}>
            <div className="agents-schedule-title">
              <div>
                <button type="button" onClick={() => setOpenId(schedule.id)}>{title}</button>
                <span>{cronWords(schedule.cron)} · reports in {reportPlace(schedule)}{!isOwner && ` · set by ${schedule.accountUsername}`}{schedule.timezone !== timezone && ` · ${schedule.timezone}`}{!schedule.isEnabled && ' · Paused'}</span>
              </div>
              {(isOwner || account.role === 'admin') && <input type="checkbox" role="switch" className="druks-switch" checked={schedule.isEnabled} disabled={Boolean(busyId)} aria-label={`Run ${title} on its schedule`} onChange={() => void toggleSchedule(schedule)} />}
            </div>
            {schedule.results.length > 0 && <ul className="agents-schedule-rows">
              {schedule.results.map((result, index) => <ScheduleRow key={JSON.stringify(schedule.forEach[index]) ?? 'single'} schedule={schedule} index={index} result={result} />)}
              {isOwner && schedule.task && schedule.forEach.length > 0 && <AddItem schedule={schedule} />}
            </ul>}
          </Fragment>
        })}
      </section>
      <section className="druks-panel agents-card" aria-labelledby="agent-chat">
        <div className="druks-section-header">
          <h2 id="agent-chat">Your chat</h2>
          <Link className="druks-button druks-button--compact" aria-label="New chat" href={`/chat/new?agent=${encodeURIComponent(id)}`}><Plus size={16} aria-hidden="true" />New</Link>
        </div>
        {chats.isPending && <p role="status">Loading chats…</p>}
        {chats.isError && <p role="alert">Could not load your chats. <Button onClick={() => void chats.refetch()}>Try again</Button></p>}
        {chats.isSuccess && !current && <p className="agents-card-empty">You have no chat with this agent in Druks yet.</p>}
        {current && <ul className="agents-list"><ChatRow chat={current} /></ul>}
        {older.length > 0 && <>
          <p className="agents-more"><button type="button" className={isShowingOlder ? 'agents-older' : 'druks-action-link'} aria-expanded={isShowingOlder} onClick={() => setIsShowingOlder(!isShowingOlder)}>Older chats</button></p>
          {isShowingOlder && <ul className="agents-list">{older.map((chat) => <ChatRow key={chat.id} chat={chat} />)}</ul>}
        </>}
      </section>
      <section className="druks-panel agents-card" aria-labelledby="agent-instructions">
        <div className="druks-section-header"><h2 id="agent-instructions">Instructions</h2>{canEdit && <div className="druks-section-header__actions"><Link className="druks-action-link" href={`/agents/${id}/edit`}>Edit</Link></div>}</div>
        <div ref={instructionText} id="agent-instruction-text" className={`agents-instruction-text${isShowingAll ? '' : ' agents-clamp'}`} data-folded={isFolded}><Markdown source={agent.instructions} /></div>
        {isFolded && !isShowingAll && <p className="agents-more"><button className="druks-action-link" aria-expanded={false} aria-controls="agent-instruction-text" onClick={() => setIsShowingAll(true)}>Show all</button></p>}
      </section>
      <section className="druks-panel agents-card" aria-labelledby="agent-lessons">
        <div className="druks-section-header"><h2 id="agent-lessons">Lessons</h2></div>
        {lessonsQuery.isPending && <p role="status">Loading lessons…</p>}
        {lessonsQuery.isError && <p role="alert">Could not load the lessons. <Button onClick={() => void lessonsQuery.refetch()}>Try again</Button></p>}
        {proposals.length > 0 && <>
          <h3 className="agents-lesson-heading">Waiting for your decision</h3>
          <ul className="agents-lessons">{proposals.map((lesson) => <LessonItem key={lesson.id} agentId={id} lesson={lesson} accepted={accepted} canEdit={Boolean(canEdit)} account={account} isSelected={lesson.id === selectedLesson} />)}</ul>
          <h3 className="agents-lesson-heading">Accepted</h3>
        </>}
        {lessonsQuery.isSuccess && !accepted.length && <p className="agents-card-empty">No accepted lessons. The agent reads each accepted lesson after its instructions.</p>}
        <ul className="agents-lessons">{accepted.map((lesson) => <LessonItem key={lesson.id} agentId={id} lesson={lesson} accepted={accepted} canEdit={Boolean(canEdit)} account={account} isSelected={lesson.id === selectedLesson} />)}</ul>
        {past.length > 0 && <>
          <p className="agents-more"><button type="button" className={isShowingPast ? 'agents-older' : 'druks-action-link'} aria-expanded={isShowingPast} onClick={() => setIsShowingPast(!isShowingPast)}>Declined, retired and moved</button></p>
          {isShowingPast && <ul className="agents-lessons">{past.map((lesson) => <PastLesson key={lesson.id} lesson={lesson} account={account} />)}</ul>}
        </>}
      </section>
    </div><aside className="agents-detail-aside">
      <section className="druks-panel agents-about" aria-labelledby="agent-slack">
        <h2 id="agent-slack">Talk to it in Slack</h2>
        <div className="agents-handle"><code>{handle}</code><Button variant="quiet" size="compact" iconOnly aria-label={`Copy ${handle}`} title={isCopied ? 'Copied' : 'Copy'} onClick={() => void copyHandle()}>{isCopied ? <Check size={16} aria-hidden="true" /> : <Copy size={16} aria-hidden="true" />}</Button></div>
        {isCopied && <span className="mcp-sr-only" role="status">Copied</span>}
        <p className="agents-about-note">Write it before your ask, in any channel.{agent.channelName && ` In #${agent.channelName}, @Druks alone reaches it.`}</p>
      </section>
      <section className="druks-panel agents-about" aria-labelledby="agent-setup">
        <h2 id="agent-setup">Setup</h2>
        <dl className="druks-description-list">
          <div className="druks-description-list__item"><dt>Runs on</dt><dd>{agent.modelLabel}<small>in {harnessLabel(agent.harness)}{agent.billing && ` · paid with ${payerLabel(agent.billing, account.id)}`}</small>{!agent.billing && <small>Could not read who pays.</small>}</dd></div>
          <div className="druks-description-list__item"><dt>Skills</dt><dd><span className="agents-chips">{agent.skills.map((skill) => <span className="druks-badge druks-badge--tinted" key={skill}><code>{skill}</code></span>)}</span>{agent.skills.length === 0 && 'No skills'}</dd></div>
          <div className="druks-description-list__item"><dt>Services</dt><dd>{agent.services.length === 0 ? 'No services' : <>
            <ul className="agents-services">{agent.services.map((name) => {
              const service = servicesQuery.data?.find((entry) => entry.name === name)
              return <li key={name}>{service?.title ?? name}{servicesQuery.isSuccess && <small>{serviceSignIn(service)}</small>}</li>
            })}</ul>
            <small>When you ask it, it acts with your sign-in at these services, and at no other.</small>
          </>}</dd></div>
          <div className="druks-description-list__item"><dt>Slug</dt><dd><code>{agent.slug}</code><small>The file of a workflow names this agent with <code>agent: {agent.slug}</code>.</small></dd></div>
          <div className="druks-description-list__item"><dt>Workflows</dt><dd><span className="agents-chips">{agent.workflows.map(({ kind, agent: source }) => <span className="druks-badge druks-badge--tinted" key={kind}><code>{kind}</code>{source.startsWith('{{') && ` ${uncapitalize(workflowAgent(source, []))}`}</span>)}</span>{agent.workflows.length === 0 && 'No workflows'}</dd></div>
          <div className="druks-description-list__item"><dt>Owner</dt><dd>{agent.owner ? <span className="agents-person"><span className="druks-avatar druks-avatar--small" aria-hidden="true">{initials(agent.owner.username)}</span><span>{agent.owner.username}{agent.ownerId === account.id && ' (you)'}</span></span> : 'No owner'}</dd></div>
        </dl>
        {!canEdit && <p className="agents-about-note">Only {agent.owner ? `${agent.owner.username} and the admins` : 'admins'} can change it. Duplicate it to make your own version.</p>}
      </section>
    </aside></div>
    {(openSchedule || openId === 'new') && <ScheduleWindow key={openId} agentId={id}
      entry={openSchedule ? scheduleEntry(openSchedule, account.id === openSchedule.accountId || account.role === 'admin') : undefined}
      onClose={() => setOpenId('')} />}
    {isDeleting && <AgentDeleteDialog agent={agent} account={account} onClose={() => setIsDeleting(false)} onDeleted={() => navigate('/agents')} />}
  </Page>
}
