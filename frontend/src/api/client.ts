import type {
  Account,
  AgentSchedule,
  AccountRole,
  AgentCallFiles,
  ArtifactContent,
  Automation,
  BrowserProfile,
  BrowserRecording,
  BrowserRecordingDetail,
  NewBrowserProfile,
  Call,
  CallLine,
  ConnectChallenge,
  Connection,
  AgentListEntry,
  AgentInput,
  AgentBilling,
  GuestApp,
  AgentRoom,
  AgentService,
  AgentUsage,
  SavedAgent,
  AgentChat,
  AgentLesson,
  ScheduleCalls,
  ScheduleResult,
  App,
  ManifestText,
  WatcherRow,
  WorkflowCheck,
  WorkflowDetail,
  WorkflowRunPage,
  WorkflowEvents,
  SavedFile,
  WorkflowMap,
  WorkflowList,
  FeedResponse,
  FeedDestinations,
  EventFilters,
  EventTopic,
  FileSummary,
  AppSettingChoices,
  AppsSettingsResponse,
  Harness,
  Identity,
  NotificationChannel,
  Pat,
  PersonalSettings,
  SubjectResponse,
  SubjectSummary,
  Team,
  TeamInput,
  UpdateAppsSettingsRequest,
  UpdatePersonalSettingsRequest,
  UpdateSettingsRequest,
  UsageHistoryResponse,
  UsageResponse,
  UsageTodayResponse,
  Gate,
  GateAnswer,
  PageSnapshot,
  McpServer,
  McpConnection,
  McpServerConnection,
  McpServerDirectoryEntry,
  McpServerScopes,
  RunDetail,
  RunSummary,
  Service,
  Provider,
  ProviderCatalog,
  ProviderDirectoryEntry,
  ProviderKey,
  ProviderSubscription,
  Skill,
  SkillCollection,
  InstallationSettings,
  LinkedNumber,
  InboxDone,
  InboxDonePage,
  NeedsYouItem,
  InboxUpdate,
  FeedItem,
  DashboardSchedules,
  WaitingCounts,
  UnlinkedNumber,
  WahaSession,
} from './types'

// The request's identity did not resolve: typed to branch on. A 401 from druks
// broadcasts so the IdentityBootstrap rechecks /api/auth/me.
export class UnauthorizedError extends Error {}

export class ApiError extends Error {
  readonly status: number
  readonly detail: unknown
  readonly code: string

  constructor(message: string, status: number, detail: unknown, code = '') {
    super(message)
    this.status = status
    this.detail = detail
    this.code = code
  }
}

export const IDENTITY_INVALIDATED_EVENT = 'druks:identity-invalidated'

// The edge refused the request before it reached druks.
export const SESSION_EXPIRED_EVENT = 'druks:session-expired'

// The API has FastAPI and gateway error envelopes. Both carry operator-facing prose.
async function throwApiError(response: Response, path: string): Promise<never> {
  const body = await response.text().catch(() => '')
  let detail: unknown
  let code = ''
  let isFromDruks = false
  try {
    const error = JSON.parse(body)
    detail = error.detail ?? error.message
    if (typeof error.code === 'string') code = error.code
    isFromDruks = typeof error.error === 'string' || typeof error.code === 'string'
  } catch {
    // not JSON — fall through to the status line
  }
  let message = `${response.status} ${response.statusText}: ${body || path}`
  if (typeof detail === 'string' && detail) message = detail
  // Druks names every refusal it makes in its envelope. A 401 or 403 without
  // one is the edge's.
  if ((response.status === 401 || response.status === 403) && !isFromDruks) {
    window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT))
    throw new UnauthorizedError(message)
  }
  if (response.status === 401) {
    window.dispatchEvent(new Event(IDENTITY_INVALIDATED_EVENT))
    throw new UnauthorizedError(message)
  }
  throw new ApiError(message, response.status, detail, code)
}

const SAME_ORIGIN: RequestCredentials = 'same-origin'

// A read that repeats an earlier read is a poll. The W3C traceparent header with
// its sampled flag off tells the server to send no trace of it.
const readPaths = new Set<string>()

function unsampledTraceparent(): string {
  const hex = (size: number) =>
    Array.from(crypto.getRandomValues(new Uint8Array(size)), (byte) => byte.toString(16).padStart(2, '0')).join('')
  return `00-${hex(16)}-${hex(8)}-00`
}

export async function getJSON<T>(path: string): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (readPaths.has(path)) headers.traceparent = unsampledTraceparent()
  readPaths.add(path)
  const response = await fetch(path, { headers, credentials: SAME_ORIGIN })
  if (!response.ok) {
    await throwApiError(response, path)
  }
  return response.json() as Promise<T>
}

// ``method`` widens this to the other writes an action can name; every caller
// that omits it posts.
export async function postJSON<T>(path: string, body: unknown, method = 'POST'): Promise<T> {
  const response = await fetch(path, {
    method,
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    credentials: SAME_ORIGIN,
    body: JSON.stringify(body),
  })
  if (!response.ok) {
    await throwApiError(response, path)
  }
  return response.json() as Promise<T>
}

// Files the operator picked, each under the form field `field`. A file picked inside
// a folder goes with its path in that folder as its name. FormData carries its own
// multipart boundary, so this sends no content type: setting one would replace the
// boundary and the server would read nothing.
export async function postFiles<T>(path: string, field: string, files: readonly File[]): Promise<T> {
  const body = new FormData()
  for (const file of files) body.append(field, file, file.webkitRelativePath || file.name)
  const response = await fetch(path, {
    method: 'POST',
    headers: { Accept: 'application/json' },
    credentials: SAME_ORIGIN,
    body,
  })
  if (!response.ok) {
    await throwApiError(response, path)
  }
  return response.json() as Promise<T>
}

export async function patchJSON<T>(path: string, body: unknown): Promise<T> {
  const response = await fetch(path, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    credentials: SAME_ORIGIN,
    body: JSON.stringify(body),
  })
  if (!response.ok) {
    await throwApiError(response, path)
  }
  return response.json() as Promise<T>
}

export async function deleteRequest(path: string): Promise<void> {
  const response = await fetch(path, { method: 'DELETE', credentials: SAME_ORIGIN })
  if (!response.ok && response.status !== 204) {
    await throwApiError(response, path)
  }
}

export async function deleteJSON<T>(path: string): Promise<T> {
  const response = await fetch(path, {
    method: 'DELETE',
    headers: { Accept: 'application/json' },
    credentials: SAME_ORIGIN,
  })
  if (!response.ok) {
    await throwApiError(response, path)
  }
  return response.json() as Promise<T>
}

// POST a body to a route that answers 204 (no JSON to parse) — e.g. resuming a run.
export async function postNoContent(path: string, body: unknown): Promise<void> {
  const response = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: SAME_ORIGIN,
    body: JSON.stringify(body),
  })
  if (!response.ok) {
    await throwApiError(response, path)
  }
}

// The edge (or none-mode locality) asserts identity; /api/auth/me is the one
// bootstrap read. A 401 here rejects — the bootstrap shows an identity error.
let lastAccountId: string | null = null

export const identityApi = {
  me: async (): Promise<Identity> => {
    const identity = await getJSON<Identity>('/api/auth/me')
    const accountId = identity.account.id
    // The edge can switch who it asserts without any 401 — a recheck that
    // resolves a different account broadcasts so the bootstrap remounts every
    // account-scoped surface instead of streaming as one identity while
    // rendering another.
    if (lastAccountId && accountId !== lastAccountId) {
      window.dispatchEvent(new Event(IDENTITY_INVALIDATED_EVENT))
    }
    lastAccountId = accountId
    return identity
  },
}

// The generic subject read-side every app gets for free at
// ``/api/apps/<app>/<subjectType>/...`` (the platform serves status + timeline;
// the app supplies only its domain summary). Generic over the summary shape,
// so an app keys these on its own subject type.
export const subjectApi = {
  base: (app: string, subjectType: string, id: string | number) =>
    `/api/apps/${encodeURIComponent(app)}/${encodeURIComponent(subjectType)}/${encodeURIComponent(id)}`,
  read: <S extends SubjectSummary>(app: string, subjectType: string, id: string | number) =>
    getJSON<SubjectResponse<S>>(subjectApi.base(app, subjectType, id)),
  boardStream: (app: string, subjectType: string) =>
    `/api/apps/${app}/${subjectType}/stream`,
  stream: (app: string, subjectType: string, id: string | number) =>
    `${subjectApi.base(app, subjectType, id)}/stream`,
  transcriptBase: (callId: string) => `/api/transcripts/${callId}`,
  transcriptFiles: (callId: string) =>
    getJSON<AgentCallFiles>(`${subjectApi.transcriptBase(callId)}/files`),
  transcriptFile: (callId: string, name: string) =>
    `${subjectApi.transcriptBase(callId)}/files/${encodeURIComponent(name)}`,
}

async function sendOperation(method: string, path: string, body: unknown): Promise<unknown> {
  const response = await fetch(path, {
    method,
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    credentials: SAME_ORIGIN,
    body: JSON.stringify(body),
  })
  if (!response.ok) {
    await throwApiError(response, path)
  }
  const text = await response.text()
  if (!text) return undefined
  return JSON.parse(text)
}

export function eventQuery(params: EventFilters & { limit?: number; before?: string; cursor?: string }): string {
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value) query.set(key, String(value))
  }
  return query.toString()
}

export const api = {
  inboxWaiting: () => getJSON<WaitingCounts>('/api/inbox/waiting'),
  inboxUpdates: () => getJSON<InboxUpdate[]>('/api/inbox/updates'),
  needsYouItems: () => getJSON<NeedsYouItem[]>('/api/inbox/needs-you'),
  inboxDone: (last?: Pick<InboxDone, 'doneAt' | 'id'>) => {
    const query = last ? new URLSearchParams({ before: last.doneAt, before_id: last.id }) : null
    return getJSON<InboxDonePage>(`/api/inbox/done${query ? `?${query}` : ''}`)
  },
  dashboardSchedules: () => getJSON<DashboardSchedules>('/api/dashboard/schedules'),
  runSchedule: (kind: string) => postJSON<{ run: string | null }>(`/api/dashboard/schedules/${encodeURIComponent(kind)}/run`, undefined),
  listApps: () => getJSON<App[]>('/api/apps'),
  listWorkflows: () => getJSON<WorkflowList>('/api/workflows'),
  readWorkflow: (name: string) => getJSON<WorkflowDetail>(`/api/workflows/${encodeURIComponent(name)}`),
  readWorkflowRuns: (name: string, before: string) =>
    getJSON<WorkflowRunPage>(`/api/workflows/${encodeURIComponent(name)}/runs?before=${encodeURIComponent(before)}`),
  readWorkflowMap: () => getJSON<WorkflowMap>('/api/workflows/map'),
  listWorkflowEvents: () => getJSON<WorkflowEvents>('/api/workflows/events'),
  listWatchers: () => getJSON<WatcherRow[]>('/api/workflows/watchers'),
  checkWorkflowFile: (text: string, file: string | null) =>
    postJSON<WorkflowCheck>('/api/workflows/files/check', { text, file }),
  deleteWorkflowFile: (file: string) => deleteRequest(`/api/workflows/files/${encodeURIComponent(file)}`),
  readWorkflowFile: (file: string, duplicate = false) =>
    getJSON<ManifestText>(`/api/workflows/files/${encodeURIComponent(file)}${duplicate ? '?duplicate=true' : ''}`),
  readWatcher: (name: string) => getJSON<ManifestText>(`/api/workflows/watchers/${encodeURIComponent(name)}`),
  createWorkflowFile: (text: string) => postJSON<SavedFile>('/api/workflows/files', { text }),
  updateWorkflowFile: (file: string, text: string, changedAt: string) =>
    postJSON<SavedFile>(`/api/workflows/files/${encodeURIComponent(file)}`, { text, changedAt }, 'PUT'),
  // ``path`` is the location under the app's own root: "" for the landing
  // page, "/notes/7" for a detail page.
  readPage: (app: string, path: string, search?: string) =>
    getJSON<PageSnapshot>(`/api/apps/${app}/pages${path}${search ? `?${search}` : ''}`),
  // A parked run's gate. The answer echoes ``parkedAt`` unchanged to name the exact
  // question that it answers. A run that re-parked rejects the stale one.
  getGate: (run: string) => getJSON<Gate>(`/api/gates/${run}`),
  // An action's own call. The shell fills the path from the payload and sends
  // what is left as the body; the platform route keeps the identity gate. An
  // operation that returns no content is a success like any other.
  callOperation: (method: string, path: string, body: unknown) =>
    sendOperation(method, path, body),
  // An UploadField's file, stored under the app whose page holds the form. The
  // form then submits the id it answers with.
  upload: (app: string, file: File) => postFiles<FileSummary>(`/api/apps/${app}/uploads`, 'file', [file]),
  answerGate: (run: string, answer: GateAnswer) =>
    postJSON<{ run: string; parkedAt: string; result: string; message: string }>(
      `/api/gates/${run}/answer`,
      answer,
    ),
  artifact: (id: string) => getJSON<ArtifactContent>(`/api/artifacts/${id}`),
  resumeRun: (
    runId: string,
    body: Omit<GateAnswer, 'parkedAt'>,
  ) => postNoContent(`/api/runs/${runId}/resume`, body),
  runEvents: (run: string) => getJSON<FeedItem[]>(`/api/runs/${run}/events`),
  getRun: (runId: string) => getJSON<RunDetail>(`/api/runs/${runId}`),
  // Cancel is a run-level action, not a review verdict — it ends any active run.
  cancelRun: (runId: string, reason: string) =>
    postJSON<{ run: string; result: string }>(`/api/runs/${runId}/cancel`, { reason }),
  retryRun: (runId: string) =>
    postJSON<{ run: string; message: string }>(`/api/runs/${runId}/retry`, undefined),
  continueRun: (runId: string) =>
    postJSON<{ run: string; message: string }>(`/api/runs/${runId}/continue`, undefined),
  listEvents: (params: EventFilters & { limit?: number; before?: string } = {}) => {
    const query = eventQuery(params)
    return getJSON<FeedResponse>(`/api/events${query ? `?${query}` : ''}`)
  },
  listEventTopics: (app?: string) =>
    getJSON<EventTopic[]>(`/api/events/topics${app ? `?app=${encodeURIComponent(app)}` : ''}`),
  getEventDestinations: (seq: number) =>
    getJSON<FeedDestinations>(`/api/events/${seq}/destinations`),
  getSettings: () => getJSON<InstallationSettings>('/api/settings'),
  updateSettings: (body: UpdateSettingsRequest) =>
    patchJSON<InstallationSettings>('/api/settings', body),
  getPersonalSettings: () => getJSON<PersonalSettings>('/api/settings/personal'),
  updatePersonalSettings: (body: UpdatePersonalSettingsRequest) =>
    patchJSON<PersonalSettings>('/api/settings/personal', body),
  harnesses: () => getJSON<Harness[]>('/api/settings/harnesses'),
  accounts: () => getJSON<Account[]>('/api/auth/accounts'),
  setAccountRole: (accountId: string, role: AccountRole) =>
    patchJSON<Account>(`/api/auth/accounts/${encodeURIComponent(accountId)}`, { role }),
  teams: () => getJSON<Team[]>('/api/teams'),
  createTeam: (body: TeamInput) => postJSON<Team>('/api/teams', body),
  updateTeam: (teamId: string, body: TeamInput) =>
    postJSON<Team>(`/api/teams/${encodeURIComponent(teamId)}`, body, 'PUT'),
  deleteTeam: (teamId: string) => deleteRequest(`/api/teams/${encodeURIComponent(teamId)}`),
  agents: () => getJSON<AgentListEntry[]>('/api/agents'),
  agentFromPrompt: (prompt: string, defaults: Pick<AgentInput, 'harness' | 'model' | 'isPrivate'>) =>
    postJSON<Pick<AgentInput, 'name' | 'description' | 'instructions' | 'skills' | 'services' | 'harness' | 'model' | 'isPrivate'>>('/api/agents/draft', { prompt, ...defaults }),
  improveAgentInstructions: (instructions: string) =>
    postJSON<{ instructions: string }>('/api/agents/improve-instructions', { instructions }),
  agentBilling: ({ harness, model, isPrivate, ownerId }: Pick<AgentInput, 'harness' | 'model' | 'isPrivate' | 'ownerId'>) => {
    const params = new URLSearchParams({ harness, model, isPrivate: String(isPrivate) })
    if (ownerId) params.set('ownerId', ownerId)
    return getJSON<AgentBilling>(`/api/agents/billing?${params}`)
  },
  agentRooms: () => getJSON<AgentRoom[]>('/api/agents/rooms'),
  guestApps: () => getJSON<GuestApp[]>('/api/agents/guest-apps'),
  agentServices: () => getJSON<AgentService[]>('/api/agents/services'),
  agentUsage: (agentId: string) =>
    getJSON<AgentUsage>(`/api/agents/${encodeURIComponent(agentId)}/usage`),
  createAgent: (body: Omit<AgentInput, 'ownerId'>) =>
    postJSON<SavedAgent>('/api/agents', body),
  updateAgent: (agentId: string, body: Partial<AgentInput>) =>
    patchJSON<SavedAgent>(`/api/agents/${encodeURIComponent(agentId)}`, body),
  deleteAgent: (agentId: string) =>
    deleteRequest(`/api/agents/${encodeURIComponent(agentId)}`),
  agent: (agentId: string) =>
    getJSON<AgentListEntry>(`/api/agents/${encodeURIComponent(agentId)}`),
  agentWaiting: (agentId: string) =>
    getJSON<RunSummary[]>(`/api/agents/${encodeURIComponent(agentId)}/waiting`),
  agentConversations: (agentId: string) =>
    getJSON<AgentChat[]>(`/api/agents/${encodeURIComponent(agentId)}/conversations`),
  agentLessons: (agentId: string) =>
    getJSON<AgentLesson[]>(`/api/agents/${encodeURIComponent(agentId)}/lessons`),
  // Accept can include the edited text of a proposal.
  changeLesson: (agentId: string, lessonId: string, action: 'accept' | 'decline' | 'edit' | 'retire' | 'roll-back' | 'move', text?: string) =>
    postNoContent(`/api/agents/${encodeURIComponent(agentId)}/lessons/${encodeURIComponent(lessonId)}/${action}`, text === undefined ? undefined : { text }),
  scheduleRooms: () => getJSON<NotificationChannel[]>('/api/schedules/rooms'),
  createAgentSchedule: (agentId: string, schedule: { task: string; for_each: string[]; cron: string; room: string | null }) =>
    postJSON<{ id: string }>(`/api/agents/${encodeURIComponent(agentId)}/schedules`, schedule),
  scheduleRuns: (scheduleId: string, index: number, before?: string) =>
    getJSON<{ runs: ScheduleResult[]; nextCursor: string | null }>(`/api/schedules/${encodeURIComponent(scheduleId)}/runs?index=${index}${before ? `&before=${encodeURIComponent(before)}` : ''}`),
  setScheduleEnabled: (scheduleId: string, isEnabled: boolean) =>
    postJSON<{ isEnabled: boolean }>(`/api/schedules/${encodeURIComponent(scheduleId)}`, { isEnabled }, 'PATCH'),
  // Only the owner of the schedule can change it.
  changeSchedule: (scheduleId: string, change: ScheduleCalls & { tool: string; cron: string }) =>
    postJSON<unknown>(`/api/schedules/${encodeURIComponent(scheduleId)}`, change, 'PUT'),
  // A reminder sends once at sendAt, or again and again on cron.
  changeReminder: (reminderId: string, change: { sendAt: string } | { cron: string }) =>
    postJSON<unknown>(`/api/apps/chat/reminders/${encodeURIComponent(reminderId)}`, change, 'PATCH'),
  deleteReminder: (reminderId: string) =>
    deleteRequest(`/api/apps/chat/reminders/${encodeURIComponent(reminderId)}`),
  agentSchedules: (agentId: string) =>
    getJSON<AgentSchedule[]>(`/api/agents/${encodeURIComponent(agentId)}/schedules`),
  stopSchedule: (scheduleId: string) =>
    deleteRequest(`/api/schedules/${encodeURIComponent(scheduleId)}`),
  providers: () => getJSON<Provider[]>('/api/providers'),
  providerSubscriptions: () => getJSON<ProviderSubscription[]>('/api/providers/subscriptions'),
  providerKeys: () => getJSON<ProviderKey[]>('/api/providers/keys'),
  providerCatalogs: () => getJSON<ProviderCatalog[]>('/api/providers/catalogs'),
  providerDirectory: () => getJSON<ProviderDirectoryEntry[]>('/api/providers/directory'),
  startProviderConnect: (id: string) =>
    postJSON<ConnectChallenge>(`/api/providers/${encodeURIComponent(id)}/connection/start`, {}),
  completeProviderConnect: (id: string, code: string, connectionId: string) =>
    postJSON<Account>(`/api/providers/${encodeURIComponent(id)}/connection/complete`, {
      code,
      connectionId,
    }),
  // The connected account after the operator approves a device code; null until then.
  checkProviderConnect: (id: string, connectionId: string) =>
    postJSON<Account | null>(`/api/providers/${encodeURIComponent(id)}/connection/check`, {
      connectionId,
    }),
  createProviderKey: (id: string, key: string, settings: Record<string, string>) =>
    postJSON<ProviderKey>(`/api/providers/${encodeURIComponent(id)}/key`, { key, settings }),
  removeProviderKey: (id: string) => deleteRequest(`/api/providers/${encodeURIComponent(id)}/key`),
  disconnectProvider: (id: string) =>
    deleteRequest(`/api/providers/${encodeURIComponent(id)}/connection`),
  signInWithToken: (id: string, token: string) =>
    postJSON<ProviderSubscription>(`/api/providers/${encodeURIComponent(id)}/sign-in/token`, {
      token,
    }),
  // The appliance's own identities at external services — connect verifies the
  // pasted credentials against the provider before anything replaces a working
  // identity. Field names come from each entry's spec.
  services: () => getJSON<Service[]>('/api/services'),
  connectService: (slug: string, fields: Record<string, string>) =>
    postJSON<Service>(`/api/services/${encodeURIComponent(slug)}`, fields),
  disconnectService: (slug: string) =>
    deleteRequest(`/api/services/${encodeURIComponent(slug)}`),
  listConnections: () => getJSON<Connection[]>('/api/oauth/connections'),
  setConnectionApps: (connectionId: string, apps: string[]) =>
    postJSON<Connection>(
      `/api/oauth/connections/${encodeURIComponent(connectionId)}/apps`,
      { apps },
      'PUT',
    ),
  disconnectConnection: (connectionId: string) =>
    deleteRequest(`/api/oauth/connections/${encodeURIComponent(connectionId)}`),
  // The automations that tagged the Slack bot in a room.
  slackAutomations: () => getJSON<Automation[]>('/api/apps/chat/services/slack/automations'),
  acceptSlackAutomation: (id: string) =>
    postJSON<Automation>(
      `/api/apps/chat/services/slack/automations/${encodeURIComponent(id)}/accept`,
      {},
    ),
  removeSlackAutomation: (id: string) =>
    deleteRequest(`/api/apps/chat/services/slack/automations/${encodeURIComponent(id)}`),
  // An app's linked WhatsApp numbers.
  wahaSessions: (app: string) =>
    getJSON<WahaSession[]>(`/api/apps/chat/services/waha/sessions?app=${encodeURIComponent(app)}`),
  linkWahaSession: (app: string) =>
    postJSON<WahaSession>('/api/apps/chat/services/waha/sessions', { app }),
  wahaSessionQr: (id: string) =>
    getJSON<{ mimetype: string; data: string }>(
      `/api/apps/chat/services/waha/sessions/${encodeURIComponent(id)}/qr`,
    ),
  relinkWahaSession: (id: string) =>
    postJSON<WahaSession>(`/api/apps/chat/services/waha/sessions/${encodeURIComponent(id)}/relink`, {}),
  removeWahaSession: (id: string) =>
    deleteRequest(`/api/apps/chat/services/waha/sessions/${encodeURIComponent(id)}`),
  updateWahaSession: (id: string, update: Pick<WahaSession, 'isOpen' | 'testPhones'>) =>
    patchJSON<WahaSession>(`/api/apps/chat/services/waha/sessions/${encodeURIComponent(id)}`, update),
  openOneTimeCode: (connectionId: string) =>
    postJSON<{ code: string; expiresIn: number }>(
      `/api/apps/chat/connections/${encodeURIComponent(connectionId)}/one-time-code`,
      {},
    ),
  pair: (connectionId: string) =>
    postJSON<{ code: string; expiresIn: number }>(
      `/api/apps/chat/connections/${encodeURIComponent(connectionId)}/pairing`,
      {},
    ),
  unpair: (connectionId: string) =>
    deleteRequest(`/api/apps/chat/connections/${encodeURIComponent(connectionId)}/pairing`),
  linkedNumbers: (app: string) =>
    getJSON<LinkedNumber[]>(`/api/apps/chat/services/twilio/numbers?app=${encodeURIComponent(app)}`),
  mcpConnections: (app: string) =>
    getJSON<McpConnection[]>(`/api/apps/chat/services/mcp/connections?app=${encodeURIComponent(app)}`),
  connectMcp: (app: string) =>
    postJSON<McpConnection>('/api/apps/chat/services/mcp/connections', { app }),
  removeMcpConnection: (id: string) =>
    deleteRequest(`/api/apps/chat/services/mcp/connections/${encodeURIComponent(id)}`),
  unlinkedNumbers: () =>
    getJSON<UnlinkedNumber[]>('/api/apps/chat/services/twilio/numbers/unlinked'),
  linkNumber: (app: string, sid: string) =>
    postJSON<LinkedNumber>('/api/apps/chat/services/twilio/numbers', { app, sid }),
  removeNumber: (id: string) =>
    deleteRequest(`/api/apps/chat/services/twilio/numbers/${encodeURIComponent(id)}`),
  calls: (numberId: string) =>
    getJSON<Call[]>(`/api/apps/chat/services/twilio/numbers/${encodeURIComponent(numberId)}/calls`),
  callLines: (numberId: string, callId: string) =>
    getJSON<CallLine[]>(
      `/api/apps/chat/services/twilio/numbers/${encodeURIComponent(numberId)}/calls/${encodeURIComponent(callId)}`,
    ),
  browserRecordings: (filters: { site?: string; conversationId?: string; agentCallId?: string }) => {
    const query = new URLSearchParams(filters).toString()
    return getJSON<BrowserRecording[]>(`/api/browsers/recordings${query ? `?${query}` : ''}`)
  },
  browserRecording: (id: string) =>
    getJSON<BrowserRecordingDetail>(`/api/browsers/recordings/${encodeURIComponent(id)}`),
  deleteBrowserRecording: (id: string) =>
    deleteRequest(`/api/browsers/recordings/${encodeURIComponent(id)}`),
  browserProfiles: () => getJSON<BrowserProfile[]>('/api/browsers/profiles'),
  removeBrowserPermission: (id: string, permissionId: string) =>
    deleteRequest(
      `/api/browsers/profiles/${encodeURIComponent(id)}/permissions/${encodeURIComponent(permissionId)}`,
    ),
  createBrowserProfile: (profile: NewBrowserProfile) =>
    postJSON<BrowserProfile>('/api/browsers/profiles', profile),
  updateBrowserProfile: (id: string, isReadOnly: boolean) =>
    patchJSON<BrowserProfile>(`/api/browsers/profiles/${encodeURIComponent(id)}`, { isReadOnly }),
  deleteBrowserProfile: (id: string) =>
    deleteRequest(`/api/browsers/profiles/${encodeURIComponent(id)}`),
  openBrowserProfileLoginWindow: (id: string) =>
    postNoContent(`/api/browsers/profiles/${encodeURIComponent(id)}/login-window`, undefined),
  // messageId names the reply whose browser card opened the window: its agent goes on.
  // runId names the workflow whose question opened it: the workflow goes on.
  saveBrowserProfileLoginWindow: (id: string, opener: { messageId?: string; runId?: string }) =>
    postNoContent(`/api/browsers/profiles/${encodeURIComponent(id)}/login-window/save`, opener),
  cancelBrowserProfileLoginWindow: (id: string) =>
    postNoContent(`/api/browsers/profiles/${encodeURIComponent(id)}/login-window/cancel`, undefined),
  getAppSettings: () => getJSON<AppsSettingsResponse>('/api/settings/apps'),
  getAppSettingChoices: (name: string) =>
    getJSON<AppSettingChoices>(`/api/settings/apps/choices?app=${encodeURIComponent(name)}`),
  updateAppSettings: (body: UpdateAppsSettingsRequest) =>
    patchJSON<AppsSettingsResponse>('/api/settings/apps', body),
  listNotificationChannels: () =>
    getJSON<NotificationChannel[]>('/api/notifications/channels'),
  markNotificationRead: (id: string) => postNoContent(`/api/notifications/${id}/read`, undefined),
  usage: () => getJSON<UsageResponse>('/api/apps/usage'),
  refreshUsage: () => postJSON<void>('/api/apps/usage/refresh', {}),
  usageHistory: () => getJSON<UsageHistoryResponse>('/api/apps/usage/history'),
  usageToday: () => getJSON<UsageTodayResponse>('/api/apps/usage/today'),

  // Skills — a collection is a GitHub repo or an uploaded folder of one-or-more
  // skills, projected onto the sandbox VMs.
  skillCollections: () => getJSON<SkillCollection[]>('/api/apps/skills'),
  installSkillCollection: (url: string) => postJSON<SkillCollection>('/api/apps/skills', { url }),
  uploadSkillFolder: (files: readonly File[]) =>
    postFiles<SkillCollection>('/api/apps/skills/upload', 'files', files),
  uploadSkillFolderAgain: (id: string, files: readonly File[]) =>
    postFiles<SkillCollection>(`/api/apps/skills/${encodeURIComponent(id)}/upload`, 'files', files),
  syncSkillCollection: (id: string) =>
    postJSON<SkillCollection>(`/api/apps/skills/${encodeURIComponent(id)}/sync`, undefined),
  removeSkillCollection: (id: string) =>
    deleteRequest(`/api/apps/skills/${encodeURIComponent(id)}`),
  setSkillEnabled: (collectionId: string, name: string, enabled: boolean) =>
    patchJSON<Skill>(
      `/api/apps/skills/${encodeURIComponent(collectionId)}/skills/${encodeURIComponent(name)}`,
      { enabled },
    ),

  // Personal access tokens — the agent door to this same API. The plaintext
  // comes back once, on mint; list rows carry the prefix only. Management
  // admits the edge/none operator identity alone — never a bearer token.
  pats: () => getJSON<Pat[]>('/api/auth/personal-tokens'),
  createPat: (name: string) => postJSON<{ token: string }>('/api/auth/personal-tokens', { name }),
  revokePat: (id: string) =>
    deleteJSON<Pat>(`/api/auth/personal-tokens/${encodeURIComponent(id)}`),

  // MCP servers — owned by the backend, delivered into every agent VM. Secret
  // header values are write-only: sent on create, redacted in every
  // response. A bearer is the Authorization header spelled out. An OAuth
  // server takes no secret header. Keyed by name (a built-in has no id until
  // an operator overlays it).
  mcpServers: () => getJSON<McpServer[]>('/api/mcp-servers'),
  createMcpServer: (body: {
    name: string
    url: string
    secret_headers?: Record<string, string>
    per_user?: boolean
    is_oauth?: boolean
  }) => postJSON<McpServer>('/api/mcp-servers', body),
  // The vetted servers the dashboard offers. Adding one sends only its name;
  // the url never comes from the client.
  mcpServerDirectory: () => getJSON<McpServerDirectoryEntry[]>('/api/mcp-servers/directory'),
  addDirectoryMcpServer: (name: string) =>
    postJSON<McpServer>('/api/mcp-servers/directory', { name }),
  setMcpServerEnabled: (name: string, isEnabled: boolean) =>
    patchJSON<McpServer>(`/api/mcp-servers/${encodeURIComponent(name)}`, { is_enabled: isEnabled }),
  mcpServerConnections: (name: string) =>
    getJSON<McpServerConnection[]>(`/api/mcp-servers/${encodeURIComponent(name)}/connections`),
  removeMcpServer: (name: string) => deleteRequest(`/api/mcp-servers/${encodeURIComponent(name)}`),
  // OAuth servers: connect returns the consent URL to open; the grant lands via
  // the provider's redirect to druks' callback, never through this client.
  connectMcpServer: (name: string, identityMode: string) =>
    postJSON<{ authorizationUrl: string }>(
      `/api/mcp-servers/${encodeURIComponent(name)}/connect`,
      { identity_mode: identityMode },
    ),
  connectPersonalMcpServer: (name: string) =>
    postJSON<{ authorizationUrl: string }>(
      `/api/mcp-servers/${encodeURIComponent(name)}/connect/me`,
      undefined,
    ),
  disconnectMcpServer: (name: string) =>
    deleteRequest(`/api/mcp-servers/${encodeURIComponent(name)}/grant`),
  disconnectPersonalMcpServer: (name: string) =>
    deleteRequest(`/api/mcp-servers/${encodeURIComponent(name)}/grant/me`),
  setMcpServerHeaders: (name: string, secretHeaders: Record<string, string>) =>
    postJSON<McpServer>(
      `/api/mcp-servers/${encodeURIComponent(name)}/headers`,
      { secret_headers: secretHeaders },
      'PUT',
    ),
  setPersonalMcpServerHeaders: (name: string, secretHeaders: Record<string, string>) =>
    postJSON<McpServer>(
      `/api/mcp-servers/${encodeURIComponent(name)}/headers/me`,
      { secret_headers: secretHeaders },
      'PUT',
    ),
  removeMcpServerHeaders: (name: string) =>
    deleteRequest(`/api/mcp-servers/${encodeURIComponent(name)}/headers`),
  removePersonalMcpServerHeaders: (name: string) =>
    deleteRequest(`/api/mcp-servers/${encodeURIComponent(name)}/headers/me`),
  mcpServerScopes: (name: string) =>
    getJSON<McpServerScopes>(`/api/mcp-servers/${encodeURIComponent(name)}/scopes`),
  setMcpServerScopes: (name: string, scopes: string[]) =>
    postJSON<McpServer>(`/api/mcp-servers/${encodeURIComponent(name)}/scopes`, { scopes }, 'PUT'),
  removeMcpServerScopes: (name: string) =>
    deleteRequest(`/api/mcp-servers/${encodeURIComponent(name)}/scopes`),
  setMcpServerClient: (name: string, clientId: string, clientSecret: string) =>
    postJSON<McpServer>(
      `/api/mcp-servers/${encodeURIComponent(name)}/client`,
      { client_id: clientId, client_secret: clientSecret },
      'PUT',
    ),
  removeMcpServerClient: (name: string) =>
    deleteRequest(`/api/mcp-servers/${encodeURIComponent(name)}/client`),
}
