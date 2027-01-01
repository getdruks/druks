import { useEffect, useId, useLayoutEffect, useReducer, useRef, useState } from 'react'
import type { ToolCall } from '@agentclientprotocol/sdk'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowDown, ArrowLeft, ArrowUp, Bot, Check, ChevronRight, MessageSquare, Pin, Plus, Search, Settings, X,
} from 'lucide-react'
import { useStickToBottom } from 'use-stick-to-bottom'
import { Link, useLocation, useSearch } from 'wouter'

import { api, ApiError, identityApi, UnauthorizedError } from '../api/client'
import type { Account, Field } from '../api/types'
import { appLabel } from '../apps/registry'
import { chatApi } from '../chat/api'
import {
  compareConversations, conversationReducer, conversationTitle, formAnswer, formErrors, getUnansweredMessage, initialConversation, onboardingSteps, questionAnswer, savedReplyRows, threadRows,
  type ActiveRun, type Choice, type Conversation, type ConversationAction, type ConversationSummary, type Message, type Question, type ReplyBlock, type ReplyRow,
} from '../chat/state'
import { BrowserScreenshot } from '../components/BrowserScreenshot'
import { WatchBrowser } from '../components/WatchBrowser'
import { browserScreenshot, browserTool } from '../lib/browser'
import { Button, Select } from '../components/Control'
import { Markdown } from '../components/Markdown'
import { Page } from '../components/Page'
import { AppPagesProvider } from '../druksui/AppPage'
import { AppSurface } from '../druksui/AppSurface'
import { Blocks } from '../druksui/Blocks'
import { Fields } from '../druksui/Fields'
import { useFieldState } from '../druksui/Form'
import { HasTextFormContext, pageQueryKey } from '../druksui/pages'
import { PageHeading } from '../components/PageHeading'
import { CHANNELS, type ChannelSource } from '../lib/channels'
import { refreshInbox, updatesQuery } from '../lib/inbox'
import { useFormatters } from '../lib/preferences'
import { calendarDaysSince } from '../lib/format'
import { phaseLine } from '../lib/phase'
import '../chat.css'

const conversationListKey = ['chat', 'conversations']
const conversationIdPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const stoppedTurns: Partial<Record<NonNullable<Message['state']>, { title: string, detail: string }>> = {
  interrupted: { title: 'Interrupted', detail: 'This turn stopped before it finished.' },
  cancelled: { title: 'Cancelled', detail: 'You stopped this turn.' },
  failed: { title: 'Failed', detail: 'Druks could not start this turn.' },
}

export function ChatPage({ id, account }: { id?: string; account: Account }) {
  const [, navigate] = useLocation()
  const queryClient = useQueryClient()
  const [drafts, setDrafts] = useState<Record<string, string>>({})
  const searchParams = new URLSearchParams(useSearch())
  const agentId = searchParams.get('agent') ?? ''
  function setAgentId(value: string) {
    if (value) searchParams.set('agent', value)
    else searchParams.delete('agent')
    const query = searchParams.toString()
    navigate(`${id ? `/chat/${id}` : '/chat/new'}${query ? `?${query}` : ''}`, { replace: true })
  }
  const [selectedSource, setSelectedSource] = useState('')
  const [search, setSearch] = useState('')
  const [now, setNow] = useState(() => new Date())
  const [snapshot, setSnapshot] = useState<Conversation>()
  const list = useQuery({ queryKey: conversationListKey, queryFn: chatApi.list, refetchInterval: 10_000 })
  const openingAgent = !id && Boolean(agentId)
  useEffect(() => {
    if (openingAgent && list.isSuccess && !list.isFetching) {
      const current = list.data
        .filter((chat) => chat.agentId === agentId && chat.source === 'web' && chat.kind === 'default')
        .sort((left, right) => Date.parse(right.createdAt) - Date.parse(left.createdAt) || right.id.localeCompare(left.id))[0]
      navigate(current ? `/chat/${current.id}` : `/chat/new?agent=${encodeURIComponent(agentId)}`, { replace: true })
    }
  }, [agentId, list.data, list.isFetching, list.isSuccess, navigate, openingAgent])
  const pin = useMutation({
    mutationFn: ({ id, isPinned }: { id: string; isPinned: boolean }) => chatApi.setPinned(id, isPinned),
    onSuccess: (summary) => {
      queryClient.setQueryData<ConversationSummary[]>(conversationListKey, (current = []) =>
        current.map((conversation) => conversation.id === summary.id ? summary : conversation).sort(compareConversations),
      )
      void queryClient.invalidateQueries({ queryKey: conversationListKey })
    },
  })
  const format = useFormatters()
  const draftKey = id ?? 'new'
  const conversationId = id && id !== 'new' ? id : undefined
  const groups = new Map<string, ConversationSummary[]>([
    ['Pinned', []], ['Today', []], ['Yesterday', []], ['Earlier', []],
  ])
  const openConversation = list.data?.find((conversation) => conversation.id === conversationId)
  const shownConversation = openConversation
    ?? (snapshot && snapshot.id === conversationId && !snapshot.deletedAt ? snapshot : undefined)
  const sources = (Object.keys(CHANNELS) as ChannelSource[])
    .filter((source) => list.data?.some((conversation) => conversation.source === source))
  const channel = sources.find((source) => source === selectedSource)
  if (selectedSource && !channel) setSelectedSource('')
  const searchText = search.trim().toLowerCase()
  const titleMatches = (list.data ?? [])
    .filter((conversation) => conversationTitle(conversation).toLowerCase().includes(searchText))
    .sort(compareConversations)
  const matches = channel ? titleMatches.filter((conversation) => conversation.source === channel) : titleMatches
  for (const conversation of matches) {
    const daysAgo = calendarDaysSince(new Date(conversation.lastMessageAt), format.timezone, now)
    let group: string
    if (conversation.isPinned) group = 'Pinned'
    else if (daysAgo === 0) group = 'Today'
    else if (daysAgo === 1) group = 'Yesterday'
    else group = 'Earlier'
    groups.get(group)!.push(conversation)
  }

  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), 30_000)
    return () => clearInterval(timer)
  }, [])

  function togglePinned(conversation: ConversationSummary) {
    pin.mutate({ id: conversation.id, isPinned: !conversation.isPinned })
  }

  if (conversationId !== undefined && !conversationIdPattern.test(conversationId)) {
    return <Page inset><p role="alert">Conversation not found.</p><Link href="/chat">Back to conversations</Link></Page>
  }

  const headerLink = shownConversation?.agentId ? (
    <Link
      href={`/agents/${shownConversation.agentId}`}
      className="druks-button druks-button--compact"
      title="Open this agent's page"
    >
      <Bot size={16} aria-hidden="true" />
      {shownConversation.agentName}
    </Link>
  ) : (
    <Link
      href="/apps/chat/settings"
      className="druks-button druks-button--compact"
      aria-label="Chat Settings"
      title="Chat Settings"
    >
      <Settings size={16} aria-hidden="true" />
      Chat Settings
    </Link>
  )

  return (
    <Page
      className={`page-chat${id || agentId ? ' has-conversation' : ''}`}
      scroll="internal"
      inset
      header={
        <PageHeading
          title="Chat"
          icon={<MessageSquare aria-hidden="true" />}
          actions={account.role === 'admin' ? headerLink : undefined}
        />
      }
    >
      {pin.isError && <div className="chat-pin-error" role="alert">
        <span>Could not save the pin.</span>
        <button className="druks-button druks-button--compact" onClick={() => pin.mutate(pin.variables)}>Try again</button>
        <button className="druks-button druks-button--compact druks-button--icon-only" aria-label="Dismiss pin error" onClick={() => pin.reset()}><X size={16} /></button>
      </div>}
      <aside className="chat-list druks-panel" aria-label="Conversations">
        <header className="chat-list-head">
          <Select compact aria-label="Channel" value={channel ?? ''} onChange={(event) => setSelectedSource(event.target.value)}>
            <option value="">All channels</option>
            {sources.map((source) => <option key={source} value={source}>{CHANNELS[source].name}</option>)}
          </Select>
          <label className="chat-search druks-field druks-field--compact">
            <Search size={15} aria-hidden="true" />
            <input type="search" aria-label="Search conversations" placeholder="Search conversations" value={search} onChange={(event) => setSearch(event.target.value)} />
          </label>
          <Link href="/chat/new" className="druks-button druks-button--primary druks-button--compact druks-button--icon-only" aria-label="New conversation" title="New conversation">
            <Plus size={19} aria-hidden="true" />
          </Link>
        </header>
        <div className="chat-list-body">
          {list.isPending && <p className="chat-notice" role="status">Loading conversations…</p>}
          {list.isError && <div className="chat-notice" role="alert">
            <p>Could not load conversations.</p>
            <button className="druks-button druks-button--compact" onClick={() => void list.refetch()}>Try again</button>
          </div>}
          {list.isSuccess && list.data.length === 0 && <p className="chat-notice">Your conversations will appear here.</p>}
          {list.isSuccess && channel && titleMatches.length > 0 && matches.length === 0 && <div className="chat-notice" role="status">
            <p>No matching {CHANNELS[channel].name} conversations.</p>
            <Button size="compact" onClick={() => setSelectedSource('')}>Search all channels</Button>
          </div>}
          {list.isSuccess && list.data.length > 0 && titleMatches.length === 0 && <div className="chat-notice" role="status">
            <p>No matching conversations.</p>
            <Button size="compact" onClick={() => setSearch('')}>Clear search</Button>
          </div>}
          {Array.from(groups, ([day, conversations]) => conversations.length > 0 && <section key={day} aria-label={day}>
            <h2 className="chat-day">{day}</h2>
            {conversations.map((conversation) => <div className="chat-list-row" key={conversation.id} data-selected={conversation.id === conversationId}>
              <Link href={`/chat/${conversation.id}`} className="chat-list-item" aria-current={conversation.id === conversationId ? 'page' : undefined}>
                <span className="chat-list-title" title={conversationTitle(conversation)}>{conversationTitle(conversation)}</span>
                <time dateTime={conversation.lastMessageAt} title={format.absTime(conversation.lastMessageAt)}>
                  {format.absTimeCompact(conversation.lastMessageAt)}
                </time>
                <span className="chat-list-status">
                  <ChannelIcon source={conversation.source} size={14} />
                  {conversation.activeMessageId
                    ? <><span className="chat-activity-dot" />{conversation.agentName ?? 'Agent'} is replying</>
                    : <span>
                      {CHANNELS[conversation.source].name}
                      {conversation.agentName && <> <span aria-hidden="true">/</span> {conversation.agentName}</>}
                    </span>}
                </span>
              </Link>
              <PinButton conversation={conversation} onPin={togglePinned} disabled={pin.isPending} />
            </div>)}
          </section>)}
        </div>
      </aside>
      {openingAgent ? <section className="chat-thread">
        {list.isError ? <p role="alert">Could not load conversations. <Button onClick={() => void list.refetch()}>Try again</Button></p>
          : <p role="status">Opening chat…</p>}
      </section> : <ConversationThread
        key={draftKey}
        id={conversationId}
        summary={openConversation}
        onSnapshot={setSnapshot}
        onPin={togglePinned}
        pinPending={pin.isPending}
        draft={drafts[draftKey] ?? ''}
        onDraft={(draft) => setDrafts((current) => ({ ...current, [draftKey]: draft }))}
        agentId={agentId}
        onAgent={setAgentId}
        onCreated={(conversation, submitted) => {
          setDrafts((current) => ({ ...current,
            [conversation.id]: current[draftKey] === submitted ? '' : current[draftKey] ?? '',
            [draftKey]: '',
          }))
          navigate(`/chat/${conversation.id}`)
        }}
      />}
    </Page>
  )
}

function ChannelIcon({ source, size }: { source: ChannelSource; size: number }) {
  const Icon = CHANNELS[source].icon
  return <Icon size={size} aria-hidden="true" />
}

function PinButton({ conversation, onPin, disabled }: {
  conversation: ConversationSummary
  onPin: (conversation: ConversationSummary) => void
  disabled: boolean
}) {
  const label = `Pin ${conversationTitle(conversation)}`
  return <Button variant="quiet-icon-toggle" size="compact" iconOnly aria-label={label} title={label} aria-pressed={conversation.isPinned} disabled={disabled} onClick={() => onPin(conversation)}>
    <Pin size={16} fill={conversation.isPinned ? 'currentColor' : 'none'} aria-hidden="true" />
  </Button>
}

/** The step of Set up Druks that its person is on. */
function OnboardingProgress({ steps, stepsDone }: { steps: string[]; stepsDone: number }) {
  return <div className="chat-onboarding-progress">
    <ol className="chat-onboarding-steps" aria-hidden="true">
      {steps.map((step, index) => <li key={step} data-state={index < stepsDone ? 'done' : index === stepsDone ? 'current' : undefined} />)}
    </ol>
    <p role="status">{stepsDone < steps.length
      ? <>Step {stepsDone + 1} of {steps.length} · <strong>{steps[stepsDone]}</strong></>
      : `All ${steps.length} steps done`}</p>
  </div>
}

export function ConversationThread({ id, summary, onSnapshot, onPin, pinPending = false, draft, onDraft, agentId = '', onAgent, onCreated, preview }: {
  id?: string
  summary?: ConversationSummary
  onSnapshot?: (conversation: Conversation) => void
  onPin?: (conversation: ConversationSummary) => void
  pinPending?: boolean
  draft: string
  onDraft: (draft: string) => void
  agentId?: string
  onAgent?: (agentId: string) => void
  onCreated?: (conversation: Conversation, submitted: string) => void
  preview?: {
    name: string
    disabledReason: string
    send: (body: string) => Promise<Conversation>
    onCost: (cost: number) => void
    onDeleted: () => void
  }
}) {
  const queryClient = useQueryClient()
  const [state, dispatch] = useReducer(conversationReducer, initialConversation)
  const [connection, setConnection] = useState<'opening' | 'connected' | 'reconnecting' | 'denied'>('opening')
  const [error, setError] = useState('')
  const [sending, setSending] = useState(false)
  const [stopping, setStopping] = useState(false)
  const mounted = useRef(true)
  const draftRef = useRef(draft)
  const composer = useRef<HTMLTextAreaElement>(null)
  const format = useFormatters()
  const apps = useQuery({ queryKey: ['apps'], queryFn: api.listApps, enabled: !id && !preview, staleTime: 60_000 })
  // Only Set up Druks shows the steps, so no other thread reads the identity.
  const identity = useQuery({ queryKey: ['identity'], queryFn: identityApi.me, enabled: state.conversation?.kind === 'onboarding' })
  const agents = useQuery({ queryKey: ['agents'], queryFn: api.agents, enabled: !id && !preview })
  const talkableAgents = agents.data ?? []
  const chosenAgent = talkableAgents.find((agent) => agent.id === agentId)
  const isWithoutAgents = !preview && !id && !agents.data
  // A link that names an agent waits for the list. Any other new chat can go to Druks.
  const waitingForAgent = isWithoutAgents && Boolean(agentId)
  // A run's state sends no events. The page reads its active runs again.
  const activeRuns = useQuery({ queryKey: ['chat', 'active-runs', id], queryFn: () => chatApi.listActiveRuns(id!), enabled: Boolean(id) && !state.conversation?.deletedAt, refetchInterval: 2_000 })
  // A report sends no events either. The page reads the run statuses again.
  const statuses = useQuery({ queryKey: ['chat', 'statuses', id], queryFn: () => chatApi.listStatuses(id!), enabled: Boolean(id) && !state.conversation?.deletedAt, refetchInterval: 2_000 })
  // A chat opens at the start of its newest turn when the turn does not fit the page. It
  // follows its end from the next message on, and while a reply arrives.
  const newestMessage = state.conversation?.messages.at(-1)?.id
  const isReplying = Object.keys(state.turns).length > 0
  const openedOn = useRef<string | undefined>(undefined)
  const followsEnd = useRef(false)
  useLayoutEffect(() => {
    openedOn.current ??= newestMessage
    followsEnd.current = newestMessage !== openedOn.current || isReplying
  }, [newestMessage, isReplying])
  const { scrollRef, contentRef, isAtBottom, scrollToBottom } = useStickToBottom({
    initial: 'instant',
    resize: 'instant',
    targetScrollTop: (end, { scrollElement, contentElement }) =>
      followsEnd.current ? end : turnStart(end, scrollElement, contentElement),
  })

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  useEffect(() => {
    draftRef.current = draft
  }, [draft])

  useEffect(() => {
    if (!id) return
    let active = true
    let socket: WebSocket | undefined
    let timer: ReturnType<typeof setTimeout> | undefined
    let attempts = 0

    function receive(action: ConversationAction) {
      if (!active) return
      dispatch(action)
      if (action.type === 'snapshot' && action.kind !== 'preview') {
        onSnapshot?.(action)
        const summary: ConversationSummary = {
          id: action.id, title: action.title, source: action.source, userId: action.userId,
          userName: action.userName, createdAt: action.createdAt,
          isPinned: action.isPinned, kind: action.kind, lastMessageAt: action.lastMessageAt,
          messageCount: action.messageCount, activeMessageId: action.activeMessageId,
          agentId: action.agentId, agentName: action.agentName,
        }
        const isListed = !action.deletedAt && (action.kind !== 'workflow'
          || action.messages.some((message) => message.role === 'user' && !message.isInternal))
        queryClient.setQueryData<ConversationSummary[]>(conversationListKey, (current = []) =>
          [...current.filter((item) => item.id !== summary.id), ...(isListed ? [summary] : [])].sort(compareConversations),
        )
        if (summary.kind === 'onboarding') {
          // The identity counts the steps of Set up Druks, and a new message can follow a run that it started.
          void queryClient.invalidateQueries({ queryKey: ['identity'] })
          // A sign-in of its model card ends in another window or in a workflow, which sends only this snapshot.
          for (const message of action.messages) {
            if (message.shownPage) void queryClient.invalidateQueries({ queryKey: shownPageQueryKey(message.shownPage) })
          }
        }
      }
    }

    function retry() {
      if (active) {
        setConnection('reconnecting')
        timer = setTimeout(() => void connect(), Math.min(1000 * 2 ** attempts++, 10_000))
      }
    }

    async function connect() {
      try {
        const conversation = await chatApi.get(id!)
        if (!active) return
        receive({ type: 'snapshot', ...conversation })
        const scheme = window.location.protocol === 'https:' ? 'wss' : 'ws'
        socket = new WebSocket(`${scheme}://${window.location.host}/api/chat/conversations/${id}/ws`)
        socket.onopen = () => {
          if (active) {
            attempts = 0
            setConnection('connected')
            setError('')
          }
        }
        socket.onmessage = (event) => receive(JSON.parse(event.data) as ConversationAction)
        socket.onclose = (event) => {
          if (!active) return
          if (event.code === 1008) {
            setConnection('denied')
            setError('Chat access was denied. Reload the page to check your account.')
          } else retry()
        }
      } catch (caught) {
        if (!active) return
        if (caught instanceof UnauthorizedError || (caught instanceof ApiError && (caught.status === 404 || caught.status === 403))) {
          setConnection('denied')
          setError(caught.message)
        } else retry()
      }
    }

    void connect()
    return () => {
      active = false
      clearTimeout(timer)
      socket?.close()
    }
  }, [id, onSnapshot, queryClient])

  const isPreview = Boolean(preview)
  useEffect(() => {
    if (!id || isPreview || !newestMessage) return
    // A workflow that finished for this chat leaves Updates in the Inbox when the person sees the chat.
    function markRead() {
      if (document.visibilityState !== 'visible') return
      chatApi.markRead(id!).then(() => queryClient.invalidateQueries({ queryKey: updatesQuery.queryKey }), () => {})
    }
    markRead()
    document.addEventListener('visibilitychange', markRead)
    return () => document.removeEventListener('visibilitychange', markRead)
  }, [id, isPreview, newestMessage, queryClient])

  async function send(body = draft, originalMessage?: Message) {
    if ((!body.trim() && !originalMessage) || sending || waitingForAgent || preview?.disabledReason || (preview && state.conversation?.messages.some((message) => message.state === 'pending' || message.state === 'delivered'))) return
    setSending(true)
    setError('')
    try {
      if (preview) {
        const conversation = await preview.send(body)
        if (mounted.current) {
          dispatch({ type: 'snapshot', ...conversation })
          if (!originalMessage && draftRef.current === body) onDraft('')
          onCreated?.(conversation, body)
          composer.current?.focus()
          void scrollToBottom()
        }
      } else if (id) {
        const message = originalMessage ? await chatApi.retry(id, originalMessage.id) : await chatApi.send(id, body)
        if (lastQuestion && !message.isInternal) refreshInbox(queryClient)
        if (mounted.current) {
          dispatch({ type: 'saved', message })
          if (!originalMessage && draftRef.current === body) onDraft('')
          composer.current?.focus()
          void scrollToBottom()
        }
      } else {
        const conversation = await chatApi.create(body, chosenAgent?.id)
        void queryClient.invalidateQueries({ queryKey: conversationListKey })
        if (mounted.current) onCreated?.(conversation, body)
      }
    } catch (caught) {
      if (mounted.current) setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      if (mounted.current) setSending(false)
    }
  }

  async function stop(messageId: string) {
    setStopping(true)
    setError('')
    try {
      await chatApi.stop(id!, messageId)
    } catch (caught) {
      if (mounted.current) setError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      if (mounted.current) setStopping(false)
    }
  }

  const conversation = state.conversation
  const messages = conversation?.messages ?? []
  const cost = (conversation?.costUsd ?? 0) + Object.values(state.turnCosts).reduce((sum, value) => sum + value, 0)
  const onCost = preview?.onCost
  useEffect(() => { onCost?.(cost) }, [cost, onCost])
  const onDeleted = preview?.onDeleted
  useEffect(() => {
    if (conversation?.deletedAt) onDeleted?.()
  }, [conversation?.deletedAt, onDeleted])
  // A run whose status shows needs no line of its own.
  const reportedRuns = new Set(statuses.data?.map((status) => status.run))
  const assistantMessages = messages.filter((message) => message.role === 'assistant')
  const replies = new Map(assistantMessages.map((message) => [message.replyTo, message]))
  // On a stopped turn, the agent's text has a harness, and the notice of Druks has none.
  const agentReplies = new Map(assistantMessages.filter((message) => message.harness).map((message) => [message.replyTo, message]))
  const notices = new Map(assistantMessages.filter((message) => !message.harness).map((message) => [message.replyTo, message]))
  const userMessages = messages.filter((message) => message.role === 'user')
  const lastReply = messages.findLast((message) => message.role === 'assistant')
  // A channel draws the questions of its chat itself.
  const isChannel = Boolean(conversation && conversation.source !== 'web')
  // A yes confirms the newest question, so an older one takes no answer.
  const lastQuestion = isChannel ? undefined : messages.findLast((message) => message.question)
  const unansweredMessage = getUnansweredMessage(messages)
  const watchTurn = unansweredMessage?.id ?? lastReply?.replyTo ?? lastReply?.id ?? userMessages.at(-1)?.id
  const browser = id && !preview && <WatchBrowser conversationId={id} />
  const steps = identity.data ? onboardingSteps(identity.data.account) : []
  // Set up Druks has no agent to answer until a model connects.
  const isWaitingForModel = conversation?.kind === 'onboarding' && identity.data?.onboardingStepsDone === 0
  let placeholder = `Message ${chosenAgent?.name ?? 'Druks'}…`
  if (isWaitingForModel) placeholder = `${steps[0]} to start chatting`
  else if (id) placeholder = `Reply, or ask ${conversation?.agentName ?? 'Druks'} to do something…`

  if (conversation?.deletedAt && !preview) return <section className="chat-thread" aria-label="Conversation">
    <p className="chat-notice" role="status">This agent was deleted. Start a new chat with another agent.</p>
    <Link href="/chat" className="druks-button">Back to conversations</Link>
  </section>

  return <section className={`chat-thread${id ? ' is-conversation' : ' is-new'}`} aria-label="Conversation">
    {id && !preview && <header className="chat-thread-head">
      <Link href="/chat" className="chat-back druks-button druks-button--compact druks-button--icon-only" aria-label="Back to conversations"><ArrowLeft size={16} /></Link>
      <div className="chat-thread-title">
        {id && <h3>{conversation ? conversationTitle(conversation) : 'Conversation'}</h3>}
        {conversation && <p>
          <ChannelIcon source={conversation.source} size={12} />
          {CHANNELS[conversation.source].name} <span aria-hidden="true">/</span> {conversation.messageCount} {conversation.messageCount === 1 ? 'message' : 'messages'}
          {conversation.agentName && <> <span aria-hidden="true">/</span> {conversation.agentName}</>}
          {lastReply && <> <span aria-hidden="true">/</span> last reply <time dateTime={lastReply.createdAt} title={format.absTime(lastReply.createdAt)}>{format.absTimeCompact(lastReply.createdAt)}</time></>}
        </p>}
      </div>
      {conversation?.kind === 'onboarding' && identity.data && <OnboardingProgress steps={steps} stepsDone={identity.data.onboardingStepsDone!} />}
      {id && connection === 'reconnecting' && <span className="chat-connection" role="status">Reconnecting…</span>}
      {conversation && summary && onPin && <PinButton conversation={summary} onPin={onPin} disabled={pinPending} />}
    </header>}
    {preview && id && connection === 'reconnecting' && <p className="chat-notice" role="status">Reconnecting…</p>}
    {!id && !preview && <div className="chat-intro">
      <Link href="/chat" className="chat-back druks-button druks-button--compact druks-button--icon-only" aria-label="Back to conversations"><ArrowLeft size={16} /></Link>
      <header className="chat-intro-heading">
        <h2>What should Druks do?</h2>
        <p>Ask about activity, usage, or schedules. Tell Druks what to do next.</p>
      </header>
      {talkableAgents.length > 0 && <label className="chat-agent-picker">Talk to
        <Select value={chosenAgent?.id ?? ''} onChange={(event) => onAgent?.(event.target.value)}>
          <option value="">Druks</option>
          {talkableAgents.map((agent) => <option key={agent.id} value={agent.id}>{agent.name}</option>)}
        </Select>
      </label>}
      {chosenAgent && <p>{chosenAgent.description}</p>}
    </div>}
    {!id && !preview && <div className="chat-starters" role="group" aria-label="Suggested messages">
      {['What needs my attention?', 'What failed in the last 24 hours?', 'Compare usage this week with last week.'].map((prompt) => <Button key={prompt} variant="quiet" onClick={() => { onDraft(prompt); composer.current?.focus() }}>
        {prompt}
      </Button>)}
    </div>}
    <div className="chat-messages" ref={scrollRef} role="log" aria-label="Messages" aria-live="polite" hidden={!id && !preview}>
      <div className="chat-messages-content" ref={contentRef}>
        {preview && !id && <p className="chat-notice">Message the draft to try it before you save.</p>}
        {id && !conversation && connection === 'opening' && <p className="chat-notice" role="status">Loading conversation…</p>}
        {threadRows(messages, statuses.data ?? []).map((row) => {
          if (row.type === 'status') return <article className="chat-turn" key={row.status.id} aria-label="Run status">
            <div className="chat-run-status">
              <AppPagesProvider app={row.status.app}><Blocks blocks={row.status.blocks} /></AppPagesProvider>
            </div>
          </article>
          const message = row.message
          if (message.role === 'assistant') {
            // A reply shows in the turn of the message it answers. A reminder answers none.
            return <article className="chat-turn" key={message.id} aria-label="Agent message">
              <div className="chat-reply">
                <div className="druks-chat-message">
                  <div className="druks-chat-message__meta">{conversation?.agentName ?? 'Agent'}
                    <time dateTime={message.createdAt} title={format.absTime(message.createdAt)}>{format.absTimeCompact(message.createdAt)}</time>
                  </div>
                  <div className="druks-chat-message__content">
                    <Reply rows={savedReplyRows(message)} />
                    {message.shownPage && <ShownPage address={message.shownPage} />}
                    {message.question && !isChannel && <ReplyQuestion key={message.id} question={message.question} canTakeKeys={!message.lessonId} answer={questionAnswer(messages, message)} sending={sending || message !== lastQuestion || Boolean(preview?.disabledReason) || Boolean(preview && unansweredMessage)} onAnswer={(body) => void send(body)} />}
                    {message.id === watchTurn && browser}
                  </div>
                </div>
              </div>
            </article>
          }
          const reply = message.state === 'replied' || (message.state === 'cancelled' && message.deliveredAt)
            ? replies.get(message.id)
            : message.state === 'interrupted' ? agentReplies.get(message.id) : undefined
          const rows = reply ? savedReplyRows(reply) : state.turns[message.id]?.rows ?? []
          const isQueued = message.state === 'pending' && unansweredMessage?.id !== message.id
          const isWaiting = unansweredMessage?.id === message.id && rows.length === 0
          const stoppedTurn = message.state && stoppedTurns[message.state]
          // Druks replies to a failed turn with its reason. In a web chat, Druks replies to an
          // interrupted turn only to name its cause, such as a refused key. A chat on a channel
          // always gets that notice, which the channel shows.
          const stopReason = message.state === 'failed' || (message.state === 'interrupted' && conversation?.source === 'web')
            ? notices.get(message.id)?.body : undefined
          const hasReplyBlock = rows.length > 0 || reply?.blocks.length || reply?.shownPage || isWaiting || stoppedTurn || reply?.question
          // An internal message is for the agent. The page draws only the agent's side of its turn.
          if (message.isInternal && !hasReplyBlock) return null
          return <article className="chat-turn" key={message.id} aria-label={message.isInternal ? 'Agent message' : 'Message and reply'}>
            {!message.isInternal && <div className="druks-chat-message chat-user-message druks-chat-message--user">
              <div className="druks-chat-message__meta">
                <span>You</span>
                {isQueued && <span className="druks-badge druks-badge--tinted druks-badge--info">Queued</span>}
                <time dateTime={message.createdAt} title={format.absTime(message.createdAt)}>{format.absTimeCompact(message.createdAt)}</time>
              </div>
              <div className="druks-chat-message__content">
                {message.body && <div className="chat-user-body">{message.body}</div>}
                {message.transcript && <div className="chat-user-body chat-user-transcript">{message.transcript}</div>}
                {message.file && <a href={message.file.url} target="_blank" rel="noreferrer">{message.file.name}</a>}
              </div>
            </div>}
            {hasReplyBlock && <div className="chat-reply">
              <div className="druks-chat-message">
                <div className="druks-chat-message__meta">
                  <span className="chat-agent-status">{conversation?.agentName ?? 'Agent'}
                    {stoppedTurn && <span className={`druks-badge druks-badge--tinted${message.state === 'failed' ? ' druks-badge--danger' : message.state === 'interrupted' ? ' druks-badge--warning' : ''}`}>{stoppedTurn.title}</span>}
                  </span>
                  {reply && <time dateTime={reply.createdAt} title={format.absTime(reply.createdAt)}>{format.absTimeCompact(reply.createdAt)}</time>}
                </div>
                <div className="druks-chat-message__content">
                  <Reply rows={rows} />
                  {reply && <ReplyBlocks blocks={reply.blocks} />}
                  {reply?.shownPage && <ShownPage address={reply.shownPage} />}
                  {reply?.question && !isChannel && <ReplyQuestion key={reply.id} question={reply.question} canTakeKeys={!reply.lessonId} answer={questionAnswer(messages, reply)} sending={sending || reply !== lastQuestion || Boolean(preview?.disabledReason) || Boolean(preview && unansweredMessage)} onAnswer={(body) => void send(body)} />}
                  {isWaiting && <p className="chat-waiting" role="status"><span className="chat-activity-dot" />{message.state === 'delivered' ? `${conversation?.agentName ?? 'Agent'} is replying…` : 'Connecting…'}</p>}
                  {stoppedTurn && <div className="chat-interrupted" role="status">
                    {stopReason ? <Markdown source={stopReason} /> : <p>{stoppedTurn.detail}</p>}
                    <div className="chat-interrupted-actions">
                      <span>Druks never resends by itself.</span>
                      <button className="druks-button druks-button--compact" onClick={() => void send(message.body, message)} disabled={sending || Boolean(preview?.disabledReason) || Boolean(preview && unansweredMessage)}>Send again</button>
                    </div>
                  </div>}
                  {message.id === watchTurn && browser}
                </div>
              </div>
            </div>}
          </article>
        })}
        <div className="chat-runs" role="status">
          {activeRuns.data?.filter((run) => !reportedRuns.has(run.id)).map((run) => <p className="chat-waiting" key={run.id}>
            <span className="chat-activity-dot" />{runLine(run, format.timezone)}
          </p>)}
        </div>
      </div>
    </div>
    {!isAtBottom && messages.length > 0 && <div className="chat-jump">
      <button className="druks-button druks-button--compact" onClick={() => void scrollToBottom()}><ArrowDown size={16} aria-hidden="true" /> Latest message</button>
    </div>}
    {isWithoutAgents && agents.isError
      ? <p role="alert">Could not load agents. <Button onClick={() => void agents.refetch()}>Try again</Button></p>
      : waitingForAgent && <p role="status">Loading agent…</p>}
    {preview?.disabledReason && <p className="chat-notice" role="status">{preview.disabledReason}</p>}
    {error && <div className="chat-error" role="alert">
      <p>{error}</p>
    </div>}
    {conversation?.kind === 'schedule'
      ? <p className="chat-notice">A schedule reports here. You cannot write in this chat.</p>
      : <form className="chat-composer" onSubmit={(event) => { event.preventDefault(); void send() }}>
      <div className="chat-composer-controls">
        <textarea
          ref={composer}
          aria-label="Message"
          aria-describedby="chat-send-help"
          disabled={Boolean(preview?.disabledReason) || isWaitingForModel}
          placeholder={preview ? `Message ${preview.name || 'the draft'}…` : placeholder}
          rows={1}
          value={draft}
          onChange={(event) => { draftRef.current = event.target.value; onDraft(event.target.value) }}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault()
              void send()
            }
          }}
        />
        <div className="chat-composer-actions">
          {unansweredMessage && <button type="button" className="druks-button druks-button--compact" onClick={() => void stop(unansweredMessage.id)} disabled={stopping}>{stopping ? 'Stopping…' : 'Stop'}</button>}
          <button type="submit" className="druks-button druks-button--primary druks-button--compact druks-button--icon-only" aria-label={sending ? 'Sending…' : 'Send'} title="Send" disabled={!draft.trim() || sending || waitingForAgent || Boolean(preview?.disabledReason) || Boolean(preview && unansweredMessage) || (Boolean(id) && !conversation) || isWaitingForModel}><ArrowUp size={18} aria-hidden="true" /></button>
        </div>
      </div>
      <div className="chat-composer-meta">
        {!id && !preview && apps.isSuccess && <p className="chat-apps">{apps.data.length} installed {apps.data.length === 1 ? 'app' : 'apps'}{apps.data.length > 0 && <> · {apps.data.map((app) => appLabel(app.name)).join(', ')}</>}</p>}
        <p id="chat-send-help">Enter to send · Shift + Enter for a new line</p>
      </div>
    </form>}
  </section>
}

// A running run names its step: the phase it pushed, else the agent call that runs.
// Where the newest turn starts when it does not fit the page, and the end when it fits.
function turnStart(end: number, scroll: HTMLElement, content: HTMLElement): number {
  const turn = Array.from(content.children).findLast((row) => row.classList.contains('chat-turn'))
  if (!turn) return end
  // The scroll library waits for a whole number.
  return Math.min(end, Math.floor(turn.getBoundingClientRect().top - scroll.getBoundingClientRect().top + scroll.scrollTop))
}

function runLine(run: ActiveRun, timezone: string): string {
  const name = run.subjectKey ? `${run.label} ${run.subjectKey}` : run.label
  if (run.state === 'scheduled') return `${name} is queued`
  if (run.state === 'parked') return `${name} waits for an answer`
  const step = phaseLine(run.phase, run.phaseEndsAt, timezone) ?? run.agentLabel
  return step ? `${name}: ${step}` : `${name} is running`
}

function Reply({ rows }: { rows: ReplyRow[] }) {
  return rows.map((row, index) => {
    if (row.type === 'text') return <Markdown key={index} source={row.text} />
    if (row.type === 'tool') return <ToolRow key={row.call.toolCallId} call={row.call} />
    return row.entries.length > 0 && <ol className="chat-plan" key="plan" aria-label="Agent plan">
      {row.entries.map((entry, entryIndex) => <li key={entryIndex} data-state={entry.status}>
        <span>{entry.content}</span><span className="chat-plan-status">{entry.status.replaceAll('_', ' ')}</span>
      </li>)}
    </ol>
  })
}

function ReplyBlocks({ blocks }: { blocks: ReplyBlock[] }) {
  return blocks.length > 0 && <div className="chat-blocks">
    <HasTextFormContext.Provider value={true}>
      {blocks.map(({ block, textForm }, index) => <AppSurface key={index} fallback={() => <Markdown source={textForm} />}>
        <Blocks blocks={[block]} />
      </AppSurface>)}
    </HasTextFormContext.Provider>
  </div>
}

// "/field_notes/notes/7" is the page "/notes/7" of the app "field_notes".
function parseShownPage(address: string): { app: string, path: string } {
  const app = address.split('/')[1] ?? ''
  return { app, path: address.slice(app.length + 1) }
}

function shownPageQueryKey(address: string) {
  const { app, path } = parseShownPage(address)
  return pageQueryKey(app, path, '')
}

/** The app page that a message shows. The chat reads the page when it draws the message, and again after each action of the page. */
function ShownPage({ address }: { address: string }) {
  const { app, path } = parseShownPage(address)
  const snapshot = useQuery({
    queryKey: shownPageQueryKey(address),
    queryFn: () => api.readPage(app, path),
    // A sign-in or an approval ends in another window. The page is read again when the person comes back.
    refetchOnWindowFocus: true,
    staleTime: 0,
  })
  const problem = (detail: string) => <p className="chat-notice" role="alert">The page {address} did not show{detail && `: ${detail}`}.</p>
  if (snapshot.isError) return problem(snapshot.error instanceof Error ? snapshot.error.message : '')
  if (!snapshot.data) return null
  return <div className="chat-blocks">
    <AppSurface fallback={() => problem('')}>
      <AppPagesProvider app={app} path={path}><Blocks blocks={snapshot.data.blocks} /></AppPagesProvider>
    </AppSurface>
  </div>
}

function ReplyQuestion({ question, canTakeKeys, answer, sending, onAnswer }: {
  question: Question
  /** The question follows the person's own message, so it takes the keys when it shows. */
  canTakeKeys: boolean
  answer?: Message
  sending: boolean
  onAnswer: (body: string) => void
}) {
  return <div className="chat-question">
    <Markdown source={question.question} />
    {answer
      ? <div className="chat-question-answer">
        <div className="druks-chat-message__meta">Your answer</div>
        <div className="chat-user-body">{answer.body}</div>
      </div>
      : question.fields.length > 0
        ? <QuestionForm fields={question.fields} sending={sending} onAnswer={onAnswer} />
        : <QuestionChoices choices={question.choices} canTakeKeys={canTakeKeys} sending={sending} onAnswer={onAnswer} />}
  </div>
}

function QuestionChoices({ choices, canTakeKeys, sending, onAnswer }: {
  choices: Choice[]
  canTakeKeys: boolean
  sending: boolean
  onAnswer: (body: string) => void
}) {
  const id = useId()
  // A button for each choice, then the input of Other.
  const rows = useRef<Array<HTMLButtonElement | HTMLInputElement | null>>([])
  const [other, setOther] = useState('')
  const otherRow = choices.length

  useEffect(() => {
    // The question takes the keys when it shows. A field that holds text keeps them.
    const active = document.activeElement
    if (canTakeKeys && (!(active instanceof HTMLInputElement || active instanceof HTMLTextAreaElement) || !active.value)) {
      rows.current[0]?.focus({ preventScroll: true })
    }
  }, [canTakeKeys])

  return <>
    <ol className="chat-question-choices" onKeyDown={(event) => {
      // Text in Other and a browser shortcut such as Ctrl+1 are not choices. Enter clicks the focused row, as on any button.
      if (event.altKey || event.ctrlKey || event.metaKey || event.target instanceof HTMLInputElement) return
      const focusedRow = rows.current.findIndex((row) => row === event.target)
      const number = Number(event.key)
      if (number >= 1 && number <= otherRow) onAnswer(choices[number - 1]!.label)
      else if (number === otherRow + 1) rows.current[otherRow]?.focus()
      else if (event.key === 'ArrowDown') rows.current[Math.min(focusedRow + 1, otherRow)]?.focus()
      else if (event.key === 'ArrowUp') rows.current[Math.max(focusedRow - 1, 0)]?.focus()
      else return
      event.preventDefault()
    }}>
      {choices.map((choice, index) => <li key={index}>
        <button
          type="button"
          ref={(row) => { rows.current[index] = row }}
          className="druks-button chat-question-choice"
          aria-labelledby={`${id}${index}`}
          aria-describedby={choice.description ? `${id}${index}-description` : undefined}
          disabled={sending}
          onClick={() => onAnswer(choice.label)}
        >
          <span className="chat-question-number">{index + 1}</span>
          <span id={`${id}${index}`}>{choice.label}</span>
          {choice.description && <span id={`${id}${index}-description`} className="chat-question-description">{choice.description}</span>}
        </button>
      </li>)}
      <li>
        <label className="druks-field chat-question-other">
          <span className="chat-question-number">{otherRow + 1}</span>
          <input
            ref={(input) => { rows.current[otherRow] = input }}
            aria-label="Other"
            placeholder="Other…"
            enterKeyHint="send"
            value={other}
            readOnly={sending}
            onChange={(event) => setOther(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
                event.preventDefault()
                onAnswer(other)
              }
            }}
          />
        </label>
      </li>
    </ol>
    <p className="chat-question-keys">1–{otherRow + 1} or Enter to select · ↑ ↓ to navigate</p>
  </>
}

function QuestionForm({ fields, sending, onAnswer }: {
  fields: Field[]
  sending: boolean
  onAnswer: (body: string) => void
}) {
  const fieldState = useFieldState(fields)
  const [errors, setErrors] = useState<Record<string, string>>({})
  return <form className="chat-question-form" onSubmit={(event) => {
    event.preventDefault()
    const fieldErrors = formErrors(fields, fieldState.values)
    setErrors(fieldErrors)
    if (Object.keys(fieldErrors).length === 0) onAnswer(formAnswer(fields, fieldState.values))
  }}>
    <Fields fields={fields} values={fieldState.values} errors={errors} resets={fieldState.resets} onChange={fieldState.change} />
    <Button type="submit" variant="primary" size="compact" disabled={sending}>Submit</Button>
  </form>
}

/** ``isInputOnly`` draws a call whose status and output were not kept. */
export function ToolRow({ call, isInputOnly = false }: { call: ToolCall, isInputOnly?: boolean }) {
  const status = call.status ?? 'pending'
  const labels = { pending: 'Pending', in_progress: 'Running', completed: 'Complete', failed: 'Failed' }
  const output = 'rawOutput' in call ? call.rawOutput : call.content
  const screenshot = status === 'completed' && browserScreenshot(browserTool(call), output ?? call.content)
  return <>
    <details className="druks-disclosure druks-panel chat-tool">
      <summary>
        <ChevronRight size={16} className="druks-disclosure__indicator chat-tool-chevron" aria-hidden="true" />
        <span className="chat-tool-label">{call.title}</span>
        {!isInputOnly && <span className={`druks-badge druks-badge--tinted${status === 'completed' ? ' druks-badge--success' : status === 'failed' ? ' druks-badge--danger' : ''} chat-tool-status is-${status}`}>{status === 'completed' && <Check size={15} aria-hidden="true" />}{labels[status]}</span>}
      </summary>
      <div className="druks-disclosure__content chat-tool-details">
        <h3>Input</h3>
        {call.rawInput === undefined ? <p>No input.</p> : <pre>{JSON.stringify(call.rawInput, null, 2)}</pre>}
        {!isInputOnly && <h3>Output</h3>}
        {isInputOnly ? null : output === undefined ? <p>{status === 'completed' || status === 'failed' ? 'No output.' : 'Waiting for output.'}</p> : <pre>{JSON.stringify(output, null, 2)}</pre>}
      </div>
    </details>
    {screenshot && <BrowserScreenshot {...screenshot} linked />}
  </>
}
