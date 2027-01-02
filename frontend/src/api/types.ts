/** Shared API response shapes. App-specific types stay with their app. */


// durable/schemas.py serves these shapes for every app. An app keys its board and
// its detail page on its own subject summary. SubjectRow and SubjectResponse take
// that summary as a type parameter.

// The lifecycle states of a run.
export type RunState =
  | 'scheduled'
  | 'running'
  | 'parked'
  | 'finished'
  | 'failed'
  | 'cancelled'
  // The DBOS workflow row of the run is deleted. The run never starts.
  | 'orphaned'

export type InboxNotice = {
  id: string
  askedAt: string
  unreadNotification: string | null
  body: string
  loginLabel: string
  /** Null in Done, because the login has a new end. */
  loginExpiresAt: string | null
} & (
  | { reason: 'subscription.login_expiring' | 'subscription.disconnected' | 'service.signed_out'; profileId: null }
  | { reason: 'browser.shared_profile_signed_out'; profileId: string }
)

interface WorkflowQuestion {
  run: string
  app: string | null
  askedAt: string
  unreadNotification: string | null
  title: string
  subjectApp: string | null
  subjectType: string | null
  subjectId: string | null
  subjectLabel: string | null
  parents: Link[]
}

interface InboxLesson {
  id: string
  agentId: string
  agentName: string
  text: string
  correctedBy: string
  askedAt: string
  isFlagged: boolean
  replaces: string[]
}

export type NeedsYouItem = InboxNotice | InboxLesson | (WorkflowQuestion & { question: string; conversationId: string | null }) | {
  id: string
  conversation: string
  askedAt: string
  title: string
}

export interface InboxAnswer extends Omit<WorkflowQuestion, 'unreadNotification'> {
  id: string
  question: string | null
  context: string | null
  questions: AskQuestion[]
  editableTexts: NonNullable<InputRequest['editable_texts']>
  artifactId: string | null
  artifactTitle: string | null
  isApproval: boolean
  doneAt: string
  username: string | null
  action: string | null
  note: string | null
  answers: Record<string, string>
  changedFields: Record<string, string>
}

export type InboxDone = InboxAnswer | (InboxNotice & { doneAt: string; username: string })

export interface InboxDonePage {
  items: InboxDone[]
  hasMore: boolean
}

export interface WorkflowUpdate {
  run: string
  workflow: string | null
  startedAt: string
  startedBy: string | null
  app: string | null
  title: string
  subjectApp: string | null
  subjectType: string | null
  subjectId: string | null
  subjectLabel: string | null
  parents: Link[]
  at: string
  unreadNotification: string | null
  failure: string | null
  reconnect: WorkflowRow['reconnect']
  canRetry: boolean
  /** Only a wait has the phase: `waiting_for_quota` or `waiting_for_credit`. */
  phase: string | null
  provider: string | null
  resumesAt: string | null
  // The task in words that the run does, and the item that the task is for.
  task?: string | null
  item?: string | null
}

export type InboxUpdate = WorkflowUpdate | {
  file: string
  kind: string | null
  title: string
  at: string
  problems: string[]
} | {
  collection: string
  title: string
  at: string
  syncFailure: string
} | {
  id: string
  conversation: string
  title: string
  at: string
}

export interface WaitingCounts {
  total: number
  byApp: Record<string, number>
  byPage: Record<string, number>
}

export interface ScheduledRow {
  id: number
  key: string
}

export interface RowWithEmptyNeeds extends ScheduledRow {
  needs: string[]
}

// What a tick of a workflow on a record did with each row.
export interface ScheduledRows {
  started: ScheduledRow[]
  emptyNeeds: RowWithEmptyNeeds[]
  upToDate: ScheduledRow[]
}

export interface ScheduledRun {
  run: string
  status: string
  createdAt: string
  startedAt: string | null
  finishedAt: string | null
  // Only a finished tick of a workflow on a record has one.
  rows: ScheduledRows | null
  // Only a tick that started nothing has one: the earlier run of the workflow that had not
  // finished. ``run`` above is then the id of the tick, which has no page.
  earlierRun: string | null
}

export interface DashboardSchedule {
  app: string | null
  kind: string
  cron: string | null
  defaultCron: string
  enabled: boolean
  timezone: string
  nextRunAt: string | null
  runs: ScheduledRun[]
}

export type ScheduleArguments = Record<string, unknown>

/** The calls of a schedule, as a change of it sends them. */
export interface ScheduleCalls {
  arguments: ScheduleArguments
  for_each: ScheduleArguments[]
}

export interface ToolField {
  name: string
  title: string
  type: 'string' | 'integer' | 'number' | 'boolean'
  required: boolean
}

export interface ScheduleDetails {
  id: string
  tool: string
  task: string | null
  cron: string
  timezone: string
  nextRunAt: string | null
  isEnabled: boolean
  room: string | null
  channel: string | null
  arguments: ScheduleArguments | null
  forEach: ScheduleArguments[]
  fields: ToolField[]
  /** The newest result of each item of `forEach`, in its order. An item with no run yet has null. */
  results: (ScheduleResult | null)[]
}

export interface DashboardAgentSchedule extends ScheduleDetails {
  conversationId: string | null
  agent: string | null
  arguments: ScheduleArguments
}

/** A reminder of the person. Its cron is empty when it sends once. */
export interface DashboardReminder {
  id: string
  conversationId: string
  agent: string | null
  body: string
  cron: string
  timezone: string
  nextSendAt: string
}

export interface DashboardSchedules {
  rows: DashboardSchedule[]
  schedules: DashboardAgentSchedule[]
  reminders: DashboardReminder[]
}

// The header that the platform shows above a subject. ``id`` keys its status, its
// timeline, and its detail URL. ``key`` is its name.
export interface SubjectSummary {
  id: string
  key: string
}

export interface SubjectStatus {
  isApproval?: boolean
  waitingFor?: string
  approved?: boolean
  // Null when the subject has no status run. Druks never ran it.
  state: RunState | null
  // The status run's id.
  run: string | null
  // The app writes the words of its board lane from these facts. The backend sends
  // no prose. ``kind`` is the kind of the status run. While the run runs, ``agent``
  // is the agent of its latest agent call.
  kind: string | null
  label: string | null
  canRetry: boolean
  agent: string | null
  // The gate of a parked run. The app maps it to its own words.
  gate: string | null
  // ``failure`` tells why the failed status run stopped. ``reason`` is the class of
  // the stop for code. "gate_timeout" is an unanswered gate, not a crash.
  failure: string | null
  reason: string | null
  // When Druks last took up this subject, and whose work it is. A subject that has a row
  // of its own keeps these facts in its columns.
  triggeredAt: string | null
  // The last update of a finished, failed or cancelled run.
  finishedAt?: string | null
  accountUsername: string | null
  // The live phase of the status run while it runs. The shell writes the words.
  // ``phaseEndsAt`` holds the end of a timed phase.
  phase: string | null
  phaseEndsAt: string | null
}

export interface TokenUsage {
  inputTokens: number
  outputTokens: number
  cachedInputTokens: number
  cacheCreationTokens: number
  reasoningTokens: number
  totalTokens: number
}

export interface AgentCallSummary {
  id: string
  // The agent that made this call, such as "summarize". ``label`` is its display name.
  agent: string
  label: string
  /** The subscription owner. Null for installation API keys. */
  accountUsername: string | null
  status: 'running' | 'succeeded' | 'failed' | 'abandoned'
  startedAt: string
  finishedAt?: string | null
  lastError?: string | null
  costUsd?: number | null
  tokens?: TokenUsage | null
}

// A question in the ask. The operator answers it with one of its options.
export interface AskQuestion {
  id: string
  prompt: string
  options: { id: string; label: string; recommended: boolean }[]
}

// A choice that the ask offers, with the words on its button. An answer with a control
// that requires a note must carry a note or an answer to a question.
export interface AskControl {
  id: string
  label: string
  note_required: boolean
}

// The ask that a parked run declares, as input_request with snake_case keys.
// ``presentation`` sets where the operator answers. With "in_app", the shell shows the
// controls, the questions, and the artifact. With "external", it links to ``url``.
export interface InputRequest {
  step?: string
  fields?: {
    name: string
    label: string
    form: string
    title?: boolean
    preview?: boolean
    missing?: boolean
    file?: FileSummary
    plural?: string
    count?: number
    help?: string
  }[]
  description?: string
  after?: string
  singular?: string
  sign_in?: string
  app_title?: string
  allows?: string
  site?: string
  presentation: 'in_app' | 'external'
  label?: string
  url?: string
  approver?: string | null
  /** The approval field that an ask step writes. Its question reads Approve and Reject. */
  approves?: string | null
  /** Each text of an approval that the person can change before Approve, by its field. */
  editable_texts?: { name: string; label: string; type: 'text' | 'markdown'; max_length: number; value: string }[]
  /** The accounts of the question that the shell draws, with ``values``, what the row
   * holds of each field that a drawing shows, and ``context``, the question without them. */
  preview?: { accounts: AccountPreview[]; values: Record<string, unknown>; context: Block[] }
  controls?: AskControl[]
  questions?: AskQuestion[]
  artifact_id?: string | null
  /** The prose or blocks of the workflow. The shell shows them beside the document. */
  context?: string | Block[]
  /** The reply fields that the gate declares. */
  reply_fields?: string[]
}

// The output of a call that the shell shows inside an in-app review.
export interface ArtifactContent {
  kind: string
  title: string
  content: string
}

// One run on the subject's timeline, with its agent calls in execution order.
export interface RunSummary {
  id: string
  // The app that declares the kind of the run. Null for a Workflow file.
  app: string | null
  // The durable kind, such as "field_notes.summarize". ``label`` is its display name
  // from the backend, such as "Summarize".
  kind: string
  label: string
  // The run that this one retries. Null for a first run.
  retryFrom: string | null
  state: RunState
  failure?: string | null
  gate: string | null
  // A retained ask is current only while the run is parked.
  inputRequest?: InputRequest | null
  createdAt: string
  updatedAt: string
  accountUsername: string
  task?: string | null
  item?: string | null
  channel?: string | null
  room?: string | null
  scheduleId?: string | null
  scheduleCron?: string | null
  agentCalls: AgentCallSummary[]
}

// Where a person's message is in its turn.
export type MessageState = 'pending' | 'deferred' | 'delivered' | 'replied' | 'interrupted' | 'cancelled' | 'failed'

export interface AgentChat {
  id: string
  title: string | null
  channel: string | null
  lastMessageAt: string
  isCurrent: boolean
  reply: string | null
}

// A lesson of a saved agent. ``conversationId`` is null when the reader cannot open the
// conversation that the lesson came from.
export interface AgentLesson {
  id: string
  text: string
  state: 'proposed' | 'accepted' | 'declined' | 'retired' | 'moved'
  replaces: string[]
  conversationId: string | null
  correctedBy: Account
  decidedBy: Account | null
  decidedAt: string | null
  // Who retired the lesson, rolled it back, or moved it to the instructions. Null for a lesson
  // that a newer one replaced.
  retiredBy: Account | null
  retiredAt: string | null
  isEdited: boolean
  isFlagged: boolean
  // The tool call that flagged the lesson: its MCP server, or null for a web tool of the
  // harness, its tool, its title and its input. Null when the reader can neither edit the agent
  // nor open the conversation.
  outsideRead: { server: string | null; tool: string; title: string; input: unknown } | null
}

// One run with its app and its subject. ``subject`` is null for a run about no subject.
export interface RunDetail {
  inputs?: Record<string, unknown>
  labels?: Record<string, string>
  choices?: Record<string, Record<string, string>>
  conditions?: Record<string, string>
  answers?: Record<string, {
    label: string; items: [string, string | null][]; action: string; approval: boolean
    note: string | null; username: string | null; time: string
  }[]>
  canStart?: boolean
  canRetry?: boolean
  retried?: string | null
  startedBy?: string | null
  phase?: string | null
  phaseEndsAt?: string | null
  cost?: number | null
  approved?: boolean
  subject: { app: string | null; type: string; id: string } | null
  run: RunSummary
  documents: ArtifactDescriptor[]
  // The text answers of the run's steps, by name. Only a run of a manifest file has them.
  texts: Record<string, string>
  // The steps of the run, in the order of the file. Only a run of a manifest file has them.
  steps: RunStep[]
  // The run stopped, and its file changed since it started.
  canContinue: boolean
}

// What a change of a manifest file did. ``earlierRuns`` counts the live runs that go on with
// the version of their file that they started on.
export interface SavedFile {
  file: string
  earlierRuns: number
}

// A run that a step started, or a start that Druks refused, which has a reason and no
// run. ``item`` is the item of ``forEach``. A run that the caller cannot see has no id
// and no state.
export interface StartedRun {
  item: unknown
  run: string | null
  state: RunState | null
  reason: string | null
}

// A step of a run of a manifest file. ``gave`` holds each value that the step wrote, and
// ``tries`` what each try of a step that repeats gave. ``error`` is why the run failed, on
// the step that failed.
export interface RunStep {
  name: string
  state: 'finished' | 'skipped' | 'running' | 'waiting' | 'failed' | 'cancelled' | 'not_reached'
  error: string | null
  agentCalls: string[]
  gave: Record<string, unknown>
  tries: Record<string, unknown>[]
  runs: StartedRun[]
}

// One row of the active board. It holds the subject summary and the lifecycle status.
export interface SubjectRow<S extends SubjectSummary = SubjectSummary> {
  summary: S
  status: SubjectStatus
}

// The full read of one subject. It holds its summary, its status, and its timeline.
// The timeline lists its runs, oldest first, each with its agent calls.
export interface SubjectResponse<S extends SubjectSummary = SubjectSummary> {
  summary: S
  status: SubjectStatus
  timeline: RunSummary[]
}

export interface ArtifactFile {
  name: string
  sizeBytes: number
  updatedAt: string
}

// The output of a call that the shell shows by its kind, apart from the raw files.
// ``name`` is its file in the call folder. The transcript files route downloads it as
// it downloads the other files.
export interface ArtifactDescriptor {
  // api.artifact(id) reads its content.
  id: string
  kind: string
  title: string
  name: string
}

// The files of a call on disk, by role. Each one carries its file name. The client
// builds the download URL with subjectApi.transcriptFile.
export interface AgentCallFiles {
  prompt?: ArtifactFile | null
  stdout?: ArtifactFile | null
  stderr?: ArtifactFile | null
  response?: ArtifactFile | null
  metadata?: ArtifactFile | null
  artifact?: ArtifactDescriptor | null
}

export interface TranscriptChunk {
  callId: string
  stream: 'stdout' | 'stderr'
  offset: number
  nextOffset: number
  eof: boolean
  text: string
}

// One installed app, from the backend registry. The shell builds its navigation and
// generic pages from it. ``hasFrontend`` tells that the package ships its own built
// UI, an ESM module that the shell mounts from /app/<name>. ``hasAppFile`` tells that
// Druks made the app from an App file. ``navigation`` holds the links of the column
// that the app declares, as (url, name) pairs.
export interface App {
  name: string
  icon: string
  description: string
  builtin: boolean
  subjectTypes: string[]
  hasFrontend: boolean
  hasAppFile: boolean
  navigation: [string, string][]
  pages: PageEntry[]
  operations: Operation[]
}

// The page declarations of the app, as the shell sees them. They match
// docs/druks-ui.md. They arrive in the order in which routes match.
export interface PageEntry {
  name: string
  label: string
  path: string
  parent: string
  order: number
  subjectType: string
}

export interface Link {
  icon?: 'plus'
  block: 'link'
  label: string
  page: string
  arguments: Record<string, string>
  url: string
  subject: Follows | null
  tone?: 'default' | 'primary'
}

// Where something stands. The app writes the word. The tone selects the presentation.
export interface StatusValue {
  value: 'status'
  label: string
  tone: 'neutral' | 'active' | 'success' | 'warning' | 'danger'
  link: Link | null
}

export interface ActivityLine {
  when: string
  text: string
  mark: 'app' | 'person' | 'failure'
  note?: string
  workflow?: string
  row?: Link
}

export interface TimelineItem {
  when: string
  title: string
  description: string
  choice?: string
  meta?: string
  related?: StatusValue[]
  stopped?: boolean
  status: StatusValue | null
  link: Link | null
}

export interface ProgressStep {
  label: string
  status: StatusValue
}

export interface TextValue {
  value: 'text'
  image: FileSummary | null
  // Druks sets it on the cell that names a row of an App file.
  isTitle?: true
  thumbnail?: boolean
  work?: SubjectStatus
  related?: StatusValue[]
  groupNote?: string
  groupState?: StatusValue
  button?: string
  entries?: string[]
  layout?: 'chips' | 'lines' | 'numbers'
  meta?: string
  state?: StatusValue
  detail?: string
  question?: string
  retry?: string
  askedAt?: string
  primary?: boolean
  schedule?: string
  zone?: string
  nextAt?: string
  text: string
  description: string
  link: Link | null
}

export interface NumberValue {
  value: 'number'
  number: number
  unit: string
  tone: 'neutral' | 'active' | 'success' | 'warning' | 'danger'
}

export interface TimeValue {
  value: 'time'
  when: string | null
  // The word that the shell shows when there is no time.
  empty: string
}

// Where the work on one subject stands. Druks reads the status when it serves
// the page. The shell writes the word.
export interface SubjectStatusValue {
  value: 'subject_status'
  subject: Follows
  working: string
  default: string
  status?: SubjectStatus
}

export interface ControlsValue {
  value: 'controls'
  controls: Array<Action | Link>
}

// One rendered datum. It reads the same way in Facts, Metrics, List, and Table.
export type Value =
  | TextValue
  | NumberValue
  | StatusValue
  | SubjectStatusValue
  | TimeValue
  | ControlsValue

export interface ChartSeries {
  label: string
  points: (number | null)[]
}

export interface Metric {
  label: string
  value: Value
  description: string
}

export interface Fact {
  label: string
  value: Value
}

export interface TableColumn {
  label: string
  align: 'start' | 'end'
}

export interface TableRow {
  cells: (Value | TextValue[])[]
  group: string | TextValue
  detail: string
  key: string
}

export interface CardBlock {
  block: 'card'
  title: string
  description: string
  blocks: Block[]
  controls: (Action | Link)[]
  link?: Link | null
  drag?: Record<string, unknown>
}

export interface EmptyStateBlock {
  block: 'empty_state'
  title: string
  description: string
  controls: (Action | Link)[]
}

export interface ImageBlock {
  block: 'image'
  url: string
  alternativeText: string
  caption: string
}

export interface VideoBlock {
  block: 'video'
  url: string
  title: string
}

export interface FileSummary {
  id: string
  name: string
  contentType: string
  size: number
  url: string
}

export interface Option {
  value: string
  label: string
  group?: string
  link?: Link | null
}

interface FieldBase {
  name: string
  label: string
  helpText: string
  isRequired: boolean
}

// One named input. An action collects it before it runs. A page filter
// collects it in the URL query.
export type Field = Cell | RowsField

// A field that one cell of a row can be: any field but a table of rows.
export type Cell =
  | (FieldBase & { field: 'text'; value: string; placeholder: string })
  | (FieldBase & {
      field: 'text_area'
      value: string
      placeholder: string
      rows: number
      isMarkdown?: boolean
      isList?: boolean
    })
  | (FieldBase & {
      field: 'number'
      value: number | null
      minimum: number | null
      maximum: number | null
      step: number | null
    })
  | (FieldBase & { field: 'date_time'; value: string | null })
  | (FieldBase & { field: 'select'; options: Option[]; value: string })
  | (FieldBase & {
      field: 'multi_select'
      options: Option[]
      value: string[]
      isSearchable?: boolean
    })
  | (FieldBase & { field: 'radio'; options: Option[]; value: string })
  | (FieldBase & { field: 'checkbox'; value: boolean })
  | (FieldBase & { field: 'upload'; accept: string; value?: FileSummary | null })
  | (FieldBase & { field: 'multi_upload'; accept: string; value?: FileSummary[] })
  | (FieldBase & { field: 'secret' })

// A table of rows. It sends a list of objects, or with ``isMany`` false one object or
// null. An empty cell is null.
export type RowsField = FieldBase & {
  field: 'rows'
  fields: Cell[]
  value: Record<string, unknown>[]
  maxRows: number | null
  isMany: boolean
}

export interface Menu {
  block: 'menu'
  label: string
  controls: (Action | Link)[]
}

// A control that calls one of the app's own operations. The shell finds the method
// and the URL of the operation in the roster.
export interface Action {
  icon?: 'plus'
  block: 'action'
  label: string
  operation: string
  arguments: Record<string, unknown>
  fields: Field[]
  tone: 'default' | 'primary' | 'danger'
  confirm: string
  refresh: 'none' | 'page' | 'region'
  link: Link | null
}

// One route that an Action can call. The list leaves out reads. A GET is not an action.
export interface Operation {
  id: string
  method: string
  path: string
}

export type Block =
  | { block: 'text'; text: string }
  | { block: 'markdown'; text: string }
  | { block: 'quote'; text: string }
  | {
      block: 'section'
      count?: number
      title: string
      name: string
      controls: (Action | Link)[]
      blocks: Block[]
      follows: Follows | null
    }
  | { block: 'gate_controls'; subject: Follows; status: SubjectStatus }
  | { block: 'subject_activity'; subject: Follows; limit: number; lines?: ActivityLine[] }
  | { block: 'timeline'; title: string; items: TimelineItem[] }
  | { block: 'calendar'; month: string; items: TimelineItem[] }
  | {
      block: 'progress'
      label: string
      completed: number | null
      total: number
      steps: ProgressStep[]
    }
  | ImageBlock
  | VideoBlock
  | { block: 'files'; title: string; files: FileSummary[] }
  | {
      block: 'chart'
      kind: 'line' | 'bar' | 'area' | 'pie'
      title: string
      categories: string[]
      series: ChartSeries[]
      categoryLabel: string
      valueLabel: string
    }
  | { block: 'image_gallery'; title: string; images: ImageBlock[] }
  | { block: 'metrics'; title: string; metrics: Metric[] }
  | { block: 'facts'; title: string; facts: Fact[]; missing?: string[]; fill?: Link }
  | {
      block: 'table'
      title: string
      columns: TableColumn[]
      rows: TableRow[]
      empty: EmptyStateBlock | null
      select: string
      actions: Action[]
    }
  | { block: 'list'; title: string; items: Value[] }
  | { block: 'stack'; gap: 'small' | 'medium' | 'large'; blocks: Block[] }
  | { block: 'columns'; layout?: 'even' | 'sidebar' | 'split'; blocks: Block[] }
  | Action
  | {
      block: 'form'
      title: string
      description: string
      // A fact is a value that nobody edits. It has no name, so the form does not send it.
      fields: (Field | Fact)[]
      action: Action
      extraActions: Action[]
      submit: 'button' | 'change'
      layout: 'stack' | 'prose' | 'row' | 'inplace'
    }
  | CardBlock
  | {
      block: 'cards'
      title: string
      cards: CardBlock[]
      empty: EmptyStateBlock | null
      layout?: 'wrap' | 'stack' | 'tiles'
      drop?: Action | null
    }
  | {
      block: 'callout'
      tone: 'info' | 'success' | 'warning' | 'danger'
      title: string
      text: string
      controls: (Action | Link)[]
    }
  | { block: 'divider' }
  | EmptyStateBlock
  | Link

// The subject that a page or a named region watches. The shell streams it. It
// rereads the page on each snapshot of the stream. An empty ``subjectId`` watches
// every subject of the type, through the board stream. ``subjectApp`` is the app that
// defines the subject, because two apps can each have a subject of one type and id.
export interface Follows {
  subjectApp: string
  subjectType: string
  subjectId: string
}

/** A field of an add form whose accounts the shell draws as their service shows them,
 * such as a post. ``inputs`` holds the fields of the form that fill each input of the
 * drawing: the first one with a value. */
export interface FormPreview {
  service: string
  field: string
  inputs: Record<string, string[]>
}

/** One account that the shell draws. ``account`` is its name, and ``fields`` holds the
 * field that fills each input of the drawing. */
export interface AccountPreview {
  service: string
  account: string
  fields: Record<string, string>
}

export interface InputOptions {
  type?: string
  fromRow?: boolean
  many?: boolean
  maxLength?: number
  maxItems?: number
  minimum?: number
  maximum?: number
  gone?: boolean
  empty?: string
  add?: Link
  rowLabel?: string
  columns?: Record<string, InputOptions>
  service?: string
  install?: boolean
  connect?: string
}

export interface FormOptions {
  need?: string
  edit?: Link
  kind: 'add' | 'edit' | 'start' | 'remove'
  title?: string
  description?: string
  singular?: string
  owner?: string
  after?: string
  page?: boolean
  inputs: Record<string, InputOptions>
}

// What a page function returned at one moment. It is the ``Page`` of the contract.
export interface PageSnapshot {
  forms?: Record<string, FormOptions>
  editAside?: Block[]
  editBoxes?: Block[]
  editForm?: Extract<Block, { block: 'form' }>
  activityTab?: string
  disabledStarts?: Record<string, string>
  questionCount?: number
  overview?: boolean
  image?: FileSummary
  external?: Link
  cost?: number
  drawings?: { label: string; markdown?: boolean; accounts: AccountPreview[]; values: Record<string, unknown> }[]
  chartOptions?: {
    axis: 'name' | 'ordered' | 'time'
    label: string
    range: string
    noun: string
    empty: string
    links: (Link | null)[]
  }
  calendarOptions?: { nearest: string | null; label: string; choices: Record<string, number> }
  missingValues?: { message: string; rows: TextValue[]; total: number }[]
  listTotal?: number
  datedTotal?: number
  listSort?: Record<string, 'ascending' | 'descending'>
  listLayout?: 'items' | 'ledger' | 'wide' | 'sheet'
  editTitle?: string
  listPlural?: string
  title: string
  previews?: FormPreview[]
  isRefreshedWithDock?: boolean
  status?: SubjectStatusValue | null
  parents?: Link[]
  tabCounts?: Record<string, number>
  relatedMore?: Link
  questionLinks?: Link[]
  description: string
  controls: (Action | Link | Menu)[]
  filters?: Field[]
  blocks: Block[]
  follows: Follows | null
}

// The Workflows page, and the operations that its forms call. A Workflow file belongs to
// no app, so no app lists them.
/** A Workflow file as the check read it, with the keys of the file. A key at its default is absent. */
export interface WorkflowManifest {
  name: string
  description?: string
  label?: string
  agent?: string
  record?: string
  runs?: {
    onRecordAdd?: boolean
    onRecordChange?: string[]
    onDemand?: boolean
    onSchedule?: string
    onEvent?: Record<string, Record<string, unknown>>
    onWorkflowFinished?: string[]
    overlap?: boolean
  }
  inputs?: { name: string, label?: string, type?: string, optional?: boolean, choices?: string[], maxLength?: number }[]
  instructions?: { name: string, prompt?: string, outputs?: WorkflowValue[] }[]
  steps: {
    name: string
    run?: string
    instruction?: string
    ask?: string[]
    approves?: string
    uses?: string
    forEach?: Record<string, string>
    call?: string
    fail?: string
    remove?: string
    outputs?: WorkflowValue[]
  }[]
}

export interface WorkflowRun {
  id: string
  state: RunState
  createdAt: string
  updatedAt: string
  failure: string | null
  requestLabel: string | null
  username: string
  conversationId: string | null
  // Null when a person started the run.
  startedBy: 'schedule' | 'watcher' | 'webhook' | 'workflow' | null
}

/** How a file differs from what Druks loaded when it started. */
export type FileState = 'loaded' | 'new' | 'changed' | 'removed'

/** ``problems`` says why Druks refuses the file. ``question`` is the run that waits for the
 * person's answer. */
export interface WorkflowRow {
  file: string | null
  state: FileState
  problems: string[]
  manifest: WorkflowManifest
  schedule: string | null
  isPaused: boolean
  agent: string | null
  agentMissing?: boolean
  reconnect: { slug: string, title: string } | null
  runs: WorkflowRun[]
  question: string | null
}

export interface WorkflowList {
  workflows: WorkflowRow[]
}

export interface WorkflowStart {
  id: string
  message: string
}

export interface WorkflowDetail extends WorkflowRow {
  runCount?: number
  questions?: string[]
  start: PageSnapshot | null
  operations: Operation[]
  signIns: Record<string, string>
  lastInputs: Record<string, unknown> | null
  currentSteps: Record<string, string>
  /** The Step files that its steps use, by name. */
  stepFiles: string[]
  results: Record<string, string>
  changedAt: string | null
  nextRuns: string[]
  // The installation timezone, in which ``schedule`` runs.
  timezone: string
  // The value of the first input of each run that has one.
  inputs: Record<string, unknown>
  costs: Record<string, number>
  // The cursor of the runs older than ``runs``. Null when there are none.
  nextCursor: string | null
  weekRuns: number
  weekCost: number
  weekPeople: number
}

// Runs of a workflow older than its page shows, with what the page shows beside each one.
export type WorkflowRunPage = Pick<WorkflowDetail, 'runs' | 'inputs' | 'results' | 'currentSteps' | 'costs' | 'nextCursor'>

export interface WorkflowValue {
  name: string
  type?: string | null
  many?: boolean
  optional?: boolean
  fields?: WorkflowValue[]
  choices?: string[]
  value?: string
  label?: string
}

export interface WorkflowEventChoice {
  service: string
  label: string | null
  inputs: WorkflowValue[]
  signIn: { slug: string, access: string[] } | null
  schedule: string | null
  // The watcher that emits the event. Only an installed file is editable: another
  // watcher comes with its service and has no ``file``.
  watcher: WorkflowWatcher | null
}

export type WorkflowEvents = Record<string, WorkflowEventChoice>

interface WorkflowWatcher {
  name: string
  file: string | null
  isEditable: boolean
}

/** ``problems`` says why Druks refuses the file. A ``new`` watcher with no ``targets`` does not
 * run. A ``removed`` one polls until the next start. */
export interface WatcherRow extends WorkflowWatcher {
  state: FileState
  problems: string[]
  label: string
  service: string
  schedule: string
  targets: { kind: 'Workflow' | 'App', name: string, label: string | null }[]
  isPaused: boolean
  pausedBy: string | null
  pausedAt: string | null
  nextPollAt: string | null
  latestPoll: { isFailed: boolean, failure: string | null, failureCode: string | null, updatedAt: string } | null
}

export interface MappedWorkflow {
  name: string
  label?: string
  timezone?: string
  schedule?: string | null
  isPaused?: boolean
  record: string | null
  recordLabels?: Record<string, string>
  scheduleLabel?: string
  runs: NonNullable<WorkflowManifest['runs']>
  steps: Record<string, string>
  uses: string[]
  live: number
}

export interface WorkflowMapPart {
  kind: 'Agent' | 'App' | 'Workflow' | 'Step' | 'Watcher' | 'Service'
  name: string
  title: string
  description: string | null
  file: string | null
  agentId: string | null
  reasons?: string[]
  icon?: string | null
  chosenBy?: string | null
  schedule?: string | null
  timezone?: string | null
  isPaused?: boolean
  problems: number
  uses: string[]
  live: number
  workflows: MappedWorkflow[]
  records: Record<string, string[]>
  inputs: WorkflowValue[]
  outputs: WorkflowValue[]
  event: string | null
  isIdle: boolean
  hasSignIn: boolean
  isConnected: boolean
}

export type WorkflowMap = Record<string, WorkflowMapPart>

export interface ManifestText {
  name: string | null
  kind: WorkflowMapPart['kind'] | null
  text: string
  changedAt: string
}

export interface WorkflowCheck {
  problems: { path: string | null, line: number | null, message: string }[]
  manifest: (WorkflowManifest & { kind: 'Workflow' })
    | { kind: 'Step', name: string, description?: string }
    | { kind: 'Watcher', name: string, description?: string, run?: string }
    | null
  stepFiles: string[]
  // The installation timezone, in which a schedule of the file runs. Only a valid file has it.
  timezone?: string
  // Each watcher of a service that the file replaces, because it has its name or its event.
  replacedWatchers: string[]
}

// The open gate of a parked run. ``parkedAt`` names the exact question. The answer
// sends it back unchanged.
export interface Gate {
  workflow?: string
  expiresAt?: string | null
  waitingFor?: string | null
  run: string
  gate: string
  parkedAt: string
  ask: InputRequest
  artifact: ArtifactContent | null
}

export interface GateAnswer {
  parkedAt: string
  control: string
  answers: Record<string, string>
  edits?: Record<string, string>
  note: string
}


export type AgentEffort = 'low' | 'medium' | 'high' | 'xhigh' | 'max'

/** One entry of the model picker. It holds the model id of the provider and its label. */
export interface CatalogModel {
  id: string
  label: string
}

/** The provider and the billing options of a registered harness. */
export interface Harness {
  name: string
  /** Null for a key-only CLI. */
  provider: string | null
  billingOptions: string[]
  /** Whether this harness runs the providers that an admin adds from Models.dev. */
  hasDirectoryProviders: boolean
  /** Whether Chat runs on this harness. */
  hasChat: boolean
}

/** One model provider, which answers and bills a request. An account holds at
 * most one credential for each provider. Every harness that drives the provider
 * uses that credential. */
export interface Provider {
  id: string
  label: string
  billingOptions: string[]
  /** `login` runs the sign-in flow of the provider. `token` takes a pasted token. Empty for a key-only provider. */
  signIn: string
}

/** The model list of one provider. `label` names the provider. `api_key` is the shared list, read over the key. `subscription` is the list of the person's own plan, or of the unattended account's plan when the provider has no list for the person. */
export interface ProviderCatalog {
  provider: string
  label: string
  billing: Billing
  models: CatalogModel[]
  fetchedAt: string
}

/** One provider that an admin can add by key. `keyVariable` holds the key. Each of `settings` names a value that `apiUrl` takes. */
export interface ProviderDirectoryEntry {
  provider: string
  label: string
  documentationUrl: string | null
  apiUrl: string
  keyVariable: string
  settings: string[]
}

/** The requester's subscription at a provider. */
export interface ProviderSubscription {
  provider: string
  /** The email that the provider gave at connect. It is for display only, never for access. Null for a pasted token. */
  providerEmail: string | null
  expiresAt: string | null
  /** When the person must sign in again. Null when the provider names no end. */
  refreshTokenExpiresAt: string | null
  updatedAt: string
  lastRefreshedAt: string | null
  revokedAt: string | null
  revokedReason: string
  // False after the token expires or after a revocation.
  connected: boolean
}

/** The installation's API key at a provider. */
export interface ProviderKey {
  provider: string
  keyTail: string
  /** Who pasted the key. Null for a key that druks.toml installed. */
  updatedBy: Account | null
  updatedAt: string
  /** The values of a directory provider's settings, by name. Empty for any other provider. */
  settings: Record<string, string>
  /** Whether druks.toml installed the key. Nobody can replace or remove it in Settings. */
  managed: boolean
}

export interface Account {
  id: string
  username: string
  isDefault: boolean
  role: AccountRole
}

export type AccountRole = 'admin' | 'member'

export interface Team {
  id: string
  name: string
  members: Account[]
  apps: string[]
}

export interface TeamInput {
  name: string
  memberIds: string[]
  apps: string[]
}

export interface AgentInput {
  name: string
  description: string
  instructions: string
  skills: string[]
  // The services and MCP servers that the agent reaches, each by its name.
  services: string[]
  harness: string
  model: string
  effort: AgentEffort | null
  isPrivate: boolean
  ownerId: string | null
  parentId: string | null
  channels: AgentChannelInput[]
  // The id of an uploaded png, jpg or gif.
  picture: string | null
}

export interface AgentBilling {
  method: Billing
  providerLabel: string
  account: Account | null
}

// A service or MCP server that an agent can list, with the reader's own sign-in.
export interface AgentService {
  name: string
  title: string
  credential: string
  connected: boolean
  profile: Record<string, unknown>
}

export interface AgentChannelInput {
  source: 'slack' | 'whatsapp' | 'call'
  roomId: string | null
  connectionId: string | null
  sid?: string
  instructions: string
  guestApps?: string[]
}

export interface AgentChannel extends AgentChannelInput {
  id: string
  name: string | null
  guestApps: string[]
}

export interface GuestApp {
  name: string
  title: string
}

export interface AgentRoom {
  id: string
  name: string
  agentId: string | null
  agentName: string | null
}

export interface AgentUsage {
  runs: { running: number; waiting: number; waitingForYou: number }
  conversations: { account: Account | null }[]
  schedules: { id: string; tool: string; cron: string; account: Account }[]
  channelId: string | null
  channelName: string | null
}

export interface AgentDraft extends Omit<AgentInput, 'picture'> {
  picture: FileSummary | null
}

export interface Agent extends AgentDraft {
  id: string
  channels: AgentChannel[]
  // The name of the agent in the file of a workflow. A rename keeps it.
  slug: string
  fileName: string | null
}

// A save answers with the agent, and its channels have no name.
export type SavedAgent = Omit<Agent, 'channels'> & { channels: Omit<AgentChannel, 'name'>[] }

export interface AgentListEntry extends Agent {
  owner: Account | null
  modelLabel: string
  activity: { runs: number; costUsd: number; people: number; lastAskAt: string | null }
  billing: AgentBilling | null
  channelName: string | null
  // Each workflow that works as the agent. ``agent`` is the slug, or the read of the
  // input or the field that named the agent.
  workflows: { kind: string; agent: string }[]
}

export interface ScheduleResult {
  runId: string | null
  conversationId: string | null
  threadUrl: string | null
  createdAt: string
  state: RunState | 'skipped'
  text: string | null
}

export interface AgentSchedule extends ScheduleDetails {
  accountId: string
  accountUsername: string
  conversationId: string | null
}

/** What /api/auth/me answers. It tells how this deployment authenticates, and which
 * account sent the request. It also gives the account's Set up Druks with the steps done. */
export interface Identity {
  authMode: 'none' | 'header' | 'jwt'
  account: Account
  /** All null for an account that Druks did not enroll at a first visit or sign-in. */
  onboardingConversationId: string | null
  onboardingStepsDone: number | null
  /** When the person finished the step that Set up Druks requires: a model for their chats. */
  onboardedAt: string | null
}

/** connectionId is the opaque id of this connect attempt. The client sends it back.
 * Two connects at the same time then keep their own pending state. */
export type ConnectChallenge =
  | { method: 'code'; connectionId: string; authorizeUrl: string }
  | {
      method: 'device'
      connectionId: string
      authorizeUrl: string
      userCode: string
      pollInterval: number
    }

export interface ServiceField {
  name: string
  label: string
  help: string
  type: string
  multiline: boolean
  isRequired: boolean
}

/** One signed-in provider account. The person who consented owns it. */
export interface Connection {
  id: string
  provider: string
  /** What the sign-in is to, with its namespace: `service:<slug>` or `mcp:<name>`. */
  audience: string
  scopes: string[] | null
  /** The apps and the Workflow files that the person lets run on the sign-in. */
  apps: string[]
  identity: Record<string, unknown> & {
    subject?: string
    authority?: string
    source?: string
    email?: string
    email_verified?: boolean
    name?: string
    login?: string
    username?: string
    subscription?: string
  }
  identityStatus: 'resolved' | 'unavailable' | 'failed' | null
  identityError: string | null
  connectedAt: string
  revokedAt: string | null
  revokedReason: string
}

/** A linked WhatsApp number, which is one WAHA session. ``admin`` is the name of the person who
 * sent its one-time code. */
export interface WahaSession {
  id: string
  number: string | null
  name: string | null
  admin: string | null
  /** Whether a public number answers anyone, or only its admin and its test phones. */
  isOpen: boolean
  testPhones: string[]
  isPhonePaired: boolean
  identityStatus: 'resolved' | 'unavailable' | 'failed' | null
  revokedAt: string | null
  revokedReason: string
}

/** A sender on a channel with no person behind it, such as another app's bot or a workflow. */
export interface Automation {
  id: string
  name: string
  isAccepted: boolean
}

/** A Twilio number linked to an app's Bot. A removed one keeps its calls. */
export interface LinkedNumber {
  id: string
  number: string
  revokedAt: string | null
}

/** A call to a linked number. It lasts from the ring to its last line. A caller who hides
 * their number has no `caller`. */
export interface Call {
  id: string
  caller: string
  createdAt: string
  lastLineAt: string
}

/** A line of a call. It is what the caller or the assistant said. */
export interface CallLine {
  id: string
  role: 'user' | 'assistant'
  text: string
}

/** A Twilio number that is not linked yet. */
export interface UnlinkedNumber {
  sid: string
  number: string
}

/** One declared service. It is the registered app of this installation at an
 * outside provider. ``facts`` hold identity only. Stored secrets never leave the
 * backend. */
export interface Service {
  slug: string
  title: string
  description: string
  docs: string
  connected: boolean
  managed: boolean
  managedBy: string | null
  logo: string | null
  isSetUp: boolean
  sharedMethods: string[]
  connectedMethod: string | null
  methods: Record<string, string[]>
  peopleCount: number
  grant: Connection | null
  stoppedAt: string | null
  stoppedReason: string | null
  usesCompanyLogin: boolean
  callbackUrl: string | null
  returnsCredentials: boolean
  hasInstall: boolean
  savedSecrets: string[]
  /** The field of a method that the provider also signs its events with. */
  webhookSecretStoredIn: string | null
  scopeApps: Record<string, string[]>
  facts: Record<string, string | string[] | Record<string, string>>
  connectedAt: string | null
  fields: ServiceField[]
  createUrl: string | null
  installUrl: string | null
  isOauth: boolean
  scopes: string[]
  identityScopes: string[]
  /** False when a new sign-in of a person ends their other sign-ins at the service. */
  multipleAccounts: boolean
  usedBy: string[]
  /** The apps and the Workflow files that a person lets run on a sign-in of the service. */
  signInApps: string[]
  /** The apps of signInApps that show the items of a sign-in to each person who can use the app. */
  sharedApps: string[]
  connections: Connection[]
  /** When Druks last refused a webhook delivery, in the last 24 hours. */
  webhookRefusedAt: string | null
}


export type Billing = 'subscription' | 'api_key'

export interface PersonalSettings {
  timezone: string
  theme: 'system' | 'light' | 'dark'
  notificationChannelId: string | null
  /** The provider of the subscription that runs your own chats with Chat. Null follows Chat's row in Settings → Bots. */
  chatSubscription: 'anthropic' | 'openai' | null
  dockApps: string[] | null
}

/** A Slack channel that the bot is a member of. A person can send their notifications to it. */
export interface NotificationChannel {
  id: string
  name: string
}

export interface InstallationSettings {
  updatedAt: string
  defaultHarness: string
  defaultModel: string
  defaultBilling: Billing
  defaultEffort: string
  fastMode: boolean
  includeApps: boolean
  defaultTimeout: number
}

export interface UpdatePersonalSettingsRequest {
  timezone?: string
  theme?: PersonalSettings['theme']
  notificationChannelId?: string | null
  chatSubscription?: PersonalSettings['chatSubscription']
  dockApps?: PersonalSettings['dockApps']
}

export interface UpdateSettingsRequest {
  defaultHarness?: string
  defaultModel?: string
  defaultBilling?: Billing
  defaultEffort?: string
  fastMode?: boolean
  includeApps?: boolean
  defaultTimeout?: number
}

export type BrowserProfileStatus = 'needs_login' | 'ready' | 'stale'

/** A browser profile, or a site that an app states and that has no profile for
 * the caller: that entry has no id. */
export interface BrowserProfile {
  id: string | null
  site: string
  status: BrowserProfileStatus
  isOwn: boolean
  /** The profile of the installation, which an admin keeps. A person with no profile of
   * their own for the site uses it. */
  isShared: boolean
  isReadOnly: boolean
  /** The names of the apps that state this site. */
  apps: string[]
  /** The chats whose agent the caller allowed on this profile. */
  permissions: BrowserPermission[]
  createdAt: string | null
  lastRefreshedAt: string | null
  lastUsedAt: string | null
}

/** What a person chooses for a new browser profile. Only an admin makes a shared one. */
export interface NewBrowserProfile {
  site: string
  isShared: boolean
  isReadOnly: boolean
}

/** A chat whose agent the caller allowed on a browser profile, and when the permission
 * ends. */
export interface BrowserPermission {
  id: string
  conversationId: string
  title: string | null
  expiresAt: string
}

/** What an agent did in one open browser. */
export interface BrowserRecording {
  id: string
  site: string | null
  profileId: string | null
  conversationId: string | null
  agentCallId: string | null
  runId: string | null
  /** Null for a chat with no title yet, or after the chat or the run is deleted. */
  title: string | null
  agent: string | null
  startedAt: string
  expiresAt: string
  isOpen: boolean
  /** True for the browser of a chat or of a step that holds the shared logins. */
  hasSharedLogins: boolean
  hasScreen: boolean
  canDelete: boolean
  screenshot: FileSummary | null
  duration: number
}

export interface BrowserRecordingDetail extends BrowserRecording {
  entries: BrowserEntry[]
}

/** Where a step clicked on the page, and the size of the page, in pixels. `elapsed` is the
 * second of the screen recording. */
export interface BrowserClick {
  elapsed: number
  x: number
  y: number
  pageWidth: number
  pageHeight: number
}

/** A moment of a recording, with its time in the player. */
export interface BrowserEntry {
  startedAt: string
  elapsed: number
  screenshot: FileSummary | null
  screenRecording: FileSummary | null
  click: BrowserClick | null
  step: string | null
  address: string | null
}

export type Source = 'override' | 'default'
/** A timeout can also be the declared value of the instruction. */
export type TimeoutSource = 'override' | 'declared' | 'default'

export interface InstructionSetting {
  /** The durable id of the instruction, `<app>.<attribute>`. It is the key in the instruction maps of an update. */
  name: string
  /** The declared display name, else the attribute name. */
  label: string
  /** A short text that says what the agent does. */
  description: string
  harness: string
  harnessSource: Source
  model: string
  source: Source
  billing: Billing
  billingSource: Source
  effort: string
  effortSource: Source
  /** Run timeout in seconds. */
  timeout: number
  timeoutSource: TimeoutSource
}

export interface WorkflowSettingField {
  name: string
  /** The label and the one-line help of the field, from its Field(title=, description=). */
  label: string
  help: string
  /** The kind that selects the input control: bool, int, str, enum, secret, or cron. */
  type: string
  value: unknown
  default: unknown
  /** The allowed values of an enum field. Null for every other kind. */
  choices: string[] | null
  choiceDetails: Record<string, { label: string; help: string; group?: string }>
  /** The heading that this field groups under. Empty for a field with no group. */
  section: string
  /** The sibling field and the values of it that show this field. The name is empty
   * when the shell always shows the field. */
  visibleWhenField: string
  visibleWhenValues: unknown[]
  /** For a secret field, whether Druks stores a value now. Null for every other field. */
  secretSet: boolean | null
  /** The value has newlines that matter, such as a pasted PEM. The shell shows a text area. */
  multiline: boolean
  overridden: boolean
  /** A secret file sets the field. The form cannot change or clear it. */
  managed: boolean
}

export interface WorkflowSettings {
  kind: string
  fields: WorkflowSettingField[]
}

export interface McpConnection {
  id: string
  app: string
}

export interface AppSettings {
  name: string
  description: string
  /** The Lucide icon name of the rail glyph, from APP_ICONS. An unknown name gets the default icon. */
  icon: string
  /** True for a platform app. The shell leaves it out of the app roster. */
  builtin: boolean
  /** The id of the app's Bot, which answers people on its channels. */
  bot: string | null
  botAccess: 'public' | 'private' | null
  instructions: InstructionSetting[]
  workflows: WorkflowSettings[]
  /** The settings of the app itself, not of a workflow. */
  settings: WorkflowSettingField[]
}

/** The live choices of an app's settings, keyed by field name. */
export type AppSettingChoices = Record<string, { value: string; label: string; group?: string }[]>

export interface AppsSettingsResponse {
  allowedEfforts: string[]
  apps: AppSettings[]
  /** The chat channels that a Bot answers on now. They are the registered channels with a connected service. */
  channels: string[]
}

// The reason for each refused field, under the name of its app or the kind of its workflow.
export type AppSettingsProblems = Record<string, Record<string, string>>

export interface UpdateAppsSettingsRequest {
  instructionHarnesses?: Record<string, string | null>
  instructionModels?: Record<string, string | null>
  instructionBillings?: Record<string, Billing | null>
  instructionEfforts?: Record<string, string | null>
  instructionTimeouts?: Record<string, number | null>
  /** Keyed by workflow kind. */
  workflowSettings?: Record<string, Record<string, unknown>>
  /** Keyed by app name. */
  appSettings?: Record<string, Record<string, unknown>>
}


export interface EventTopic {
  app: string
  topic: string
}

export interface EventFilters {
  q?: string
  app?: string
  topic?: string
  from?: string
  until?: string
}

export interface FeedItem {
  id: string
  seq: number
  at: string
  // A lifecycle topic, such as "workflow.finished", or a milestone that an app
  // recorded, such as "merged". This client writes the words in lib/feed.
  topic: string
  app?: string | null
  subjectApp?: string | null
  subjectType?: string | null
  subjectId?: string | null
  subjectKey?: string | null
  payload: {
    [fact: string]: unknown
    kind?: string | null
    run?: string | null
    gate?: string | null
    input_requested_at?: string | null
    input_request?: InputRequest | null
    // The questions that an answer answers. The request is another event.
    questions?: AskQuestion[] | null
    result?: Record<string, unknown> | null
    summary?: string | null
    failure?: string | null
    reason?: string | null
    artifact_id?: string | null
  }
}

export interface FeedResponse {
  items: FeedItem[]
  // The snapshot that the live stream continues from.
  cursor: string
  nextCursor: string | null
}

// Whether the subject, run, and artifact that one Activity row recorded still exist.
export interface FeedDestinations {
  isSubjectAvailable: boolean
  isRunAvailable: boolean
  isArtifactAvailable: boolean
}


export interface UsageMetric {
  percentLeft: number | null
  resetsAt: string | null
  model: string | null
}

export interface UsageProviderSummary {
  // The panels, colors, and legends use the registered provider id as a key.
  id: string
  label: string
  available: boolean
  /** True when the requesting account has its own connection. False shows a connect action. */
  connected: boolean
  providerEmail: string | null
  planTier: string | null
  fiveHour: UsageMetric | null
  weeks: UsageMetric[]
  mainLimitReached: boolean | null
  reserve: UsageMetric | null
  // The window metrics of an unmetered plan stay full. The shell shows "unmetered" and
  // the real use, not a quota bar that never moves.
  unlimited: boolean
  scrapedAt: string | null
  ageSeconds: number | null
  stale: boolean
  error: string | null
  rawOutput: string | null
}

export interface UsageResponse {
  providers: UsageProviderSummary[]
}

export interface UsageHistoryPoint {
  t: string
  pct: number
}

export interface UsageWindowHistory {
  model: string | null
  points: UsageHistoryPoint[]
}

export interface UsageProviderHistory {
  id: string
  fiveHour: UsageHistoryPoint[]
  weeks: UsageWindowHistory[]
  reserve: UsageHistoryPoint[]
}

export interface UsageHistoryResponse {
  providers: UsageProviderHistory[]
}

export interface UsageProviderToday {
  id: string
  /** The spend of the viewer's own workflow runs on their subscription. */
  spendUsd: number
  /** The spend of all runs and chat turns on the API key of the installation. */
  keySpendUsd: number
  tokens: number
  runs: number
  // The spend in each local hour, 24 buckets for the histogram.
  hours: number[]
  /** The spend of the viewer's own chat turns on their subscription. */
  chatSpendUsd: number
  chatTokens: number
  chatTurns: number
  chatHours: number[]
}

export interface UsageTodayResponse {
  day: string
  timezone: string
  providers: UsageProviderToday[]
}

export const ALLOWED_EFFORTS: readonly AgentEffort[] = ['low', 'medium', 'high', 'xhigh', 'max']

export interface Skill {
  name: string
  description: string
  enabled: boolean
  updatedAt: string
}

export interface SkillCollection {
  id: string
  source: string
  isUpload: boolean
  name: string
  updatedAt: string
  skills: Skill[]
}

export interface McpServerDirectoryEntry {
  // One server that the dashboard offers to add. ``name`` is the name of the installed row.
  name: string
  title: string
  description: string
  url: string
  // People sign in at the Druks service that owns the host, not at the server.
  usesServiceSignIn: boolean
}

// A personal access token that an agent sends as `Authorization: Bearer …` to call
// this API. Only the prefix shows here. Druks returns the plaintext once, when it
// creates the token.
export interface Pat {
  id: string
  name: string
  prefix: string
  createdAt: string
  expiresAt: string
  lastUsedAt: string | null
  revokedAt: string | null
  status: 'active' | 'expired' | 'revoked'
}

export interface McpServer {
  name: string
  url: string
  isEnabled: boolean
  isOauth: boolean
  identityMode: 'shared' | 'per_user' | null
  // The scopes that a connect requests. Null requests what the server advertises.
  scopes: string[] | null
  // A server from the catalog. Druks manages it. A person can disable it but not
  // remove it.
  builtin: boolean
  // The raw token never leaves the backend. ``hasToken`` only tells whether a token
  // is set.
  hasToken: boolean
  // The live sign-in, or else the one that ended last.
  connection: Connection | null
  keyHeader: string | null
  // The source of the credential that this account uses for the server.
  credential: McpCredential
  // The service that owns the server's host.
  service: string | null
  // People sign in at that service, not at the server.
  usesServiceSignIn: boolean
  // The OAuth client that an admin set. Null when Connect registers one.
  clientId: string | null
  // The redirect URI to register with a client at the provider.
  redirectUri: string | null
}

export type McpCredential = 'headers' | 'grant' | 'service_connection' | 'service_login'

export interface McpServerScopes {
  // What the server advertises, and what a connect requests. Null requests the
  // advertised list.
  advertised: string[]
  requested: string[] | null
}

export interface McpServerConnection {
  // Null names the shared connection that every account uses.
  accountUsername: string | null
}
