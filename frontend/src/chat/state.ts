import type { PlanEntry, SessionNotification, SessionUpdate, ToolCall } from '@agentclientprotocol/sdk'

import type { Account, Block, Field, FileSummary, MessageState } from '../api/types'
import type { ChannelSource } from '../lib/channels'

export interface ConversationSummary {
  id: string
  title: string | null
  isPinned: boolean
  kind: 'default' | 'workflow' | 'schedule' | 'onboarding' | 'preview'
  source: ChannelSource
  userId: string | null
  userName: string
  createdAt: string
  lastMessageAt: string
  messageCount: number
  activeMessageId: string | null
  agentId: string | null
  agentName: string | null
}

export interface Message {
  id: string
  role: 'user' | 'assistant'
  body: string
  /** The blocks that the agent showed after the reply's text, in order. */
  blocks: ReplyBlock[]
  /** The address of the app page that the message shows after its text. */
  shownPage: string | null
  state: MessageState | null
  replyTo: string | null
  createdAt: string
  deliveredAt: string | null
  toolCalls: Array<ToolCall & { textOffset: number }>
  /** The harness that wrote the reply, or that ran the turn of the message. A reply that Druks wrote itself has none. */
  harness: string | null
  /** The question that the agent asked with its reply. The web chat draws it in a web conversation. */
  question: Question | null
  /** The lesson that the reply refers to. */
  lessonId: string | null
  /** The ids of the saved agent's lessons that the turn which answered the message read. */
  lessonsUsed: string[]
  /** Druks wrote this message for the agent. It never reaches the source. */
  isInternal: boolean
  file: FileSummary | null
  /** What the person said in the message's voice note. */
  transcript: string
}

/** A question with its choices, or with its fields. */
export interface Question {
  question: string
  choices: Choice[]
  fields: Field[]
}

/** A choice of a question. Its description is empty when the agent gave none. */
export interface Choice {
  label: string
  description: string
}

/** A block of a reply, and its text form, which the page shows when it cannot draw the block. */
export interface ReplyBlock {
  block: Block
  textForm: string
}

/** A run that the conversation started and that still works or waits. */
export interface ActiveRun {
  id: string
  label: string
  state: 'scheduled' | 'running' | 'parked'
  subjectKey: string | null
  agentLabel: string | null
  phase: string | null
  phaseEndsAt: string | null
}

/** The status that a run of the conversation reported, as its message shows it. */
export interface RunStatus {
  id: string
  run: string
  /** The app of the run's workflow. Null when no loaded app declares it. */
  app: string | null
  blocks: Block[]
  /** When the first run of the retry chain started. */
  startedAt: string
}

export interface Conversation extends ConversationSummary {
  deletedAt: string | null
  costUsd: number
  messages: Message[]
}

export type ReplyRow =
  | { type: 'text'; text: string }
  | { type: 'tool'; call: ToolCall }
  | { type: 'plan'; entries: PlanEntry[] }

export type ThreadRow =
  | { type: 'turn'; message: Message }
  | { type: 'status'; status: RunStatus }

interface LiveTurn {
  epoch: string
  sequence: number
  rows: ReplyRow[]
}

export interface ConversationState {
  conversation: Conversation | null
  turns: Record<string, LiveTurn>
  turnCosts: Record<string, number>
}

export type ConversationAction =
  | ({ type: 'snapshot' } & Conversation)
  | { type: 'event'; messageId: string; sequence: number; epoch: string; notification: SessionNotification }
  | { type: 'saved'; message: Message }
  | { type: 'cost'; messageId: string; costUsd: number }

export const initialConversation: ConversationState = { conversation: null, turns: {}, turnCosts: {} }

/** The steps of Set up Druks, in order. Druks counts the steps that are done. A teammate
 * comes after the team set up Druks. Their steps are fewer. */
export function onboardingSteps(account: Account): string[] {
  return account.isDefault
    ? ['Connect a model', 'Choose a first job', 'Connect your tools', 'Start a first run']
    : ['Choose a model', 'Choose a first job']
}

// A channel's conversation can have no title. Then the page shows the person's name. A
// schedule's conversation holds the reports of the schedules of its room.
export function conversationTitle(conversation: ConversationSummary): string {
  if (conversation.kind === 'schedule') return `Schedule reports in ${conversation.title}`
  return conversation.title ?? (conversation.userName || conversation.userId || 'New conversation')
}

export function compareConversations(left: ConversationSummary, right: ConversationSummary): number {
  return Date.parse(right.lastMessageAt) - Date.parse(left.lastMessageAt) || right.id.localeCompare(left.id)
}

// The message that the agent answers now. A channel's turn can answer several messages, and
// its newest delivered message names the turn.
export function getUnansweredMessage(messages: Message[]): Message | undefined {
  const userMessages = messages.filter((message) => message.role === 'user')
  return userMessages.findLast((message) => message.state === 'delivered')
    ?? userMessages.find((message) => message.state === 'pending')
}

export function replyRows(rows: ReplyRow[], update: SessionUpdate): ReplyRow[] {
  switch (update.sessionUpdate) {
    case 'agent_message_chunk': {
      if (update.content.type !== 'text') return rows
      const last = rows.at(-1)
      if (last?.type === 'text') {
        return [...rows.slice(0, -1), { type: 'text', text: last.text + update.content.text }]
      }
      return [...rows, { type: 'text', text: update.content.text }]
    }
    case 'tool_call':
      return [...rows, { type: 'tool', call: update }]
    case 'tool_call_update': {
      const changes = Object.fromEntries(Object.entries(update).filter(([key, value]) =>
        value != null || key === 'rawInput' || key === 'rawOutput',
      ))
      return rows.map((row) => row.type === 'tool' && row.call.toolCallId === update.toolCallId
        ? { ...row, call: { ...row.call, ...changes } }
        : row)
    }
    case 'plan': {
      const plan: ReplyRow = { type: 'plan', entries: update.entries }
      return rows.some((row) => row.type === 'plan')
        ? rows.map((row) => row.type === 'plan' ? plan : row)
        : [...rows, plan]
    }
    default:
      return rows
  }
}

export function savedReplyRows(message: Message): ReplyRow[] {
  const rows: ReplyRow[] = []
  const characters = Array.from(message.body)
  let position = 0
  for (const call of message.toolCalls) {
    if (call.textOffset > position) {
      rows.push({ type: 'text', text: characters.slice(position, call.textOffset).join('') })
    }
    rows.push({ type: 'tool', call })
    position = call.textOffset
  }
  if (position < characters.length) rows.push({ type: 'text', text: characters.slice(position).join('') })
  return rows
}

/** The turns and the run statuses in page order. A status follows each turn that started at or before its run. The chat that Druks makes for a workflow opens with a message of the agent, which Druks writes after the workflow started. No status comes before that message. */
export function threadRows(messages: Message[], statuses: RunStatus[]): ThreadRow[] {
  const waiting = statuses.toSorted((left, right) =>
    Date.parse(left.startedAt) - Date.parse(right.startedAt) || left.id.localeCompare(right.id))
  const rows: ThreadRow[] = []
  for (const message of messages) {
    if (message.role === 'assistant' && message.replyTo) continue
    const opensChat = rows.length === 0 && message.role === 'assistant'
    while (!opensChat && waiting.length > 0 && Date.parse(waiting[0]!.startedAt) < Date.parse(message.createdAt)) {
      rows.push({ type: 'status', status: waiting.shift()! })
    }
    rows.push({ type: 'turn', message })
  }
  for (const status of waiting) rows.push({ type: 'status', status })
  return rows
}

// A reply that answers no message, such as Druks' question about a lesson, is answered after itself.
export function questionAnswer(messages: Message[], reply: Message): Message | undefined {
  const index = messages.findIndex((message) => message.id === (reply.replyTo ?? reply.id))
  return messages.slice(index + 1).find((message) => message.role === 'user' && !message.isInternal)
}

// The lines of a Slack Submit, so that the agent reads the answers of a web form the same way.
export function formAnswer(fields: Field[], values: Record<string, unknown>): string {
  return fields.map((field) => `${field.label}: ${fieldAnswer(field, values[field.name]) || '(no answer)'}`).join('\n')
}

// A radio group and a multi-select have no native required check. Blank text passes one.
export function formErrors(fields: Field[], values: Record<string, unknown>): Record<string, string> {
  const errors: Record<string, string> = {}
  for (const field of fields) {
    if (field.isRequired && field.field === 'checkbox' && !values[field.name]) errors[field.name] = `Check "${field.label}".`
    else if (field.isRequired && !fieldAnswer(field, values[field.name])) errors[field.name] = `Answer "${field.label}".`
  }
  return errors
}

function fieldAnswer(field: Field, value: unknown): string {
  switch (field.field) {
    case 'checkbox':
      if (value) return 'Yes'
      return 'No'
    case 'select':
    case 'radio':
    case 'multi_select': {
      let chosen = [value]
      if (field.field === 'multi_select') chosen = value as string[]
      return field.options.filter((option) => chosen.includes(option.value)).map((option) => option.label).join(', ')
    }
    default:
      // A number field gives a number, or null when it is empty.
      return String(value ?? '').trim()
  }
}

export function conversationReducer(state: ConversationState, action: ConversationAction): ConversationState {
  switch (action.type) {
    case 'snapshot': {
      const turns = Object.fromEntries(Object.entries(state.turns).filter(([id]) =>
        action.messages.some((message) => message.id === id && message.state !== 'replied' && message.state !== 'cancelled' && message.state !== 'failed'),
      ))
      const turnCosts = Object.fromEntries(Object.entries(state.turnCosts).filter(([id]) =>
        action.messages.some((message) => message.id === id && (message.state === 'pending' || message.state === 'delivered')),
      ))
      return { conversation: action, turns, turnCosts }
    }
    case 'saved': {
      const conversation = state.conversation
      if (!conversation || conversation.messages.some((message) => message.id === action.message.id)) return state
      return { ...state, conversation: {
        ...conversation,
        messages: [...conversation.messages, action.message].sort((left, right) =>
          Date.parse(left.createdAt) - Date.parse(right.createdAt) || left.id.localeCompare(right.id),
        ),
        messageCount: conversation.messageCount + 1,
      } }
    }
    case 'cost':
      if (state.conversation?.messages.some((message) => message.id === action.messageId && message.state !== 'pending' && message.state !== 'delivered')) return state
      return { ...state, turnCosts: { ...state.turnCosts, [action.messageId]: action.costUsd } }
    case 'event': {
      if (state.conversation?.messages.some((message) => message.id === action.messageId && (message.state === 'replied' || message.state === 'cancelled' || message.state === 'failed'))) return state
      const previous = state.turns[action.messageId]
      const isSameEpoch = previous?.epoch === action.epoch
      if (isSameEpoch && previous.sequence >= action.sequence) return state
      const rows = replyRows(isSameEpoch ? previous.rows : [], action.notification.update)
      return { ...state, turns: { ...state.turns, [action.messageId]: {
        epoch: action.epoch, sequence: action.sequence, rows,
      } } }
    }
    default:
      // The live events that an older Druks published can hold a type that this page does not know.
      return state
  }
}
