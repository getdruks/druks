import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useContext, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Link } from 'wouter'

import { App } from './App'
import { api, ApiError, identityApi } from './api/client'
import type { Identity, App as InstalledApp, PersonalSettings } from './api/types'
import { registerAppUI } from './apps/registry'
import { Page } from './components/Page'
import { GateControls } from './druksui/GateControls'
import { pageQueryKey } from './druksui/pages'
import { ActionMessageContext } from './lib/shell'

vi.mock('./apps', () => ({}))
vi.mock('./api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./api/client')>()),
  api: {
    inboxWaiting: vi.fn(),
    needsYouItems: vi.fn(),
    changeLesson: vi.fn(),
    inboxUpdates: vi.fn(),
    inboxDone: vi.fn(),
    artifact: vi.fn(),
    runEvents: vi.fn(),
    retryRun: vi.fn(),
    getGate: vi.fn(),
    answerGate: vi.fn(),
    listApps: vi.fn(),
    readPage: vi.fn(),
    markNotificationRead: vi.fn().mockResolvedValue(undefined),
    getAppSettings: vi.fn(),
    getPersonalSettings: vi.fn(),
    updatePersonalSettings: vi.fn(),
  },
  identityApi: { me: vi.fn() },
}))
vi.mock('./components/SettingsPages', () => ({
  SettingsPages: ({ headingActions }: { headingActions?: ReactNode }) => (
    <>
      <h1>Settings form</h1>
      {headingActions}
    </>
  ),
}))
vi.mock('./pages/ChatPage', () => ({
  ChatPage: ({ id }: { id?: string }) => (
    <>
      <h1>{id ? `Conversation ${id}` : 'Conversations'}</h1>
      <Link href="/apps/chat/settings">Chat Settings</Link>
    </>
  ),
}))
vi.mock('./pages/EventsPage', () => ({ EventsPage: () => <h1>Activity feed</h1> }))
vi.mock('./pages/AgentsPage', () => ({ AgentsPage: () => <h1>Agent list</h1> }))
vi.mock('./pages/AgentPage', () => ({ AgentPage: ({ id }: { id: string }) => <h1>Agent {id}</h1> }))
vi.mock('./pages/BrowsersPage', () => ({ BrowsersPage: () => <h1>Browser list</h1> }))
vi.mock('./pages/RecordingPage', () => ({ RecordingPage: ({ id }: { id: string }) => <h1>Recording {id}</h1> }))
vi.mock('./pages/RunPage', () => ({ RunPage: ({ id }: { id: string }) => <h1>Run {id}</h1> }))
vi.mock('./pages/StepPage', () => ({ StepPage: ({ name }: { name: string }) => <h1>Step {name}</h1> }))
vi.mock('./pages/UsagePage', () => ({ UsagePage: () => <h1>Usage report</h1> }))
vi.mock('./pages/SchedulesPage', () => ({ SchedulesPage: () => <h1>Schedule list</h1> }))
vi.mock('./pages/WatchersPage', () => ({ WatchersPage: () => <h1>Watchers</h1> }))
vi.mock('./pages/WorkflowsPage', () => ({ WorkflowsPage: () => <h1>Workflow list</h1> }))
vi.mock('./pages/MapPage', () => ({ MapPage: () => <h1>Map</h1> }))
vi.mock('./pages/WorkflowPage', () => ({ WorkflowPage: ({ name }: { name: string }) => <h1>Workflow {name}</h1> }))
vi.mock('./pages/WorkflowEditorPage', () => ({
  WorkflowEditorPage: () => <h1>Workflow editor</h1>,
  WorkflowEditPage: () => <h1>Workflow editor</h1>,
}))
vi.mock('./druksui/AppPage', () => ({
  AppPage: ({ app }: { app: string }) => <Page inset><AppHome title={`${app} home`} /></Page>,
}))
vi.mock('./apps/InstalledAppHost', () => ({
  InstalledAppHost: ({ name }: { name: string }) => <AppHome title={`${name} mounted`} />,
}))

function AppHome({ title }: { title: string }) {
  const { showMessage } = useContext(ActionMessageContext)
  return (
    <>
      <h1>{title}</h1>
      <button onClick={() => showMessage({ role: 'status', text: 'Saved.' })}>Save</button>
    </>
  )
}

const account = {
  id: 'operator',
  username: 'sam@example.invalid',
  isDefault: true,
  role: 'admin' as const,
}
const settingsLink = `Settings for ${account.username}`
const roster: InstalledApp[] = [
  {
    name: 'notes',
    icon: 'book',
    description: 'Team notebook',
    builtin: false,
    subjectTypes: [],
    hasFrontend: false,
    hasAppFile: false,
    navigation: [
      ['/notes', 'Overview'],
      ['/notes/history', 'History'],
    ],
    pages: [],
    operations: [],
  },
  {
    name: 'external',
    icon: 'box',
    description: 'Standalone app',
    builtin: false,
    subjectTypes: [],
    hasFrontend: true,
    hasAppFile: false,
    navigation: [],
    pages: [],
    operations: [],
  },
  {
    name: 'headless',
    icon: 'box',
    description: 'Generic app',
    builtin: false,
    subjectTypes: [],
    hasFrontend: false,
    hasAppFile: false,
    navigation: [['/headless', 'Overview']],
    pages: [],
    operations: [],
  },
]

registerAppUI({
  name: 'notes',
  routes: [
    {
      path: '/notes',
      render: () => (
        <>
          <h1>Notes home</h1>
          <Link href="/notes/one">Open note</Link>
        </>
      ),
    },
    { path: '/notes/one', render: () => <h1>Note detail</h1> },
    { path: '/notes/review', render: () => <GateControls run="review" /> },
    { path: '/notes/history', render: () => <h1>Note history</h1> },
  ],
  parentPath: (location) => (location === '/notes/one' ? '/notes' : undefined),
})

const onboardingId = '01995a3c-0000-7000-8000-000000000001'
const identity: Identity = {
  authMode: 'none', account, onboardingConversationId: null, onboardingStepsDone: null, onboardedAt: null,
}
const onboarding: Identity = { ...identity, onboardingConversationId: onboardingId, onboardingStepsDone: 0 }
const teammateOnboarding: Identity = { ...onboarding, account: { ...account, isDefault: false, role: 'member' } }

function setViewport(width: number) {
  const listeners = new Set<() => void>()
  vi.stubGlobal('matchMedia', (query: string) => ({
    get matches() {
      return width >= Number.parseInt(query.slice('(min-width: '.length), 10)
    },
    addEventListener: (_event: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_event: string, listener: () => void) => listeners.delete(listener),
  }))
  return (nextWidth: number) => {
    width = nextWidth
    act(() => listeners.forEach((listener) => listener()))
  }
}

function renderApp(path = '/notes', opened = identity) {
  window.history.replaceState(null, '', path)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(['identity'], opened)
  render(
    <QueryClientProvider client={client}>
      <App account={opened.account} />
    </QueryClientProvider>,
  )
  return client
}

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

let preferences: PersonalSettings

beforeEach(() => {
  preferences = {
    timezone: 'UTC', theme: 'system', notificationChannelId: null, chatSubscription: null,
    dockApps: roster.map(({ name }) => name),
  }
  vi.mocked(api.getPersonalSettings).mockImplementation(async () => preferences)
  vi.mocked(api.updatePersonalSettings).mockImplementation(async (changes) => {
    preferences = { ...preferences, ...changes }
    return preferences
  })
  vi.mocked(api.needsYouItems).mockReset().mockResolvedValue([])
  vi.mocked(api.inboxUpdates).mockReset().mockResolvedValue([])
  vi.mocked(api.inboxDone).mockReset().mockResolvedValue({ items: [], hasMore: false })
  vi.mocked(api.runEvents).mockReset().mockResolvedValue([])
  vi.mocked(api.inboxWaiting).mockReset().mockResolvedValue({ total: 0, byPage: {}, byApp: {} })
  vi.mocked(identityApi.me).mockResolvedValue(identity)
  vi.mocked(api.listApps).mockResolvedValue(roster)
  vi.mocked(api.getAppSettings).mockResolvedValue({ allowedEfforts: [], apps: [], channels: [] })
  setViewport(1280)
})

function openAllApps() {
  fireEvent.click(screen.getByRole('button', { name: 'All apps' }))
  return within(screen.getByRole('dialog', { name: 'All apps' }))
}

function dockLinks() {
  const dock = within(screen.getByRole('navigation', { name: 'Dock' }))
  return dock.getAllByRole('link').map((link) => link.getAttribute('aria-label') ?? link.textContent)
}

async function reloadDock() {
  cleanup()
  renderApp('/')
  const list = openAllApps()
  await list.findByRole('link', { name: /Notes/ })
  return list
}

describe('Inbox', () => {
  const parkedAt = '2026-12-17T16:40:00Z'
  const post = {
    run: 'review', app: 'marketing', askedAt: parkedAt, title: 'Launch video', question: 'Approve the post',
    subjectApp: 'marketing', subjectType: 'post', subjectId: '4', subjectLabel: 'Post', unreadNotification: null, conversationId: null,
    parents: [{ block: 'link' as const, label: 'Posts', page: 'posts', arguments: {}, url: '', subject: null }],
  }
  const approval = {
    ...post, id: '32', question: 'Approve this post?', context: 'The original draft.',
    questions: [], editableTexts: [], artifactId: null, artifactTitle: null,
    isApproval: true, doneAt: '2026-12-17T17:03:00Z', username: account.username,
    action: 'continue', note: null, answers: {}, changedFields: {},
  }
  const failure = {
    run: 'digest', app: null, workflow: 'summarize-mail', title: 'Summarize mail',
    subjectApp: null, subjectType: null, subjectId: null, subjectLabel: null, parents: [], startedBy: 'schedule',
    startedAt: '2026-12-17T08:30:00Z', at: parkedAt, unreadNotification: 'failed',
    failure: 'Gmail refused the sign-in.', reconnect: { slug: 'gmail', title: 'Gmail' },
    phase: null, provider: null, resumesAt: null, canRetry: true,
  }
  const failedPost = {
    ...failure, run: post.run, app: post.app, title: post.title, subjectApp: post.subjectApp, subjectType: post.subjectType,
    subjectId: post.subjectId, subjectLabel: post.subjectLabel, parents: post.parents, workflow: null, reconnect: null, unreadNotification: null,
  }

  beforeEach(() => {
    vi.mocked(api.markNotificationRead).mockClear()
    vi.mocked(api.listApps).mockResolvedValue([{
      ...roster[2]!, name: 'marketing', hasAppFile: true, subjectTypes: ['post'],
      pages: [
        { name: 'posts', label: 'Posts', path: '/marketing/post', parent: '', order: 0, subjectType: '' },
        { name: 'post', label: 'Overview', path: '/marketing/post/{id}', parent: '', order: 1, subjectType: 'post' },
      ],
    }])
    vi.mocked(api.getGate).mockReset().mockImplementation(async (run) => ({
      run, parkedAt, gate: 'ask', artifact: null,
      ask: {
        presentation: 'in_app' as const, label: run === 'review' ? 'Approve this post?' : `Check ${run}?`, approves: 'approval',
        controls: [
          { id: 'continue', label: 'Approve', note_required: false },
          { id: 'request_changes', label: 'Request changes', note_required: true },
          { id: 'stop', label: 'Reject', note_required: false },
        ],
      },
    }))
    vi.mocked(api.answerGate).mockReset().mockImplementation(async (run, { control }) => {
      vi.mocked(api.getGate).mockRejectedValueOnce(new ApiError('Closed', 409, null))
      const message = control === 'request_changes' ? 'Changes requested for **Launch video**.'
        : control === 'stop' ? '**Launch video** rejected.' : '**Launch video** approved.'
      return { run, parkedAt, result: 'answered', message }
    })
  })

  it('opens the saved approval in Done after the person answers in the Inbox', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-12-17T17:04:00Z'))
    vi.mocked(api.needsYouItems).mockResolvedValueOnce([post])
    vi.mocked(api.inboxDone).mockResolvedValue({ items: [approval], hasMore: false })
    renderApp('/')
    fireEvent.click(await screen.findByRole('button', { name: 'Approve' }))
    await screen.findByRole('heading', { name: 'Nothing needs you' })
    fireEvent.click(screen.getByRole('tab', { name: 'Done' }))

    const list = within(await screen.findByRole('tabpanel'))
    const item = list.getAllByRole('button')[0]!
    expect(item.getAttribute('aria-pressed')).toBe('true')
    expect(within(item).getByText('You approved the Post')).toBeTruthy()
    expect(within(item).getByText('17:03')).toHaveProperty('dateTime', approval.doneAt)
    const card = within(screen.getByRole('heading', { name: 'Approve this post?' }).closest('section')!)
    expect(card.getByText('The original draft.')).toBeTruthy()
    expect(card.getByText('Asked today at 16:40')).toBeTruthy()
    expect(card.getByText('Approved')).toBeTruthy()
    expect(card.getByText('You approved it today at 17:03.')).toBeTruthy()
    expect(card.queryByRole('button')).toBeNull()
    expect(screen.getByRole('link', { name: 'Open the Post' }).getAttribute('href')).toBe('/marketing/post/4?run=review')
  })

  it('keeps the author and note of each answer when loading older items', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-12-18T10:00:00Z'))
    const coworker = { ...approval, username: 'lee@example.com' }
    const changes = {
      ...approval, id: '31', action: 'request_changes', isApproval: false,
      question: null, artifactId: 'draft', artifactTitle: 'Implementation plan',
      doneAt: parkedAt, note: 'Use the shorter title.',
    }
    vi.mocked(api.artifact).mockResolvedValueOnce({
      kind: 'markdown', title: 'Implementation plan', content: 'Send a review copy.',
    })
    vi.mocked(api.inboxDone)
      .mockResolvedValueOnce({ items: [coworker], hasMore: true })
      .mockResolvedValue({ items: [
        changes,
        { ...approval, id: '30', action: 'stop' },
        { ...approval, id: '29', username: null },
        {
          id: 'login', reason: 'subscription.login_expiring', loginLabel: 'Anthropic',
          profileId: null, loginExpiresAt: null, askedAt: parkedAt, unreadNotification: null,
          body: 'Your Anthropic login expires on 03 Jan 2027.', username: account.username, doneAt: parkedAt,
        },
      ], hasMore: false })
    renderApp('/')
    fireEvent.click(await screen.findByRole('tab', { name: 'Done' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Load older items' }))
    fireEvent.click(await screen.findByText('You asked for changes to the Implementation plan'))
    expect(api.inboxDone).toHaveBeenLastCalledWith({ id: coworker.id, doneAt: coworker.doneAt })
    expect(screen.getByText('Changes requested')).toBeTruthy()
    expect(screen.getByText('Use the shorter title.')).toBeTruthy()
    expect(await screen.findByText('Send a review copy.')).toBeTruthy()
    expect(screen.getByText('You rejected the Post')).toBeTruthy()
    expect(screen.getByText('The Post was approved')).toBeTruthy()
    fireEvent.click(screen.getByText('lee@example.com approved the Post'))
    expect(screen.getByText(/lee@example.com approved it/)).toBeTruthy()
    fireEvent.click(screen.getByText('You signed in again'))
    expect(screen.getByRole('heading', { name: 'Claude login was about to expire' })).toBeTruthy()
    expect(screen.getByText('Your Anthropic login expires on 03 Jan 2027.')).toBeTruthy()
    expect(screen.getByText(/You signed in again on/)).toHaveProperty('dateTime', parkedAt)
    expect(screen.getByText(/^Sent on/)).toBeTruthy()
  })

  it('says in Done that an approval is not valid when a value changed', async () => {
    vi.mocked(api.inboxDone).mockResolvedValue({ items: [{ ...approval, changedFields: { body: 'Body' } }], hasMore: false })
    renderApp('/')
    fireEvent.click(await screen.findByRole('tab', { name: 'Done' }))

    expect(await screen.findByText('You chose Approve, but Body changed')).toBeTruthy()
    const card = within(screen.getByRole('heading', { name: 'Approve this post?' }).closest('section')!)
    expect(card.queryByText('Approved')).toBeNull()
    expect(card.getByText(/^You chose Approve, but Body changed/)).toBeTruthy()
    expect(card.getByText('Not approved').className).not.toContain('druks-badge--success')
  })

  it('shows a wait for credit with its provider, and no time or action of a failure', async () => {
    const waiting = { ...failedPost, failure: null, phase: 'waiting_for_credit', provider: 'Anthropic', canRetry: false }
    vi.mocked(api.inboxUpdates).mockResolvedValue([waiting])
    renderApp('/')
    fireEvent.click(await screen.findByRole('tab', { name: 'Updates 1' }))
    const list = within(screen.getByRole('tabpanel'))
    fireEvent.click(list.getByText('Waits for credit on the Anthropic API key'))

    expect(await screen.findByRole('heading', { name: 'The workflow waits' })).toBeTruthy()
    expect(screen.getByText(/^The credit of the Anthropic API key is used up\. An admin can add credit at Anthropic, or enter another key/)).toBeTruthy()
    expect(screen.queryByText(/until/)).toBeNull()
    expect(screen.queryByRole('heading', { name: 'The workflow failed' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Start it again' })).toBeNull()
  })

  it('counts Updates separately and opens only the selected notice', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-12-17T17:00:00Z'))
    const waiting = {
      ...failedPost, failure: null, phase: 'waiting_for_quota', provider: 'Anthropic',
      resumesAt: '2026-12-17T19:00:00Z', canRetry: false,
    }
    vi.mocked(api.inboxUpdates).mockResolvedValue([
      waiting, failure, { ...waiting, run: 'weekly', resumesAt: '2026-12-20T19:00:00Z' },
    ])
    renderApp('/')
    const tab = await screen.findByRole('tab', { name: 'Updates 3' })
    expect(screen.getByRole('tab', { name: 'Needs you' })).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Inbox' }).textContent).toBe('Inbox')
    fireEvent.click(tab)
    const list = within(screen.getByRole('tabpanel'))
    expect(list.getByText('Waits for the usage limit of Claude, until 19:00')).toBeTruthy()
    expect(list.getByText('Waits for the usage limit of Claude, until Sun 20 Dec, 19:00')).toBeTruthy()
    await waitFor(() => expect(screen.getByRole('link', { name: 'Open the Post' }).getAttribute('href'))
      .toBe('/marketing/post/4?run=review'))
    expect(list.getByLabelText('Not read')).toBeTruthy()
    expect(api.markNotificationRead).not.toHaveBeenCalled()

    fireEvent.click(list.getByText('Failed. Gmail refused the sign-in.'))
    await waitFor(() => expect(list.queryByLabelText('Not read')).toBeNull())
    expect(vi.mocked(api.markNotificationRead).mock.calls.map(([id]) => id)).toEqual(['failed'])
    expect(screen.getByRole('heading', { name: 'The workflow failed' })).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Open the workflow' }).getAttribute('href')).toBe('/workflows/summarize-mail')
    expect(screen.getByRole('link', { name: 'Sign in to Gmail' }).getAttribute('href'))
      .toBe('/api/oauth/gmail/connect?next=%2Fworkflows%2Fsummarize-mail')
    expect(await screen.findByText('Druks started the workflow on its schedule.')).toBeTruthy()
    vi.mocked(api.retryRun).mockResolvedValue({ run: 'new', message: '**Summarize mail** started again.' })
    vi.mocked(api.inboxUpdates).mockResolvedValue([])
    fireEvent.click(screen.getByRole('button', { name: 'Start it again' }))
    await screen.findByRole('heading', { name: 'No updates' })
    expect(api.retryRun).toHaveBeenCalledWith(failure.run)
  })

  it('lists a workflow that finished for a chat in Updates, with a link to the chat', async () => {
    vi.mocked(api.inboxUpdates).mockResolvedValue([
      { id: 'finished', conversation: 'c7', title: 'Review a push', at: '2026-12-17T16:40:00Z' },
    ])
    renderApp('/')
    fireEvent.click(await screen.findByRole('tab', { name: 'Updates 1' }))
    const list = within(screen.getByRole('tabpanel'))
    expect(list.getByText('Finished. Its result is in the chat.')).toBeTruthy()
    expect(list.getByLabelText('Not read')).toBeTruthy()
    const open = await screen.findByRole('link', { name: 'Open the chat' })
    expect(open.getAttribute('href')).toBe('/chat/c7')
    expect(api.markNotificationRead).not.toHaveBeenCalled()
  })

  it('shows the events of a failed row and refreshes Updates after Start it again', async () => {
    vi.mocked(api.inboxUpdates).mockResolvedValueOnce([failedPost])
    vi.mocked(api.runEvents).mockResolvedValue([
      { id: 'event:2', seq: 2, at: parkedAt, topic: 'workflow.failed', payload: { failure: failure.failure } },
      { id: 'event:1', seq: 1, at: failure.startedAt, topic: 'workflow.scheduled', payload: { kind: 'publish' } },
    ])
    vi.mocked(api.retryRun).mockResolvedValue({ run: 'new', message: '**Publish** started again.' })
    renderApp('/')
    fireEvent.click(await screen.findByRole('tab', { name: 'Updates 1' }))
    await screen.findByText('Publish queued')
    expect(api.runEvents).toHaveBeenCalledWith(post.run)
    const events = screen.getByRole('heading', { name: 'What happened' }).closest('section')!
    expect(within(events).getAllByRole('listitem')[0]!.textContent).toContain(failure.failure)
    fireEvent.click(screen.getByRole('button', { name: 'Start it again' }))
    await screen.findByRole('heading', { name: 'No updates' })
    expect(api.retryRun).toHaveBeenCalledWith(post.run)
    expect(screen.getByRole('tab', { name: 'Updates' })).toBeTruthy()
  })

  it('says how to install a file that Druks refused, and opens no page for it', async () => {
    vi.mocked(api.inboxUpdates).mockResolvedValue([
      { file: 'rotate.yaml', kind: null, at: parkedAt, title: 'Rotate', problems: ['steps: Field required'] },
    ])
    renderApp('/')
    fireEvent.click(await screen.findByRole('tab', { name: 'Updates 1' }))
    expect(screen.getByText('Not installed. rotate.yaml has 1 problem.')).toBeTruthy()
    const file = screen.getByRole('heading', { name: 'Druks refused the file' }).closest('section')!
    expect(file.textContent).toContain('Correct rotate.yaml, then install it with druks apps install.')
    expect(within(file).getByRole('listitem').textContent).toBe('steps: Field required')
    expect(screen.queryByRole('link', { name: /rotate\.yaml|Open the file/ })).toBeNull()
  })

  it('opens the files and Skills from their cards without a notice', async () => {
    vi.mocked(api.inboxUpdates).mockResolvedValue([
      { file: 'rotate.yaml', kind: 'Workflow', at: parkedAt, title: 'Rotate keys', problems: ['Missing name.', 'Missing steps.'] },
      { file: 'incident.yaml', kind: 'Watcher', at: parkedAt, title: 'Incidents', problems: [] },
      {
        file: 'reviewer.md', kind: 'Agent', at: parkedAt, title: 'Reviewer',
        problems: ["The channel 'phone' needs a number. An admin selects it on the Channels tab of the agent."],
      },
      { collection: 'shared', at: parkedAt, title: 'Shared', syncFailure: 'Offline.' },
    ])
    renderApp('/')
    fireEvent.click(await screen.findByRole('tab', { name: 'Updates 4' }))
    expect(screen.getByText('Not valid. rotate.yaml has 2 problems.')).toBeTruthy()
    const file = screen.getByRole('heading', { name: 'The file is not valid' }).closest('section')!
    expect(within(file).getAllByRole('listitem').map(item => item.textContent)).toEqual(['Missing name.', 'Missing steps.'])
    expect(screen.getByRole('link', { name: 'Open the file' }).getAttribute('href')).toBe('/workflows/edit?file=rotate.yaml')
    fireEvent.click(screen.getByText('Does not run. Nothing takes its event.'))
    expect(screen.getByRole('link', { name: 'Open the file' }).getAttribute('href')).toBe('/workflows/edit?file=incident.yaml')
    fireEvent.click(screen.getByText('reviewer.md has 1 problem.'))
    expect(screen.getByRole('heading', { name: 'Check the agent or its file' })).toBeTruthy()
    expect(screen.getByText(/The channel 'phone' needs a number/)).toBeTruthy()
    const path = within(screen.getByRole('navigation', { name: 'Breadcrumb' }))
    expect(path.getByRole('link', { name: 'Agents' }).getAttribute('href')).toBe('/agents')
    expect(path.getByText('reviewer.md')).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'Open the file' })).toBeNull()
    fireEvent.click(screen.getByText('Did not sync. Offline.'))
    expect(screen.getByText('Druks could not sync Shared, so its skills stay as they were. Offline.')).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Open Skills' }).getAttribute('href')).toBe('/settings/skills')
    expect(api.markNotificationRead).not.toHaveBeenCalled()
  })

  it('shows a proposed lesson and removes it from both counts after acceptance', async () => {
    const lesson = {
      id: 'notes', agentId: 'release', agentName: 'Release manager', text: 'Write the release notes.',
      correctedBy: 'Ana', askedAt: parkedAt, isFlagged: false, replaces: [],
    }
    vi.mocked(api.needsYouItems).mockResolvedValueOnce([lesson])
    vi.mocked(api.inboxWaiting).mockResolvedValueOnce({ total: 1, byPage: {}, byApp: {} })
    vi.mocked(api.changeLesson).mockResolvedValueOnce(undefined)
    renderApp('/')
    await screen.findByRole('heading', { name: lesson.agentName })
    expect(screen.getByText(lesson.text)).toBeTruthy()
    expect(screen.getByText('Corrected by Ana')).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Open on the agent page' }).getAttribute('href')).toBe('/agents/release?lesson=notes')
    expect(await screen.findByRole('link', { name: 'Inbox, 1 waiting on you' })).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: 'Accept' }))

    await screen.findByRole('heading', { name: 'Nothing needs you' })
    expect(api.changeLesson).toHaveBeenCalledWith('release', 'notes', 'accept')
    expect(screen.getByRole('tab', { name: 'Needs you' })).toBeTruthy()
    expect(await screen.findByRole('link', { name: 'Inbox' })).toBeTruthy()
  })

  it.each([
    { isFlagged: true, replaces: [] },
    { isFlagged: false, replaces: ['old'] },
  ])('has no Accept for a lesson that only the agent page shows in full: %o', async (lesson) => {
    vi.mocked(api.needsYouItems).mockResolvedValue([{
      id: 'tag', agentId: 'release', agentName: 'Release manager', text: 'Tag the release.',
      correctedBy: 'Sam', askedAt: parkedAt, ...lesson,
    }])
    renderApp('/')
    await screen.findByRole('button', { name: 'Decline' })
    expect(screen.queryByRole('button', { name: 'Accept' })).toBeNull()
  })

  it('shows the refusal on a lesson that another person accepted first', async () => {
    const lesson = {
      id: 'tag', agentId: 'release', agentName: 'Release manager', text: 'Tag the release.',
      correctedBy: 'Sam', askedAt: parkedAt, isFlagged: false, replaces: [],
    }
    const refusal = 'The lesson is accepted already. Only a proposal is accepted or declined.'
    vi.mocked(api.needsYouItems).mockResolvedValue([lesson])
    vi.mocked(api.changeLesson).mockRejectedValueOnce(new Error(refusal))
    renderApp('/')
    fireEvent.click(await screen.findByRole('button', { name: 'Decline' }))
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', refusal)
    expect(api.changeLesson).toHaveBeenCalledWith('release', 'tag', 'decline')
    expect(screen.getByText(lesson.text)).toBeTruthy()
  })

  it('answers the selected question of six and opens its successor on the same row', async () => {
    const first = { ...post, run: 'cover', question: 'Check the cover' }
    const rest = ['text', 'sound', 'link', 'date'].map((run) => ({ ...post, run, question: `Check the ${run}` }))
    vi.mocked(api.needsYouItems).mockResolvedValueOnce([first, post, ...rest]).mockResolvedValue([first, ...rest])
    vi.mocked(api.inboxWaiting)
      .mockResolvedValueOnce({ total: 6, byPage: {}, byApp: { marketing: 1 } })
      .mockResolvedValue({ total: 5, byPage: {}, byApp: { marketing: 1 } })
    renderApp('/')
    await screen.findByRole('heading', { name: 'Check cover?' })
    const list = within(screen.getByRole('tabpanel'))
    expect(list.getAllByRole('button')).toHaveLength(6)
    expect(screen.getByRole('tab', { name: 'Needs you 6' })).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Inbox, 6 waiting on you' })).toBeTruthy()
    fireEvent.click(list.getByText('Approve the post'))
    await screen.findByRole('heading', { name: 'Approve this post?' })
    const path = within(screen.getByRole('navigation', { name: 'Breadcrumb' }))
    expect(path.getAllByRole('link').map((link) => link.textContent)).toEqual(['Marketing', 'Posts', 'Launch video'])
    expect(screen.getByRole('link', { name: 'Open the Post' }).getAttribute('href'))
      .toBe(`/marketing/post/4?run=review&parkedAt=${encodeURIComponent(parkedAt)}`)

    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))

    await screen.findByRole('heading', { name: 'Check text?' })
    expect(api.answerGate).toHaveBeenCalledWith('review', { parkedAt, control: 'continue', answers: {}, note: '' })
    expect(screen.getByRole('status').textContent).toBe('Launch video approved. Another question is below.')
    expect(list.queryByText('Approve the post')).toBeNull()
    expect(screen.getByRole('tab', { name: 'Needs you 5' })).toBeTruthy()
    expect(await screen.findByRole('link', { name: 'Inbox, 5 waiting on you' })).toBeTruthy()
    expect(window.location.pathname).toBe('/')
  })

  it('keeps the open question and its draft when it leaves the list without an answer from the person', async () => {
    vi.mocked(api.needsYouItems).mockResolvedValue([post, { ...post, run: 'text', question: 'Check the text' }])
    const client = renderApp('/')
    fireEvent.click(await screen.findByRole('button', { name: 'Request changes' }))
    fireEvent.change(screen.getByRole('textbox', { name: 'What must change?' }), { target: { value: 'Use the new title.' } })

    vi.mocked(api.needsYouItems).mockResolvedValue([{ ...post, run: 'text', question: 'Check the text' }])
    await act(async () => { await client.invalidateQueries({ queryKey: ['inbox'] }) })

    expect(await screen.findByText('This question no longer waits for an answer.')).toBeTruthy()
    expect(screen.getByRole('heading', { name: 'Approve this post?' })).toBeTruthy()
    expect(screen.getByRole('textbox', { name: 'What must change?' })).toHaveProperty('value', 'Use the new title.')
    fireEvent.click(screen.getByText('Check the text'))
    await screen.findByRole('heading', { name: 'Check text?' })
    expect(screen.queryByText('This question no longer waits for an answer.')).toBeNull()
  })

  it('marks just the open question as read and leaves questions without a notice unmarked', async () => {
    vi.mocked(api.needsYouItems).mockResolvedValue([
      { ...post, run: 'cover', question: 'Check the cover', unreadNotification: 'cover-notice' },
      { ...post, unreadNotification: 'post-notice' },
      { ...post, run: 'text', question: 'Check the text' },
    ])
    renderApp('/')
    await screen.findByRole('heading', { name: 'Check cover?' })
    await waitFor(() => expect(screen.getAllByLabelText('Not read')).toHaveLength(1))
    expect(vi.mocked(api.markNotificationRead).mock.calls.map(([id]) => id)).toEqual(['cover-notice'])

    fireEvent.click(screen.getByText('Approve the post'))
    await waitFor(() => expect(screen.queryByLabelText('Not read')).toBeNull())
    expect(vi.mocked(api.markNotificationRead).mock.calls.map(([id]) => id)).toEqual(['cover-notice', 'post-notice'])
  })

  it('keeps the login warning and both counts after a read, until the login connects', async () => {
    const warning = {
      id: 'login', reason: 'subscription.login_expiring' as const, loginLabel: 'Anthropic',
      loginExpiresAt: '2027-01-03T08:00:00Z', profileId: null, askedAt: '2026-12-31T08:00:00Z',
      unreadNotification: 'login',
      body: 'Your Anthropic login expires on 03 Jan 2027 at 08:00 UTC. Reconnect it in Settings → Providers before then.',
    }
    vi.mocked(api.needsYouItems).mockResolvedValue([post, warning])
    vi.mocked(api.inboxWaiting).mockResolvedValue({ total: 2, byPage: {}, byApp: { marketing: 1 } })
    const client = renderApp('/')
    const list = within(await screen.findByRole('tabpanel'))
    const item = within(list.getByRole('button', { name: /Claude login expires on 3 Jan/ }))
    expect(item.getByText('Druks')).toBeTruthy()
    expect(item.getByLabelText('Not read')).toBeTruthy()

    fireEvent.click(item.getByText('Sign in again'))

    await waitFor(() => expect(item.queryByLabelText('Not read')).toBeNull())
    expect(screen.getByRole('heading', { name: 'Sign in to Claude again' })).toBeTruthy()
    expect(screen.getByText(warning.body)).toBeTruthy()
    const path = within(screen.getByRole('navigation', { name: 'Breadcrumb' }))
    expect(path.getAllByRole('link').map((link) => link.textContent)).toEqual(['Settings', 'Providers'])
    fireEvent.click(screen.getByRole('link', { name: 'Open Providers' }))
    expect(window.location.pathname).toBe('/settings/providers')
    fireEvent.click(screen.getByRole('link', { name: 'Inbox, 2 waiting on you' }))
    expect(screen.getByRole('tab', { name: 'Needs you 2' })).toBeTruthy()
    expect(screen.queryByLabelText('Not read')).toBeNull()

    fireEvent.click(screen.getByRole('link', { name: 'Open Providers' }))
    vi.mocked(api.needsYouItems).mockResolvedValue([{ ...post, unreadNotification: 'next' }])
    vi.mocked(api.inboxWaiting).mockResolvedValue({ total: 1, byPage: {}, byApp: { marketing: 1 } })
    await act(async () => { await client.invalidateQueries({ queryKey: ['inbox'] }) })
    const inbox = await screen.findByRole('link', { name: 'Inbox, 1 waiting on you' })
    expect(vi.mocked(api.markNotificationRead).mock.calls.map(([id]) => id)).toEqual(['login'])
    fireEvent.click(inbox)
    expect(await screen.findByRole('tab', { name: 'Needs you 1' })).toBeTruthy()
    expect(screen.queryByText('Claude login expires on 3 Jan')).toBeNull()
  })

  it('links each signed-out login to its own page', async () => {
    vi.mocked(api.needsYouItems).mockResolvedValue([
      {
        id: 'plan', reason: 'subscription.disconnected', loginLabel: 'OpenAI', loginExpiresAt: null,
        profileId: null, askedAt: parkedAt, unreadNotification: null, body: 'Your subscription is disconnected.',
      },
      {
        id: 'service', reason: 'service.signed_out', loginLabel: 'Acme',
        profileId: null, askedAt: parkedAt, unreadNotification: null, loginExpiresAt: null, body: 'Acme signed out.',
      },
      {
        id: 'profile', reason: 'browser.shared_profile_signed_out', loginLabel: 'atlas.example',
        profileId: 'atlas', loginExpiresAt: null, askedAt: parkedAt, unreadNotification: null,
        body: 'An agent found the shared browser profile for atlas.example signed out. Log in to it again.',
      },
    ])
    renderApp('/')
    await screen.findByRole('heading', { name: 'Reconnect your ChatGPT subscription' })
    expect(screen.getByRole('link', { name: 'Open Providers' }).getAttribute('href')).toBe('/settings/providers')
    fireEvent.click(screen.getByText('Sign in again'))
    expect(screen.getByRole('link', { name: 'Open sign-in window' }).getAttribute('href'))
      .toBe('/browsers/profiles/atlas/login')
    fireEvent.click(screen.getByText('Reconnect the account'))
    expect(screen.getByRole('link', { name: 'Open Connections' }).getAttribute('href'))
      .toBe('/settings/connections')
  })

  it.each([
    ['Request changes', 'request_changes', 'Use the new title.', 'Changes requested for Launch video.'],
    ['Reject', 'stop', '', 'Launch video rejected.'],
  ])('sends %s from the question card', async (action, control, note, message) => {
    vi.mocked(api.needsYouItems).mockResolvedValueOnce([post])
    renderApp('/')
    fireEvent.click(await screen.findByRole('button', { name: action }))
    if (note) {
      fireEvent.change(screen.getByRole('textbox', { name: 'What must change?' }), { target: { value: note } })
      fireEvent.click(screen.getByRole('button', { name: 'Send request' }))
    }

    await screen.findByRole('heading', { name: 'Nothing needs you' })
    expect(api.answerGate).toHaveBeenCalledWith(post.run, { parkedAt, control, answers: {}, note })
    expect(screen.getByRole('status').textContent).toBe(message)
  })

  it('opens the chat of a workflow question beside its row, and offers none for a question with no chat', async () => {
    vi.mocked(api.needsYouItems).mockResolvedValue([
      { ...post, conversationId: 'chat-one' },
      { ...post, run: 'text', question: 'Check the text' },
    ])
    renderApp('/')
    await screen.findByRole('heading', { name: 'Approve this post?' })
    expect(screen.getByRole('link', { name: 'Open the chat' }).getAttribute('href')).toBe('/chat/chat-one')
    expect(screen.getByRole('link', { name: 'Open the Post' }).getAttribute('href'))
      .toBe(`/marketing/post/4?run=review&parkedAt=${encodeURIComponent(parkedAt)}`)
    expect(screen.getByRole('button', { name: 'Approve' })).toBeTruthy()
    fireEvent.click(within(screen.getByRole('tabpanel')).getByText('Check the text'))
    await screen.findByRole('heading', { name: 'Check text?' })
    expect(screen.getByRole('link', { name: 'Open the Post' })).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'Open the chat' })).toBeNull()
  })

  it('opens the chat of the question and reads the list again on return', async () => {
    vi.mocked(api.needsYouItems).mockResolvedValueOnce([{
      id: 'message', conversation: 'chat-one', title: 'Which repository?', askedAt: parkedAt,
    }])
    renderApp('/')
    const list = within(await screen.findByRole('tabpanel'))
    fireEvent.click(list.getByText('Which repository?'))
    await screen.findByRole('heading', { name: 'Conversation chat-one' })
    fireEvent.click(screen.getByRole('link', { name: 'Inbox' }))
    await screen.findByRole('heading', { name: 'Nothing needs you' })
    expect(screen.queryByText('Which repository?')).toBeNull()
  })

  it('shows the time today, Yesterday and the day for older questions', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-12-19T18:00:00Z'))
    vi.mocked(api.needsYouItems).mockResolvedValue([
      { ...post, run: 'today', askedAt: '2026-12-19T17:31:00Z', app: null,
        subjectApp: null, subjectType: null, subjectId: null, subjectLabel: null, parents: [] },
      { ...post, run: 'yesterday', askedAt: '2026-12-18T07:15:00Z' },
      post,
    ])
    setViewport(390)
    renderApp('/')
    const list = await screen.findByRole('tabpanel')
    expect(within(list).getByText('Workflow')).toBeTruthy()
    expect(Array.from(list.querySelectorAll('time'), (time) => time.textContent))
      .toEqual(['17:31', 'Yesterday', 'Thu 17 Dec'])
  })

  it('shows only the list or the selected card on a narrow screen', async () => {
    setViewport(390)
    vi.mocked(api.needsYouItems).mockResolvedValue([post])
    renderApp('/')
    fireEvent.click(await screen.findByText('Launch video'))
    await screen.findByRole('heading', { name: 'Approve this post?' })
    expect(screen.queryByRole('tabpanel')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Back to the list' }))
    expect(screen.getByRole('tabpanel')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull()
  })
})

describe('personal dock', () => {
  const sevenApps = [
    ...roster,
    ...['reports', 'orders', 'sales', 'tasks'].map((name) => ({ ...roster[2]!, name, navigation: [] })),
  ]

  it('waits for the account order before it shows app tiles', async () => {
    let finish!: (settings: PersonalSettings) => void
    vi.mocked(api.getPersonalSettings).mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    renderApp()
    await screen.findByRole('heading', { name: 'Notes home' })
    expect(dockLinks()).toEqual(['Inbox', 'Chat', 'Activity', 'Studio', settingsLink])
    await act(async () => finish({ ...preferences, dockApps: ['external', 'notes'] }))
    await waitFor(() => expect(dockLinks()).toEqual(['Inbox', 'Chat', 'Activity', 'Studio', 'External', 'Notes', settingsLink]))
  })

  it('starts with one line and puts the first pin from All apps between two lines', async () => {
    preferences.dockApps = null
    renderApp('/')
    const dock = screen.getByRole('navigation', { name: 'Dock' })
    const list = openAllApps()
    const pin = await list.findByRole('button', { name: 'Keep Notes in the dock', pressed: false })
    expect(dockLinks()).toEqual(['Inbox', 'Chat', 'Activity', 'Studio', settingsLink])
    expect(within(dock).getAllByRole('separator')).toHaveLength(1)

    fireEvent.click(pin)
    await within(dock).findByRole('link', { name: 'Notes' })
    const tiles = dock.querySelectorAll('hr, .nv-apps a')
    expect(Array.from(tiles, (tile) => tile.tagName === 'HR' ? '|' : tile.textContent)).toEqual(['|', 'Notes', '|'])
  })

  it('lets a member unpin an app from its column', async () => {
    renderApp('/notes', { ...identity, account: { ...account, role: 'member' } })
    const column = within(await screen.findByRole('navigation', { name: 'Notes pages' }))
    fireEvent.click(await column.findByRole('button', { name: 'Keep Notes in the dock', pressed: true }))
    await column.findByRole('button', { name: 'Keep Notes in the dock', pressed: false })
  })

  it('shows an open app below five pins and disables its pin beside the title', async () => {
    vi.mocked(api.listApps).mockResolvedValue(sevenApps)
    preferences.dockApps = ['external', 'headless', 'sales', 'orders', 'tasks']
    renderApp('/notes')
    const pin = await screen.findByRole('button', { name: 'Keep Notes in the dock', pressed: false })
    expect(pin.getAttribute('aria-disabled')).toBe('true')
    expect(pin.title).toBe('The dock holds five apps. Remove one first.')
    expect(dockLinks()).toEqual([
      'Inbox', 'Chat', 'Activity', 'Studio', 'External', 'Headless', 'Sales', 'Orders', 'Tasks', 'Notes', settingsLink,
    ])
    fireEvent.click(screen.getByRole('link', { name: 'Headless' }))
    expect(dockLinks()).not.toContain('Notes')
  })

  it('shows the first five available pins and gives the place of a removed one to the next pin', async () => {
    vi.mocked(api.listApps).mockResolvedValue(sevenApps)
    preferences.dockApps = ['sales', 'notes', 'orders', 'tasks', 'headless', 'reports', 'external']
    const save = vi.mocked(api.updatePersonalSettings).mockClear()
    renderApp('/')
    const list = openAllApps()
    const others = within(await list.findByRole('region', { name: 'Other apps' }))
    expect(dockLinks()).toEqual([
      'Inbox', 'Chat', 'Activity', 'Studio', 'Sales', 'Notes', 'Orders', 'Tasks', 'Headless', settingsLink,
    ])
    expect(others.getAllByRole('link').map((link) => link.getAttribute('href'))).toEqual(['/external', '/reports'])
    const pin = others.getByRole('button', { name: 'Keep Reports in the dock' })
    expect(pin.getAttribute('aria-disabled')).toBe('true')
    expect(pin.title).toBe('The dock holds five apps. Remove one first.')
    fireEvent.click(pin)

    fireEvent.click(list.getByRole('button', { name: 'Keep Notes in the dock', pressed: true }))
    await list.findByRole('button', { name: 'Keep Notes in the dock', pressed: false })
    expect(save).toHaveBeenCalledTimes(1)
    expect(preferences.dockApps).toEqual(['sales', 'orders', 'tasks', 'headless', 'reports', 'external'])

    await reloadDock()
    expect(dockLinks()).toEqual([
      'Inbox', 'Chat', 'Activity', 'Studio', 'Sales', 'Orders', 'Tasks', 'Headless', 'Reports', settingsLink,
    ])
  })

  it('adds an app at the end from the line above its title', async () => {
    preferences.dockApps = ['headless', 'notes']
    vi.mocked(api.getAppSettings).mockResolvedValueOnce({
      allowedEfforts: [], channels: [],
      apps: [{ ...roster[1]!, bot: null, botAccess: null, instructions: [], workflows: [], settings: [] }],
    })
    renderApp('/external')
    const path = within(await screen.findByRole('navigation', { name: 'App path' }))
    const pin = await path.findByRole('button', { pressed: false })
    expect(pin.textContent).toBe('Keep in dock')
    const gear = await path.findByRole('link', { name: 'External app settings' })
    expect(pin.nextElementSibling).toBe(gear)
    fireEvent.click(pin)
    await path.findByRole('button', { pressed: true })

    await reloadDock()
    expect(dockLinks()).toEqual(['Inbox', 'Chat', 'Activity', 'Studio', 'Headless', 'Notes', 'External', settingsLink])
  })

  it('saves the full order when the first change is a drag', async () => {
    renderApp('/')
    const list = openAllApps()
    const group = within(await list.findByRole('region', { name: 'In your dock' }))
    const source = group.getByText('Headless').closest('[draggable="true"]')!
    const target = group.getByText('Notes')
    const data = new Map<string, string>()
    const dataTransfer = { setData: data.set.bind(data), getData: data.get.bind(data) }
    fireEvent.dragStart(source, { dataTransfer })
    fireEvent.dragOver(target, { dataTransfer })
    fireEvent.drop(target, { dataTransfer })
    await waitFor(() => expect(group.getAllByRole('link')[0]?.getAttribute('href')).toBe('/headless'))

    await reloadDock()
    expect(dockLinks()).toEqual(['Inbox', 'Chat', 'Activity', 'Studio', 'Headless', 'Notes', 'External', settingsLink])
  })

  it.each([
    ['Move External up', ['External', 'Notes', 'Headless']],
    ['Move External down', ['Notes', 'Headless', 'External']],
  ] as const)('saves the full order with %s', async (name, order) => {
    renderApp('/')
    const list = openAllApps()
    fireEvent.click(await list.findByRole('button', { name }))
    await waitFor(() => expect(dockLinks()).toEqual(['Inbox', 'Chat', 'Activity', 'Studio', ...order, settingsLink]))

    await reloadDock()
    expect(dockLinks()).toEqual(['Inbox', 'Chat', 'Activity', 'Studio', ...order, settingsLink])
  })

  it('keeps the dock empty after removal of the last pin in All apps', async () => {
    preferences.dockApps = ['external']
    renderApp('/')
    const list = openAllApps()
    fireEvent.click(await list.findByRole('button', { name: 'Keep External in the dock', pressed: true }))
    await list.findByRole('button', { name: 'Keep External in the dock', pressed: false })

    const reloaded = await reloadDock()
    expect(dockLinks()).toEqual(['Inbox', 'Chat', 'Activity', 'Studio', settingsLink])
    const others = within(reloaded.getByRole('region', { name: 'Other apps' }))
    expect(others.getAllByRole('link').map((link) => link.getAttribute('href'))).toEqual([
      '/external', '/headless', '/notes',
    ])
  })

  it('keeps an unavailable app when a person with four visible pins adds a fifth', async () => {
    vi.mocked(api.listApps).mockResolvedValue(sevenApps)
    preferences.dockApps = ['absent', 'headless', 'orders', 'notes', 'tasks']
    renderApp('/sales')
    const list = openAllApps()
    fireEvent.click(await list.findByRole('button', { name: 'Keep Sales in the dock', pressed: false }))
    await list.findByRole('button', { name: 'Keep Sales in the dock', pressed: true })
    expect(preferences.dockApps).toEqual(['absent', 'headless', 'orders', 'notes', 'tasks', 'sales'])
  })

  it('keeps the other pins, and the app that is not available in its place, when adding a search result', async () => {
    preferences.dockApps = ['absent', 'headless']
    renderApp('/')
    const list = openAllApps()
    await list.findByRole('region', { name: 'Other apps' })
    fireEvent.change(list.getByRole('searchbox'), { target: { value: 'Notes' } })
    fireEvent.click(list.getByRole('button', { name: 'Keep Notes in the dock', pressed: false }))
    await list.findByRole('button', { name: 'Keep Notes in the dock', pressed: true })
    expect(preferences.dockApps).toEqual(['absent', 'headless', 'notes'])
  })

  it('shows no pins when the read of the personal settings fails', async () => {
    vi.mocked(api.getPersonalSettings).mockRejectedValueOnce(new Error('Offline'))
    renderApp('/')
    const list = openAllApps()
    await list.findByRole('alert')
    expect(dockLinks()).toEqual(['Inbox', 'Chat', 'Activity', 'Studio', settingsLink])
  })

  it('keeps the focus on a move button at an end of the dock and moves nothing', async () => {
    renderApp('/')
    const list = openAllApps()
    const up = await list.findByRole('button', { name: 'Move Notes up' })
    const down = list.getByRole('button', { name: 'Move Headless down' })
    expect(up.getAttribute('aria-disabled')).toBe('true')
    expect(down.getAttribute('aria-disabled')).toBe('true')
    const save = vi.mocked(api.updatePersonalSettings).mockClear()
    act(() => up.focus())
    fireEvent.click(up)
    fireEvent.click(down)
    expect(document.activeElement).toBe(up)
    expect(save).not.toHaveBeenCalled()

    fireEvent.click(list.getByRole('button', { name: 'Move Notes down' }))
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
  })

  it('blocks pin and move actions while the dock saves', async () => {
    let finish!: (settings: PersonalSettings) => void
    const save = vi.mocked(api.updatePersonalSettings).mockClear()
    save.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    renderApp('/')
    const list = openAllApps()
    const pin = await list.findByRole('button', { name: 'Keep External in the dock' })
    const move = list.getByRole('button', { name: 'Move External up' })
    fireEvent.click(move)
    await waitFor(() => expect(pin.getAttribute('aria-disabled')).toBe('true'))
    expect(move.getAttribute('aria-disabled')).toBe('true')
    fireEvent.click(pin)
    fireEvent.click(move)
    await act(async () => finish({ ...preferences, dockApps: ['external', 'notes', 'headless'] }))
    await waitFor(() => expect(pin.hasAttribute('aria-disabled')).toBe(false))
    expect(save).toHaveBeenCalledTimes(1)
  })

  it('shows a failed move only in All apps until the next save succeeds', async () => {
    vi.mocked(api.updatePersonalSettings).mockRejectedValueOnce(new Error('Offline'))
    renderApp('/external')
    const list = openAllApps()
    const move = await list.findByRole('button', { name: 'Move Notes down' })
    fireEvent.click(move)
    const bar = await list.findByRole('alert')
    expect(bar.textContent).toBe('Could not save your dock. Try again.')
    expect(screen.getAllByRole('alert', { hidden: true })).toEqual([bar])
    expect(within(bar).getByRole('button', { name: 'Close the message' })).toBeTruthy()
    expect(dockLinks()).toEqual(['Inbox', 'Chat', 'Activity', 'Studio', 'Notes', 'External', 'Headless', settingsLink])

    await waitFor(() => expect(move.hasAttribute('aria-disabled')).toBe(false))
    fireEvent.click(move)
    await waitFor(() => expect(dockLinks()).toEqual(['Inbox', 'Chat', 'Activity', 'Studio', 'External', 'Notes', 'Headless', settingsLink]))
    expect(list.queryByRole('alert')).toBeNull()
  })

  it('keeps the message of another action when the dock saves', async () => {
    renderApp('/external')
    fireEvent.click(await screen.findByRole('button', { name: 'Save' }))
    expect(screen.getByText('Saved.')).toBeTruthy()
    const list = openAllApps()
    fireEvent.click(await list.findByRole('button', { name: 'Move Notes down' }))

    await waitFor(() => expect(dockLinks()).toEqual(['Inbox', 'Chat', 'Activity', 'Studio', 'External', 'Notes', 'Headless', settingsLink]))
    expect(screen.getByText('Saved.')).toBeTruthy()
  })

  it('shows a failed pin above the app path until the next save succeeds', async () => {
    setViewport(375)
    preferences.dockApps = []
    vi.mocked(api.updatePersonalSettings).mockRejectedValueOnce(new Error('Offline'))
    renderApp('/external')
    const path = await screen.findByRole('navigation', { name: 'App path' })
    const pin = await within(path).findByRole('button', { name: 'Keep External in the dock', pressed: false })
    fireEvent.click(pin)
    const bar = await screen.findByRole('alert')
    expect(bar.textContent).toBe('Could not save your dock. Try again.')
    expect(bar.nextElementSibling).toBe(path)

    await waitFor(() => expect(pin.hasAttribute('aria-disabled')).toBe(false))
    fireEvent.click(pin)
    await within(path).findByRole('button', { pressed: true })
    expect(screen.queryByRole('alert')).toBeNull()
  })
})

describe('command center navigation', () => {
  it('labels the pinned and temporary tiles with their own waiting counts', async () => {
    preferences.dockApps = ['external']
    vi.mocked(api.inboxWaiting).mockResolvedValue({
      total: 7, byApp: { notes: 5, external: 2 }, byPage: { '/notes/history': 5 },
    })
    renderApp('/notes')
    const dock = within(screen.getByRole('navigation', { name: 'Dock' }))

    expect(await dock.findByRole('link', { name: 'Notes, 5 waiting on you' })).toBeTruthy()
    expect(dock.getByRole('link', { name: 'External, 2 waiting on you' })).toBeTruthy()
  })

  it('shows each nonzero page count from the dock request in the app column', async () => {
    vi.mocked(api.inboxWaiting).mockResolvedValue({
      total: 3, byApp: { notes: 2, external: 1 }, byPage: { '/notes/history': 2 },
    })
    renderApp('/notes')
    const pages = within(await screen.findByRole('navigation', { name: 'Notes pages' }))

    expect(await pages.findByRole('link', { name: 'History, 2 waiting on you' })).toBeTruthy()
    expect(pages.getByRole('link', { name: 'Overview' }).textContent).toBe('Overview')
    expect(api.inboxWaiting).toHaveBeenCalledTimes(1)
  })

  it('shows the count for the app home path on Overview', async () => {
    vi.mocked(api.inboxWaiting).mockResolvedValue({
      total: 3, byApp: { notes: 3 }, byPage: { '/notes': 1, '/notes/history': 2 },
    })
    renderApp('/notes/history')
    const pages = within(await screen.findByRole('navigation', { name: 'Notes pages' }))

    expect(await pages.findByRole('link', { name: 'Overview, 1 waiting on you' })).toBeTruthy()
  })

  it('increases the Inbox and app counts on the next 30-second poll', async () => {
    vi.useFakeTimers()
    preferences.dockApps = ['notes']
    vi.mocked(api.inboxWaiting)
      .mockResolvedValueOnce({ total: 2, byApp: { notes: 1, external: 1 }, byPage: { '/notes': 1 } })
      .mockResolvedValue({ total: 3, byApp: { notes: 2, external: 1 }, byPage: { '/notes': 2 } })
    await act(async () => { renderApp() })
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    const dock = within(screen.getByRole('navigation', { name: 'Dock' }))
    expect(dock.getByRole('link', { name: 'Inbox, 2 waiting on you' })).toBeTruthy()
    expect(dock.getByRole('link', { name: 'Notes, 1 waiting on you' })).toBeTruthy()

    await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })

    expect(dock.getByRole('link', { name: 'Inbox, 3 waiting on you' })).toBeTruthy()
    expect(dock.getByRole('link', { name: 'Notes, 2 waiting on you' })).toBeTruthy()
  })

  it('removes both counts after the person answers the last request in an app', async () => {
    const parkedAt = '2026-09-01T00:00:00Z'
    vi.mocked(api.inboxWaiting).mockResolvedValueOnce({ total: 1, byApp: { notes: 1 }, byPage: { '/notes': 1 } })
    vi.mocked(api.getGate).mockResolvedValue({
      run: 'review', gate: 'review', parkedAt, artifact: null,
      ask: { presentation: 'in_app', controls: [{ id: 'approve', label: 'Approve', note_required: false }] },
    })
    vi.mocked(api.answerGate).mockImplementation(async () => {
      // The workflow takes the answer, so the next read finds the gate closed.
      vi.mocked(api.getGate).mockRejectedValue(new ApiError('Run review is not parked on a gate.', 409, null))
      return { run: 'review', parkedAt, result: 'answered', message: 'Answer sent for **Notes**.' }
    })
    renderApp('/notes/review')
    const dock = within(screen.getByRole('navigation', { name: 'Dock' }))
    await dock.findByRole('link', { name: 'Inbox, 1 waiting on you' })
    await dock.findByRole('link', { name: 'Notes, 1 waiting on you' })

    fireEvent.click(await screen.findByRole('button', { name: 'Approve' }))

    await dock.findByRole('link', { name: 'Inbox' })
    expect(dock.getByRole('link', { name: 'Notes' })).toBeTruthy()
  })

  it('skips builtins and missing apps before it takes the first five pins', async () => {
    registerAppUI({ name: 'bundled', routes: [] })
    preferences.dockApps = ['core', 'bundled', 'missing', 'external', 'headless', 'notes']
    vi.mocked(api.listApps).mockResolvedValueOnce([
      { ...roster[2]!, name: 'core', builtin: true },
      ...roster.slice().reverse(),
    ])
    renderApp('/')
    const dock = screen.getByRole('navigation', { name: 'Dock' })
    await within(dock).findByRole('link', { name: 'External' })
    expect(dockLinks()).toEqual(['Inbox', 'Chat', 'Activity', 'Studio', 'External', 'Headless', 'Notes', settingsLink])
  })

  it('opens the Inbox from the dock with the count, the mark alone and no column', async () => {
    vi.mocked(api.inboxWaiting).mockResolvedValue({ total: 7, byApp: { notes: 5 }, byPage: { '/notes/history': 5 } })
    renderApp('/events')
    const sidebar = within(screen.getByRole('complementary', { name: 'Druks navigation' }))
    const dock = sidebar.getByRole('navigation', { name: 'Dock' })
    const inbox = await within(dock).findByRole('link', { name: 'Inbox, 7 waiting on you' })
    expect(inbox.querySelector('svg.lucide-inbox')).toBeTruthy()
    fireEvent.click(inbox)

    expect(window.location.pathname).toBe('/')
    expect(screen.getByRole('heading', { name: 'Inbox' })).toBeTruthy()
    expect(within(dock).getByRole('link', { current: 'page' })).toBe(inbox)
    expect(sidebar.getByRole('navigation')).toBe(dock)
    expect(sidebar.getByRole('link', { name: 'Druks home' }).querySelector('.brand-mark')).toBeTruthy()
  })

  it('opens Activity from the dock and keeps its tile marked on Usage', () => {
    renderApp('/workflows')
    const dock = within(screen.getByRole('navigation', { name: 'Dock' }))
    const tile = dock.getByRole('link', { name: 'Activity' })
    expect(tile.querySelector('svg.lucide-activity')?.getAttribute('width')).toBe('18')
    fireEvent.click(tile)

    expect(window.location.pathname).toBe('/events')
    expect(screen.getByRole('heading', { name: 'Activity feed' })).toBeTruthy()
    expect(dock.getByRole('link', { current: 'page' })).toBe(tile)
    const column = within(screen.getByRole('navigation', { name: 'Activity pages' }))
    const activity = column.getByRole('link', { name: 'Activity' })
    const usage = column.getByRole('link', { name: 'Usage' })
    expect(column.getAllByRole('link')).toEqual([activity, usage])
    expect(activity.firstElementChild?.matches('svg.lucide-activity[width="17"]')).toBe(true)
    expect(usage.firstElementChild?.matches('svg.lucide-chart-no-axes-combined[width="17"]')).toBe(true)
    expect(column.getByRole('link', { current: 'page' })).toBe(activity)

    fireEvent.click(usage)
    expect(window.location.pathname).toBe('/usage')
    expect(screen.getByRole('heading', { name: 'Usage report' })).toBeTruthy()
    expect(dock.getByRole('link', { current: 'page' })).toBe(tile)
    expect(column.getByRole('link', { current: 'page' })).toBe(usage)
  })

  it('opens Agents from Studio and shows an icon for each Studio page', async () => {
    renderApp('/')
    const dock = within(screen.getByRole('navigation', { name: 'Dock' }))
    const studio = dock.getByRole('link', { name: 'Studio' })
    expect(studio.querySelector('svg.lucide-pencil-ruler')?.getAttribute('width')).toBe('17')
    fireEvent.click(studio)

    expect(window.location.pathname).toBe('/agents')
    expect(screen.getByRole('heading', { name: 'Agent list' })).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Druks home' }).querySelector('.brand-mark')).toBeNull()
    const column = screen.getByRole('navigation', { name: 'Studio pages' })
    const links = within(column).getAllByRole('link')
    expect(Array.from(column.children)).toEqual(links)
    expect(links.map((link) => link.textContent)).toEqual([
      'Agents', 'Workflows', 'Watchers', 'Map', 'Schedules', 'Browsers',
    ])
    expect(within(column).getByRole('link', { name: 'Map' }).getAttribute('href')).toBe('/map')
    const icons = ['bot', 'workflow', 'radar', 'waypoints', 'calendar-days', 'app-window']
    for (const [index, link] of links.entries()) {
      expect(link.firstElementChild?.matches(`svg.lucide-${icons[index]}[width="17"]`)).toBe(true)
    }

    fireEvent.click(await dock.findByRole('link', { name: 'Notes' }))
    const notesPages = within(await screen.findByRole('navigation', { name: 'Notes pages' }))
    expect(notesPages.getAllByRole('link').some((link) => link.querySelector('svg'))).toBe(false)
  })

  it('hides Watchers and Map from a member in Studio and at their addresses', async () => {
    const member: Identity = { ...identity, account: { ...account, role: 'member' } }
    renderApp('/workflows', member)
    const column = within(screen.getByRole('navigation', { name: 'Studio pages' }))
    expect(column.getAllByRole('link').map((link) => link.textContent)).toEqual([
      'Agents', 'Workflows', 'Schedules', 'Browsers',
    ])
    for (const address of ['/watchers', '/map']) {
      cleanup()
      renderApp(address, member)
      expect(await screen.findByText(/No page matches this address/)).toBeTruthy()
    }
  })

  it('opens Preferences from the last dock tile and marks it in Settings', async () => {
    renderApp()
    const sidebar = screen.getByRole('complementary', { name: 'Druks navigation' })
    await within(sidebar).findByRole('navigation', { name: 'Notes pages' })
    const dock = screen.getByRole('navigation', { name: 'Dock' })
    const tile = within(dock).getByRole('link', { name: settingsLink })
    expect(tile.title).toBe(account.username)
    expect(within(tile).getByText('S')).toBeTruthy()
    expect(within(tile).getByText('sam')).toBeTruthy()
    expect(within(tile).queryByText(/admin/i)).toBeNull()
    expect(tile.querySelector('svg')).toBeNull()
    expect(within(dock).queryByRole('img', { name: account.username })).toBeNull()
    expect(tile.hasAttribute('aria-current')).toBe(false)
    fireEvent.click(tile)

    expect(window.location.pathname).toBe('/settings/personal')
    expect(screen.getByRole('navigation', { name: 'Dock' })).toBe(dock)
    expect(within(dock).getByRole('link', { current: 'page' })).toBe(tile)
    const column = within(sidebar).getByRole('navigation', { name: 'Settings' })
    expect(column.classList.contains('nv-panel')).toBe(true)
    expect(within(sidebar).queryByRole('navigation', { name: 'Notes pages' })).toBeNull()
  })

  it('marks only Studio and the current row as you move between its pages', () => {
    renderApp('/browsers')
    const dock = within(screen.getByRole('navigation', { name: 'Dock' }))
    const column = within(screen.getByRole('navigation', { name: 'Studio pages' }))
    for (const [name, heading] of [
      ['Agents', 'Agent list'],
      ['Workflows', 'Workflow list'],
      ['Watchers', 'Watchers'],
      ['Map', 'Map'],
      ['Schedules', 'Schedule list'],
      ['Browsers', 'Browser list'],
    ]) {
      const link = column.getByRole('link', { name })
      fireEvent.click(link)
      expect(screen.getByRole('heading', { name: heading })).toBeTruthy()
      expect(dock.getByRole('link', { current: 'page' }).textContent).toBe('Studio')
      expect(column.getByRole('link', { current: 'page' })).toBe(link)
    }
  })

  it.each([
    ['/workflows/notify', 'Workflow notify', 'Studio', 'Workflows'],
    ['/agents/42', 'Agent 42', 'Studio', 'Agents'],
    ['/workflows/steps/send', 'Step send', 'Studio', 'Workflows'],
    ['/browsers/recordings/17', 'Recording 17', 'Studio', 'Browsers'],
    ['/runs/123', 'Run 123', 'Activity', 'Activity'],
  ])('marks only the parent tile and row at %s', (path, heading, tile, row) => {
    renderApp(path)
    expect(screen.getByRole('heading', { name: heading })).toBeTruthy()
    const dock = within(screen.getByRole('navigation', { name: 'Dock' }))
    const column = within(screen.getByRole('navigation', { name: `${tile} pages` }))
    expect(dock.getByRole('link', { current: 'page' }).textContent).toBe(tile)
    expect(column.getByRole('link', { current: 'page' }).textContent).toBe(row)
    expect(screen.queryByRole('banner')).toBeNull()
  })

  it.each([
    {
      state: 'while the apps load',
      read: () => new Promise<InstalledApp[]>(() => {}),
      text: 'Loading apps…',
    },
    {
      state: 'after the read of the apps fails',
      read: () => Promise.reject(new Error('Offline')),
      text: 'Could not load this app. Open All apps and select Try again.',
    },
  ])('shows no Studio column or current tile at the address of an app $state', async ({ read, text }) => {
    vi.mocked(api.listApps).mockImplementationOnce(read)
    renderApp('/notes')
    await screen.findByText(text)
    expect(screen.queryByRole('navigation', { name: 'Studio pages' })).toBeNull()
    const dock = within(screen.getByRole('navigation', { name: 'Dock' }))
    expect(dock.queryByRole('link', { current: 'page' })).toBeNull()
  })

  it('marks the list that the open page names first when no link of the column holds its address', async () => {
    const client = renderApp('/notes/one')
    const column = within(await screen.findByRole('navigation', { name: 'Notes pages' }))
    expect(column.getByRole('link', { current: 'page' }).textContent).toBe('Overview')
    act(() => {
      client.setQueryData(pageQueryKey('notes', '/one', ''), {
        title: 'Note one', description: '', controls: [], follows: null, blocks: [],
        parents: [{ block: 'link', label: 'History', page: '', arguments: {}, url: '/notes/history', subject: null }],
      })
    })
    await waitFor(() => expect(column.getByRole('link', { current: 'page' }).textContent).toBe('History'))
  })

  it('reads an app page again by itself after one lost read', async () => {
    const { AppPage } = await vi.importActual<typeof import('./druksui/AppPage')>('./druksui/AppPage')
    registerAppUI({ name: 'records', routes: [{ path: '/records', render: () => <AppPage app="records" page="" /> }] })
    vi.mocked(api.listApps).mockResolvedValue([...roster, { ...roster[2]!, name: 'records', navigation: [] }])
    vi.mocked(api.readPage).mockRejectedValueOnce(new TypeError('Failed to fetch')).mockResolvedValue({
      title: 'Records', description: '', controls: [], follows: null, blocks: [{ block: 'text', text: 'one record' }],
    })
    window.history.replaceState(null, '', '/records')
    const client = new QueryClient({ defaultOptions: { queries: { retry: 1, retryDelay: 0 } } })
    client.setQueryData(['identity'], identity)
    render(
      <QueryClientProvider client={client}>
        <App account={account} />
      </QueryClientProvider>,
    )

    expect(await screen.findByText('one record')).toBeTruthy()
    expect(screen.queryByText(/could not render/)).toBeNull()
    expect(api.readPage).toHaveBeenLastCalledWith('records', '')
  })

  it('opens the app column when the settings enable a second page', async () => {
    registerAppUI({
      name: 'inbox',
      routes: [{ path: '/inbox', render: () => <Page inset><h1>Inbox</h1></Page> }],
      navigationFor: (settings) => settings?.channels.length
        ? [['/inbox', 'Messages'], ['/inbox/channels', 'Channels']]
        : [['/inbox', 'Messages']],
    })
    vi.mocked(api.listApps).mockResolvedValueOnce([{ ...roster[2]!, name: 'inbox' }])
    const client = renderApp('/inbox')
    await screen.findByRole('navigation', { name: 'App path' })
    act(() => {
      client.setQueryData(['appSettings'], { allowedEfforts: [], channels: ['call'], apps: [] })
    })
    const sidebar = screen.getByRole('complementary', { name: 'Druks navigation' })
    const column = await within(sidebar).findByRole('navigation', { name: 'Inbox pages' })
    expect(within(column).getByRole('link', { name: 'Channels' }).getAttribute('href')).toBe('/inbox/channels')
    expect(screen.queryByRole('navigation', { name: 'App path' })).toBeNull()
  })

  it('opens Details beside the column from the gear of an App file, and the settings form of an app with no file', async () => {
    vi.mocked(api.listApps).mockResolvedValueOnce([{ ...roster[0]!, hasAppFile: true }, ...roster.slice(1)])
    vi.mocked(api.getAppSettings).mockResolvedValueOnce({
      allowedEfforts: [], channels: [],
      apps: roster.map((app) => ({ ...app, bot: null, botAccess: null, instructions: [], workflows: [], settings: [] })),
    })
    renderApp()
    const sidebar = within(screen.getByRole('complementary', { name: 'Druks navigation' }))
    const column = await sidebar.findByRole('navigation', { name: 'Notes pages' })
    fireEvent.click(await within(column).findByRole('link', { name: 'Notes app settings' }))
    expect(window.location.pathname).toBe('/apps/notes/settings/details')
    expect(sidebar.getByRole('navigation', { name: 'Notes pages' })).toBe(column)
    expect(within(column).queryByRole('link', { current: 'page' })).toBeNull()
    expect(within(column).getByRole('link', { name: 'Notes app settings' })).toBeTruthy()
    const dock = within(sidebar.getByRole('navigation', { name: 'Dock' }))
    expect(dock.getByRole('link', { current: 'page' }).textContent).toBe('Notes')

    fireEvent.click(dock.getByRole('link', { name: 'External' }))
    fireEvent.click(await screen.findByRole('link', { name: 'External app settings' }))
    expect(window.location.pathname).toBe('/apps/external/settings')
    expect(screen.getByRole('heading', { name: 'Settings form' })).toBeTruthy()
  })

  it('opens settings from the column and returns to the app', async () => {
    vi.mocked(api.getAppSettings).mockResolvedValueOnce({
      allowedEfforts: [], channels: [],
      apps: [{ ...roster[0]!, bot: null, botAccess: null, instructions: [], workflows: [], settings: [] }],
    })
    renderApp()
    const sidebar = within(screen.getByRole('complementary', { name: 'Druks navigation' }))
    const column = within(await sidebar.findByRole('navigation', { name: 'Notes pages' }))
    expect(column.getByText('Notes')).toBeTruthy()
    fireEvent.click(await column.findByRole('link', { name: 'Notes app settings' }))
    expect(screen.getByRole('heading', { name: 'Settings form' })).toBeTruthy()
    const dock = within(sidebar.getByRole('navigation', { name: 'Dock' }))
    const tile = await dock.findByRole('link', { name: 'Notes' })
    expect(dock.getByRole('link', { current: 'page' })).toBe(tile)
    fireEvent.click(column.getByRole('link', { name: 'Back to Notes' }))
    expect(screen.getByRole('heading', { name: 'Notes home' })).toBeTruthy()
  })

  it.each([
    ['/headless', 'Headless', 'headless home'],
    ['/external', 'External', 'external mounted'],
  ])('opens %s from the dock with its home link above the title', async (path, name, heading) => {
    renderApp()
    const sidebar = within(screen.getByRole('complementary', { name: 'Druks navigation' }))
    const dock = within(sidebar.getByRole('navigation', { name: 'Dock' }))
    const tile = await dock.findByRole('link', { name })
    fireEvent.click(tile)
    const title = await screen.findByRole('heading', { name: heading })
    expect(dock.getByRole('link', { current: 'page' })).toBe(tile)
    expect(sidebar.getAllByRole('navigation')).toHaveLength(1)
    const line = screen.getByRole('navigation', { name: 'App path' })
    expect(within(line).getByRole('link', { name }).getAttribute('href')).toBe(path)
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    const bar = within(screen.getByRole('main')).getByRole('status')
    expect(bar.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(line.compareDocumentPosition(title) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('keeps the screen on across dock layouts without a screen icon', async () => {
    const release = vi.fn().mockResolvedValue(undefined)
    const request = vi.fn().mockResolvedValue({ addEventListener: vi.fn(), release })
    vi.stubGlobal('navigator', { ...navigator, wakeLock: { request } })
    const resize = setViewport(1280)
    renderApp()
    await screen.findByRole('heading', { name: 'Notes home' })
    const dock = screen.getByRole('navigation', { name: 'Dock' })
    expect(within(dock).queryByRole('img', { name: 'Screen wake lock status' })).toBeNull()
    resize(375)
    expect(request).toHaveBeenCalledTimes(1)
    expect(release).not.toHaveBeenCalled()
  })

  it('opens the dock and column at 375px and closes them after a choice', async () => {
    setViewport(375)
    renderApp()
    await screen.findByRole('heading', { name: 'Notes home' })
    fireEvent.click(screen.getByRole('button', { name: 'Open navigation' }))
    const drawer = screen.getByRole('dialog', { name: 'Druks navigation' })
    expect(within(drawer).getByRole('navigation', { name: 'Dock' })).toBeTruthy()
    const pages = within(drawer).getByRole('navigation', { name: 'Notes pages' })
    fireEvent.click(within(pages).getByRole('link', { name: 'History' }))
    expect(drawer.hasAttribute('open')).toBe(false)
    expect(screen.getByRole('heading', { name: 'Note history' })).toBeTruthy()
  })

  it('opens Studio and then a page in its column from the drawer at 375px', async () => {
    setViewport(375)
    renderApp('/')
    const opener = screen.getByRole('button', { name: 'Open navigation' })
    fireEvent.click(opener)
    const drawer = screen.getByRole('dialog', { name: 'Druks navigation' })
    fireEvent.click(within(drawer).getByRole('link', { name: 'Studio' }))
    await waitFor(() => expect(drawer.hasAttribute('open')).toBe(false))
    expect(window.location.pathname).toBe('/agents')

    fireEvent.click(opener)
    const column = within(drawer).getByRole('navigation', { name: 'Studio pages' })
    fireEvent.click(within(column).getByRole('link', { name: 'Workflows' }))
    await waitFor(() => expect(drawer.hasAttribute('open')).toBe(false))
    expect(window.location.pathname).toBe('/workflows')
  })

  it('gives the editor of a workflow to an admin and to no other account', async () => {
    renderApp('/workflows/new')
    await screen.findByRole('heading', { name: 'Workflow editor' })
    cleanup()

    window.history.replaceState(null, '', '/workflows/new')
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    client.setQueryData(['identity'], identity)
    render(
      <QueryClientProvider client={client}>
        <App account={{ ...account, role: 'member' }} />
      </QueryClientProvider>,
    )

    // A member gets the page of a workflow with that name instead.
    await screen.findByRole('heading', { name: 'Workflow new' })
    expect(screen.queryByRole('heading', { name: 'Workflow editor' })).toBeNull()
  })

  it('keeps app destinations stable on list and detail pages', async () => {
    renderApp()
    const apps = await screen.findByRole('navigation', { name: 'Dock' })
    await within(apps).findByRole('link', { name: 'External' })
    const links = within(apps)
      .getAllByRole('link')
      .map((link) => link.getAttribute('href'))
    fireEvent.click(screen.getByRole('link', { name: 'Open note' }))
    await screen.findByRole('heading', { name: 'Note detail' })
    expect(
      within(apps)
        .getAllByRole('link')
        .map((link) => link.getAttribute('href')),
    ).toEqual(links)
    expect(within(apps).getByRole('link', { current: 'page' }).textContent).toBe('Notes')
  })

  it('selects deep links and follows browser history', async () => {
    renderApp('/notes/history')
    const sidebar = within(screen.getByRole('complementary', { name: 'Druks navigation' }))
    const pages = await sidebar.findByRole('navigation', { name: 'Notes pages' })
    expect(screen.queryByRole('banner')).toBeNull()
    expect(within(pages).getByRole('link', { current: 'page' }).textContent).toBe('History')
    fireEvent.click(screen.getByRole('link', { name: 'Chat' }))
    await screen.findByRole('heading', { name: 'Conversations' })
    expect(screen.getByRole('link', { name: 'Chat', current: 'page' })).toBeTruthy()
    expect(screen.getAllByRole('navigation')).toHaveLength(1)
    await act(async () => {
      window.history.back()
    })
    await screen.findByRole('heading', { name: 'Note history' })
    const restored = screen.getByRole('navigation', { name: 'Notes pages' })
    expect(within(restored).getByRole('link', { current: 'page' }).textContent).toBe('History')
  })

  it.each(['/', '/chat', '/notes'])('keeps the current dock link while All apps is open at %s', async (path) => {
    renderApp(path)
    const dock = within(screen.getByRole('navigation', { name: 'Dock' }))
    await dock.findByRole('link', { name: 'Notes' })
    const current = dock.getByRole('link', { current: 'page' })
    fireEvent.click(dock.getByRole('button', { name: 'All apps' }))
    expect(dock.getByRole('button', { name: 'All apps', expanded: true })).toBeTruthy()
    expect(dock.getByRole('link', { current: 'page' })).toBe(current)
  })

  it('opens an app from its description and closes both the list and the drawer', async () => {
    setViewport(375)
    renderApp()
    await screen.findByRole('heading', { name: 'Notes home' })
    fireEvent.click(screen.getByRole('button', { name: 'Open navigation' }))
    const list = openAllApps()
    for (const app of roster) expect(list.getByText(app.description).closest('a')).toBeTruthy()
    fireEvent.click(list.getByText('Standalone app'))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByRole('heading', { name: 'external mounted' })).toBeTruthy()
  })

  it('filters All apps without changing the dock', async () => {
    renderApp()
    await screen.findByRole('link', { name: 'External' })
    const list = openAllApps()
    const search = list.getByRole('searchbox', { name: 'Find an app' })
    fireEvent.change(search, { target: { value: ' EXTERNAL ' } })
    expect(list.getByRole('link').getAttribute('href')).toBe('/external')
    fireEvent.change(search, { target: { value: 'missing' } })
    expect(list.getByText('No matching apps.')).toBeTruthy()
    const dock = within(screen.getByRole('navigation', { name: 'Dock' }))
    expect(dock.getByRole('link', { name: 'Notes' })).toBeTruthy()
  })

  it('returns focus to the drawer and clears the filter when Escape closes All apps', async () => {
    setViewport(375)
    renderApp()
    fireEvent.click(screen.getByRole('button', { name: 'Open navigation' }))
    const drawer = screen.getByRole('dialog', { name: 'Druks navigation' })
    const opener = within(drawer).getByRole('button', { name: 'All apps' })
    fireEvent.click(opener)
    const search = screen.getByRole('searchbox', { name: 'Find an app' })
    expect(document.activeElement).toBe(search)
    fireEvent.change(search, { target: { value: 'external' } })
    fireEvent.keyDown(search, { key: 'Escape' })
    expect(screen.getByRole('dialog')).toBe(drawer)
    expect(document.activeElement).toBe(opener)
    fireEvent.click(opener)
    expect((screen.getByRole('searchbox') as HTMLInputElement).value).toBe('')
  })

  it('closes phone navigation before it opens the settings route', async () => {
    setViewport(375)
    renderApp()
    const opener = screen.getByRole('button', { name: 'Open navigation' })
    fireEvent.click(opener)
    const drawer = screen.getByRole('dialog', { name: 'Druks navigation' })
    fireEvent.click(within(drawer).getByRole('link', { name: settingsLink }))
    await waitFor(() => expect(drawer.hasAttribute('open')).toBe(false))
    expect(screen.getByText('Settings form')).toBeTruthy()
    expect(window.location.pathname).toBe('/settings/personal')
  })

  it('opens an empty Inbox at the root with both destinations and no counts', async () => {
    renderApp('/')
    await screen.findByRole('heading', { name: 'Nothing needs you' })
    expect(screen.getByText('What needs you, what happened, and what is done.')).toBeTruthy()
    expect(screen.getByText('When a workflow or an agent asks you something, the question shows here, and you answer it here.')).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Start a workflow' }).getAttribute('href')).toBe('/workflows')
    expect(screen.getByRole('link', { name: 'Open Chat' }).getAttribute('href')).toBe('/chat')
    expect(screen.getByRole('tab', { selected: true }).textContent).toBe('Needs you')
    expect(screen.getByRole('tab', { name: 'Updates' })).toBeTruthy()
    expect(screen.getAllByRole('navigation')).toHaveLength(1)
    expect(screen.getByRole('link', { current: 'page' }).textContent).toBe('Inbox')
  })

  it('opens Set up Druks at the root until the person is onboarded', async () => {
    vi.mocked(identityApi.me).mockResolvedValue(onboarding)
    renderApp('/', onboarding)

    expect(await screen.findByRole('heading', { name: `Conversation ${onboardingId}` })).toBeTruthy()
    expect(window.location.pathname).toBe(`/chat/${onboardingId}`)
    const work = screen.getByRole('navigation', { name: 'Dock' })
    expect(within(work).getByRole('link', { name: 'Chat' }).getAttribute('href')).toBe(`/chat/${onboardingId}`)
    expect(screen.queryByRole('link', { name: /Onboarding/ })).toBeNull()

    fireEvent.click(await within(work).findByRole('link', { name: 'Notes' }))
    await screen.findByRole('heading', { name: 'Notes home' })
    fireEvent.click(within(work).getByRole('link', { name: 'Inbox' }))
    expect(await screen.findByRole('heading', { name: `Conversation ${onboardingId}` })).toBeTruthy()
    fireEvent.click(screen.getByRole('link', { name: settingsLink }))
    expect(window.location.pathname).toBe('/settings/personal')
  })

  it('opens the Inbox at the root for an onboarded person while Chat leads to Set up Druks', async () => {
    const onboarded = { ...onboarding, onboardingStepsDone: 1, onboardedAt: '2026-12-05T09:00:00Z' }
    vi.mocked(identityApi.me).mockResolvedValue(onboarded)
    renderApp('/', onboarded)

    expect(await screen.findByRole('heading', { name: 'Inbox' })).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Chat' }).getAttribute('href')).toBe(`/chat/${onboardingId}`)
  })

  it('opens a deep link as it is while Chat leads to Set up Druks', async () => {
    renderApp('/chat/new', onboarding)

    expect(await screen.findByRole('heading', { name: 'Conversation new' })).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Chat' }).getAttribute('href')).toBe(`/chat/${onboardingId}`)
  })

  it.each([
    ['the first person', onboarding, 4],
    ['a teammate', teammateOnboarding, 2],
  ])('drops the Chat override once the identity reads that the steps of %s are done', async (_, opened, stepsDone) => {
    const client = renderApp('/notes', opened)
    const chat = screen.getByRole('link', { name: 'Chat' })
    expect(chat.getAttribute('href')).toBe(`/chat/${onboardingId}`)

    vi.mocked(identityApi.me).mockResolvedValue({ ...opened, onboardingStepsDone: stepsDone })
    await act(() => client.refetchQueries({ queryKey: ['identity'] }))

    await waitFor(() => expect(chat.getAttribute('href')).toBe('/chat'))
  })

  it('returns from Chat Settings to the conversation that opened it', async () => {
    renderApp(`/chat/${onboardingId}`)
    await screen.findByRole('heading', { name: `Conversation ${onboardingId}` })

    fireEvent.click(screen.getByRole('link', { name: 'Chat Settings' }))
    fireEvent.click(await screen.findByRole('link', { name: 'Back to Chat' }))

    expect(await screen.findByRole('heading', { name: `Conversation ${onboardingId}` })).toBeTruthy()
    expect(window.location.pathname).toBe(`/chat/${onboardingId}`)
  })

  it('shows no page at /onboarding', async () => {
    renderApp('/onboarding')

    await screen.findByText("No page matches this address, or you can't use its app. Ask an admin if you need it.")
    expect(window.location.pathname).toBe('/onboarding')
  })

  it('stays on the page when you press Escape in a field, and opens its parent when you press it outside one', async () => {
    renderApp('/notes/one')
    await screen.findByRole('heading', { name: 'Note detail' })
    const field = document.body.appendChild(document.createElement('input'))
    fireEvent.keyDown(field, { key: 'Escape' })
    expect(window.location.pathname).toBe('/notes/one')
    field.remove()
    fireEvent.keyDown(window, { key: 'Escape' })
    await screen.findByRole('heading', { name: 'Notes home' })
    expect(window.location.pathname).toBe('/notes')
  })

  it('returns focus to the opener when the phone drawer closes', async () => {
    setViewport(375)
    renderApp()
    const opener = screen.getByRole('button', { name: 'Open navigation' })
    fireEvent.click(opener)
    const drawer = screen.getByRole('dialog', { name: 'Druks navigation' })
    fireEvent.click(within(drawer).getByRole('button', { name: 'Close navigation' }))
    await waitFor(() => expect(drawer.hasAttribute('open')).toBe(false))
    expect(document.activeElement).toBe(opener)
  })

  it('closes the phone drawer when the viewport grows to desktop', async () => {
    const resize = setViewport(375)
    renderApp()
    fireEvent.click(screen.getByRole('button', { name: 'Open navigation' }))
    expect(screen.getByRole('dialog', { name: 'Druks navigation' })).toBeTruthy()
    resize(650)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByRole('complementary', { name: 'Druks navigation' })).toBeTruthy()
  })

  it('shows roster errors with a retry action', async () => {
    vi.mocked(api.listApps).mockRejectedValueOnce(new Error('Offline'))
    renderApp()
    openAllApps()
    expect(await screen.findByRole('alert')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull())
  })

  it('waits for the roster before it rejects an installed app deep link', async () => {
    let resolveRoster!: (apps: InstalledApp[]) => void
    vi.mocked(api.listApps).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveRoster = resolve
      }),
    )
    renderApp('/new_app')
    expect(screen.queryByText("No page matches this address, or you can't use its app. Ask an admin if you need it.")).toBeNull()
    expect(within(screen.getByRole('main')).getByRole('status').textContent).toBe('Loading apps…')
    await act(async () => resolveRoster([...roster, { ...roster[2]!, name: 'new_app' }]))
    await screen.findByRole('heading', { name: 'new_app home' })
  })

  it('shows no page of an app the roster leaves out', async () => {
    vi.mocked(api.listApps).mockResolvedValueOnce(roster.slice(1))
    renderApp('/notes/one')
    await screen.findByText("No page matches this address, or you can't use its app. Ask an admin if you need it.")
    expect(screen.queryByRole('heading', { name: 'Note detail' })).toBeNull()
  })

  it('keeps a large roster searchable with complete long names', async () => {
    const apps = Array.from({ length: 40 }, (_, index) => ({
      ...roster[2]!,
      name: `department_${index}_with_a_long_app_name`,
    }))
    vi.mocked(api.listApps).mockResolvedValueOnce([...roster, ...apps])
    renderApp()
    const list = openAllApps()
    await list.findByRole('link', { name: /Department 39 With A Long App Name/ })
    fireEvent.change(screen.getByRole('searchbox', { name: 'Find an app' }), {
      target: { value: 'department 39' },
    })
    expect(list.getAllByRole('link')).toHaveLength(1)
    expect(screen.getByRole('link', { name: settingsLink })).toBeTruthy()
  })
})
