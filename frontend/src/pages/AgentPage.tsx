import { useEffect, useRef, useState } from 'react'
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, CalendarClock, Check, CircleCheck, CircleHelp, Copy, Ellipsis, Hash, Lock, MessageSquare, Pencil, Trash2, Users } from 'lucide-react'
import { Link, useLocation, useSearch } from 'wouter'

import { api, ApiError } from '../api/client'
import type { Account, AgentSchedule, MessageState, RunState, RunSummary } from '../api/types'
import { AgentDeleteDialog } from '../components/AgentDeleteDialog'
import { Button } from '../components/Control'
import { Menu } from '../components/Menu'
import { Markdown } from '../components/Markdown'
import { Page } from '../components/Page'
import { RelTime } from '../components/RelTime'
import { canEditAgent, canTalkToAgent, serviceSignIn } from '../lib/agents'
import { scheduleCadence } from '../lib/cron'
import { absTimeCompact, calendarDaysSince, clockTime, initials, money, timeAway } from '../lib/format'
import { harnessLabel, payerLabel } from '../lib/harnessDisplay'
import { useTimezone } from '../lib/preferences'
import { STATES } from '../lib/states'
import '../agents.css'

// An ask shows the turn that answers it in the words and colors of a run.
const ASK_STATES: Record<MessageState, RunState> = {
  pending: 'scheduled', deferred: 'scheduled', delivered: 'running', replied: 'finished',
  interrupted: 'cancelled', cancelled: 'cancelled', failed: 'failed',
}

function RunOrigin({ run, account }: { run: Pick<RunSummary, 'accountUsername' | 'room' | 'source' | 'scheduleId' | 'scheduleCron'>; account: Account }) {
  if (run.scheduleId) {
    const name = run.scheduleCron ? scheduleCadence(run.scheduleCron).name : ''
    return <>on its {name && `${name} `}schedule</>
  }
  return <>asked by {run.accountUsername === account.username ? 'you' : run.accountUsername} in {run.room ?? (run.source === 'slack' ? 'Slack' : 'Chat')}</>
}

export function AgentPage({ id, account }: { id: string; account: Account }) {
  const queryClient = useQueryClient()
  const [, navigate] = useLocation()
  const search = useSearch()
  const [createdId] = useState(() => new URLSearchParams(search).get('created') === '1' ? id : null)
  const created = createdId === id
  const timezone = useTimezone()
  const agentQuery = useQuery({ queryKey: ['agents', id], queryFn: () => api.agent(id), refetchInterval: 30_000 })
  const enabled = agentQuery.isSuccess
  const schedulesQuery = useQuery({ queryKey: ['agentSchedules', id], queryFn: () => api.agentSchedules(id), enabled, refetchInterval: 30_000 })
  const servicesQuery = useQuery({ queryKey: ['agentServices'], queryFn: api.agentServices, enabled })
  const waitingQuery = useQuery({ queryKey: ['agentWaiting', id], queryFn: () => api.agentWaiting(id), enabled, refetchInterval: 30_000 })
  const runsQuery = useInfiniteQuery({
    queryKey: ['agentRuns', id],
    queryFn: ({ pageParam }) => api.agentRuns(id, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (lastPage) => lastPage.nextCursor ?? undefined,
    enabled,
    refetchInterval: 30_000,
  })
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [menu, setMenu] = useState<HTMLButtonElement | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [showAll, setShowAll] = useState(false)
  const [copied, setCopied] = useState(false)
  const [isFolded, setIsFolded] = useState(false)
  const instructionText = useRef<HTMLDivElement>(null)
  const agent = agentQuery.data
  const runs = runsQuery.data?.pages.flatMap((page) => page.runs) ?? []
  const waiting = waitingQuery.data ?? []
  const schedules = schedulesQuery.data ?? []
  const canEdit = agent && canEditAgent(account, agent)
  const canChat = agent && canTalkToAgent(account, agent)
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
  }, [agent?.instructions, showAll])

  function closeMenu() {
    menu?.focus()
    setMenu(null)
  }

  async function changeSchedule(schedule: AgentSchedule, action: 'switch' | 'delete') {
    if (action === 'delete' && !window.confirm(`Delete the schedule ${schedule.task ?? schedule.tool}?`)) return
    setBusy(schedule.id)
    setError(null)
    try {
      if (action === 'delete') await api.stopSchedule(schedule.id)
      else await api.setScheduleEnabled(schedule.id, !schedule.isEnabled)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      await queryClient.invalidateQueries({ queryKey: ['agentSchedules', id] })
      setBusy(null)
    }
  }

  async function copyHandle() {
    try {
      await navigator.clipboard.writeText(handle)
      setCopied(true)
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
          <span className="druks-badge druks-badge--tinted">{agent.isPrivate ? <Lock size={16} aria-hidden="true" /> : <Users size={16} aria-hidden="true" />}{agent.isPrivate ? agent.ownerId === account.id ? 'Only you' : `Only ${agent.owner.username}` : 'Everyone'}</span>
          {agent.channelName && <span className="druks-badge druks-badge--tinted"><Hash size={16} aria-hidden="true" />{agent.channelName}</span>}
          {agent.ownerId !== account.id && <span className="agents-person"><span className="druks-avatar druks-avatar--small" aria-hidden="true">{initials(agent.owner.username)}</span><span>Owned by {agent.owner.username}</span></span>}
          <span className="agents-week">{created && !agent.activity.lastAskAt ? 'New · no runs yet' : <>Last 7 days: <strong>{agent.activity.runs}</strong> {agent.activity.runs === 1 ? 'run' : 'runs'} · <strong>{money(agent.activity.costUsd)}</strong> · <strong>{agent.activity.people}</strong> {agent.activity.people === 1 ? 'person' : 'people'}</>}</span>
        </div>
      </div>
      <div className="agents-detail-actions">
        {canChat ? <Link className="druks-button druks-button--primary" href={chatPath}><MessageSquare size={16} aria-hidden="true" />Chat</Link> : <Button variant="primary" disabled aria-describedby="chat-reason"><MessageSquare size={16} aria-hidden="true" />Chat</Button>}
        {canEdit && <>
          <Link className="druks-button" href={`/agents/${id}/edit`}><Pencil size={16} aria-hidden="true" />Edit</Link>
          <Button variant="quiet" iconOnly aria-label="More" title="More" aria-expanded={Boolean(menu)} disabled={Boolean(busy)} onClick={(event) => setMenu(menu ? null : event.currentTarget)}><Ellipsis size={16} aria-hidden="true" /></Button>
        </>}
        {!canEdit && <Link className="druks-button" href={`/agents/new?duplicate=${encodeURIComponent(id)}`}><Copy size={16} aria-hidden="true" />Duplicate</Link>}
        {menu && <Menu anchor={menu} onClose={closeMenu} className="agents-menu">
          <Link className="druks-button druks-button--quiet" href={`/agents/new?duplicate=${encodeURIComponent(id)}`} onClick={closeMenu}>Duplicate</Link>
          <Button variant="danger" onClick={() => { closeMenu(); setDeleting(true) }}>Delete</Button>
        </Menu>}
      </div>
    </header>
    {!canChat && <p id="chat-reason" className="agents-about-note">Only the owner can talk to this private agent.</p>}
    {error && <p role="alert" className="mcp-error">{error}</p>}
    {agentQuery.isError && <p role="alert">Could not refresh this agent. {agentQuery.error.message} <Button onClick={() => void agentQuery.refetch()}>Try again</Button></p>}
    {created && canChat && <div className="druks-callout druks-callout--success agents-callout agents-detail-callout" role="status">
      <CircleCheck size={20} aria-hidden="true" /><div><strong>{agent.name} is ready</strong><span>Talk to it in Chat, or write {handle} in any Slack channel.{agent.channelName && ` In #${agent.channelName}, @Druks alone reaches it.`}</span></div>
      <Link className="druks-button druks-button--primary druks-button--compact" href={chatPath}>Chat now</Link>
    </div>}
    {waitingQuery.isError && <p role="alert">Could not load the runs that wait for you. <Button onClick={() => void waitingQuery.refetch()}>Try again</Button></p>}
    {waiting.map((run) => <div key={run.id} className="druks-callout druks-callout--info agents-callout agents-detail-callout" role="status">
      <CircleHelp size={20} aria-hidden="true" /><div><strong>It waits for your answer</strong><span>{run.inputRequest?.label ?? run.task ?? run.label} · <RunOrigin run={run} account={account} /> · <RelTime iso={run.updatedAt} /></span></div>
      <Link className="druks-button druks-button--primary druks-button--compact" href={`/runs/${run.id}`}>Answer</Link>
    </div>)}
    <div className="agents-detail-columns"><div className="agents-detail-main">
      <section className="druks-panel agents-card" aria-labelledby="agent-runs">
        <div className="druks-section-header"><h2 id="agent-runs">Recent runs</h2></div>
        {runsQuery.isPending && <p role="status">Loading runs…</p>}
        {runsQuery.isError && <p role="alert">Could not load the runs. <Button onClick={() => void (runsQuery.isFetchNextPageError ? runsQuery.fetchNextPage() : runsQuery.refetch())}>Try again</Button></p>}
        {runsQuery.isSuccess && runs.length === 0 && <p className="agents-card-empty">No runs yet. Ask it something in Chat, or tag it in Slack.</p>}
        <ul className="agents-list">
          {runs.map((run) => {
            const runState = run.type === 'ask' ? ASK_STATES[run.state] : run.state
            const state = run.type === 'run' && run.state === 'parked'
              ? waiting.some((request) => request.id === run.id) ? 'Waits for your answer' : `Waits for ${run.inputRequest?.approver ?? run.accountUsername}'s answer`
              : runState === 'scheduled' ? 'Queued' : runState.charAt(0).toUpperCase() + runState.slice(1)
            return <li className="agents-item" key={run.id}>
              <span className="agents-dot" style={{ background: STATES[runState].color }} aria-hidden="true" />
              <span className="agents-item-text">{run.type === 'ask' ? <strong>{run.body || run.transcript || run.file?.name}</strong> : <Link href={`/runs/${run.id}`}>{run.task ?? run.label}</Link>}<span>{state} · <RunOrigin run={run} account={account} /> · {run.type === 'run' && run.scheduleId ? <time dateTime={run.createdAt}>{calendarDaysSince(new Date(run.createdAt), timezone) < 7 ? `${new Intl.DateTimeFormat('en-GB', { timeZone: timezone, weekday: 'long' }).format(new Date(run.createdAt))} ${clockTime(run.createdAt, timezone)}` : absTimeCompact(run.createdAt, timezone)}</time> : <RelTime iso={run.createdAt} />}</span></span>
              <span className="agents-cost">{money(run.type === 'ask' ? run.costUsd : run.agentCalls.reduce((sum, call) => sum + (call.costUsd ?? 0), 0))}</span>
            </li>
          })}
        </ul>
        {runsQuery.hasNextPage && <p className="agents-more"><button className="druks-action-link" disabled={runsQuery.isFetchingNextPage} onClick={() => void runsQuery.fetchNextPage()}>{runsQuery.isFetchingNextPage ? 'Loading…' : 'Show more'}</button></p>}
      </section>
      <section className="druks-panel agents-card" aria-labelledby="agent-schedules">
        <div className="druks-section-header"><h2 id="agent-schedules">Schedules</h2></div>
        {schedulesQuery.isPending && <p role="status">Loading schedules…</p>}
        {schedulesQuery.isError && <p role="alert">Could not load the schedules. <Button onClick={() => void schedulesQuery.refetch()}>Try again</Button></p>}
        {schedulesQuery.isSuccess && schedules.length === 0 && <p className="agents-card-empty">No schedules yet. In a chat, ask it to do a task every day or every week.</p>}
        <ul className="agents-list">
          {schedules.map((schedule) => {
            const title = schedule.task ?? schedule.tool
            const owner = schedule.accountId === account.id ? 'you' : schedule.accountUsername
            const daysAway = schedule.nextRunAt ? -calendarDaysSince(new Date(schedule.nextRunAt), timezone) : 0
            const next = schedule.nextRunAt ? daysAway === 1 ? 'tomorrow' : daysAway > 1 ? `in ${daysAway} days` : timeAway(schedule.nextRunAt) : ''
            return <li className="agents-item" key={schedule.id}>
              <CalendarClock size={16} aria-hidden="true" />
              <span className="agents-item-text"><strong>{title}</strong><span title={schedule.timezone}>{scheduleCadence(schedule.cron).description}{schedule.timezone !== timezone && ` (${schedule.timezone})`} · {schedule.room ? `reports in ${schedule.room}` : `reports to ${owner} in ${schedule.source === 'slack' ? 'Slack' : 'Chat'}`} · set by {owner} · {schedule.isEnabled ? `next ${next}` : 'Paused'}</span></span>
              {(account.role === 'admin' || schedule.accountId === account.id) && <span className="agents-item-end">
                <input type="checkbox" role="switch" className="druks-switch" checked={schedule.isEnabled} disabled={Boolean(busy)} aria-label={`Run ${title} on its schedule`} onChange={() => void changeSchedule(schedule, 'switch')} />
                <Button variant="quiet" size="compact" iconOnly aria-label={`Delete the schedule ${title}`} title="Delete schedule" disabled={Boolean(busy)} onClick={() => void changeSchedule(schedule, 'delete')}><Trash2 size={16} aria-hidden="true" /></Button>
              </span>}
            </li>
          })}
        </ul>
      </section>
      <section className="druks-panel agents-card" aria-labelledby="agent-instructions">
        <div className="druks-section-header"><h2 id="agent-instructions">Instructions</h2>{canEdit && <div className="druks-section-header__actions"><Link className="druks-action-link" href={`/agents/${id}/edit`}>Edit</Link></div>}</div>
        <div ref={instructionText} id="agent-instruction-text" className={`agents-instruction-text${showAll ? '' : ' agents-clamp'}`} data-folded={isFolded}><Markdown source={agent.instructions} /></div>
        {isFolded && !showAll && <p className="agents-more"><button className="druks-action-link" aria-expanded={false} aria-controls="agent-instruction-text" onClick={() => setShowAll(true)}>Show all</button></p>}
      </section>
    </div><aside className="agents-detail-aside">
      <section className="druks-panel agents-about" aria-labelledby="agent-slack">
        <h2 id="agent-slack">Talk to it in Slack</h2>
        <div className="agents-handle"><code>{handle}</code><Button variant="quiet" size="compact" iconOnly aria-label={`Copy ${handle}`} title={copied ? 'Copied' : 'Copy'} onClick={() => void copyHandle()}>{copied ? <Check size={16} aria-hidden="true" /> : <Copy size={16} aria-hidden="true" />}</Button></div>
        {copied && <span className="mcp-sr-only" role="status">Copied</span>}
        <p className="agents-about-note">Write it before your ask, in any channel.{agent.channelName && ` In #${agent.channelName}, @Druks alone reaches it.`}</p>
        <p className="agents-about-note">For a task every day or every week, ask it in a chat.</p>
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
          <div className="druks-description-list__item"><dt>Workflows</dt><dd><span className="agents-chips">{agent.workflows.map((kind) => <span className="druks-badge druks-badge--tinted" key={kind}><code>{kind}</code></span>)}</span>{agent.workflows.length === 0 && 'No workflows'}</dd></div>
          <div className="druks-description-list__item"><dt>Owner</dt><dd><span className="agents-person"><span className="druks-avatar druks-avatar--small" aria-hidden="true">{initials(agent.owner.username)}</span><span>{agent.owner.username}{agent.ownerId === account.id && ' (you)'}</span></span></dd></div>
        </dl>
        {!canEdit && <p className="agents-about-note">Only {agent.owner.username} and the admins can change it. Duplicate it to make your own version.</p>}
      </section>
    </aside></div>
    {deleting && <AgentDeleteDialog agent={agent} account={account} onClose={() => setDeleting(false)} onDeleted={() => navigate('/agents')} />}
  </Page>
}
