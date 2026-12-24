import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useContext, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Link } from 'wouter'

import { App } from './App'
import { api, identityApi } from './api/client'
import type { Identity, App as InstalledApp } from './api/types'
import { registerAppUI } from './apps/registry'
import { Page } from './components/Page'
import { ActionMessageContext } from './druksui/pages'

vi.mock('./apps', () => ({}))
vi.mock('./api/client', () => ({
  api: {
    listApps: vi.fn(),
    listNotifications: vi.fn().mockResolvedValue([]),
    getAppSettings: vi.fn(),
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
vi.mock('./pages/DashboardPage', () => ({ DashboardPage: () => <h1>Dashboard page</h1> }))
vi.mock('./pages/EventsPage', () => ({ EventsPage: () => <h1>Activity feed</h1> }))
vi.mock('./pages/AgentsPage', () => ({ AgentsPage: () => <h1>Agent list</h1> }))
vi.mock('./pages/BrowsersPage', () => ({ BrowsersPage: () => <h1>Browser list</h1> }))
vi.mock('./pages/RunPage', () => ({ RunPage: ({ id }: { id: string }) => <h1>Run {id}</h1> }))
vi.mock('./pages/UsagePage', () => ({ UsagePage: () => <h1>Usage report</h1> }))
vi.mock('./pages/SchedulesPage', () => ({ SchedulesPage: () => <h1>Schedule list</h1> }))
vi.mock('./pages/WorkflowsPage', () => ({ WorkflowsPage: () => <h1>Workflow list</h1> }))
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
vi.mock('./lib/useScreenWakeLock', () => ({
  useScreenWakeLock: () => ({ active: true, supported: true, error: null }),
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
  username: 'operator@example.invalid',
  isDefault: true,
  role: 'admin' as const,
}
const roster: InstalledApp[] = [
  {
    name: 'notes',
    icon: 'book',
    description: 'Team notebook',
    builtin: false,
    subjectTypes: [],
    hasFrontend: false,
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
    { path: '/notes/history', render: () => <h1>Note history</h1> },
  ],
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
      <App account={account} />
    </QueryClientProvider>,
  )
  return client
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

beforeEach(() => {
  vi.mocked(identityApi.me).mockResolvedValue(identity)
  vi.mocked(api.listApps).mockResolvedValue(roster)
  vi.mocked(api.getAppSettings).mockResolvedValue({ allowedEfforts: [], apps: [], channels: [] })
  setViewport(1280)
})

describe('command center navigation', () => {
  it('shows an icon before each page of the Druks column and none in the column of an app', async () => {
    renderApp('/events')
    const druksPages = within(screen.getByRole('navigation', { name: 'Druks pages' }))
    expect(druksPages.getAllByRole('link').every((link) => link.firstElementChild?.tagName === 'svg')).toBe(true)

    const dock = within(screen.getByRole('navigation', { name: 'Apps' }))
    fireEvent.click(await dock.findByRole('link', { name: 'Notes' }))
    const notesPages = within(await screen.findByRole('navigation', { name: 'Notes pages' }))
    expect(notesPages.getAllByRole('link').some((link) => link.querySelector('svg'))).toBe(false)
  })

  it('lists the installed apps in registration order between Chat and All apps', async () => {
    registerAppUI({ name: 'bundled', routes: [] })
    vi.mocked(api.listApps).mockResolvedValueOnce([
      { ...roster[2]!, name: 'core', builtin: true },
      ...roster.slice().reverse(),
    ])
    renderApp()
    const dock = screen.getByRole('navigation', { name: 'Apps' })
    await within(dock).findByRole('link', { name: 'External' })
    const destinations = dock.querySelectorAll('a, button[aria-haspopup="dialog"]')
    expect(Array.from(destinations, (tile) => tile.textContent)).toEqual([
      'Home', 'Chat', 'Notes', 'External', 'Headless', 'All apps', 'Settings',
    ])
  })

  it('opens the Dashboard from Home and each Druks page from its column', async () => {
    renderApp()
    await screen.findByRole('heading', { name: 'Notes home' })
    fireEvent.click(screen.getByRole('link', { name: 'Home' }))
    expect(screen.getByRole('heading', { name: 'Dashboard page' })).toBeTruthy()
    const column = within(screen.getByRole('navigation', { name: 'Druks pages' }))
    expect(column.queryByText('Druks')).toBeNull()
    expect(column.getAllByRole('link')).toHaveLength(7)
    for (const [name, heading] of [
      ['Activity', 'Activity feed'],
      ['Workflows', 'Workflow list'],
      ['Agents', 'Agent list'],
      ['Schedules', 'Schedule list'],
      ['Browsers', 'Browser list'],
      ['Usage', 'Usage report'],
      ['Dashboard', 'Dashboard page'],
    ]) {
      const link = column.getByRole('link', { name })
      fireEvent.click(link)
      expect(screen.getByRole('heading', { name: heading })).toBeTruthy()
      expect(column.getByRole('link', { current: 'page' })).toBe(link)
    }
  })

  it('keeps the Druks column beside a run', () => {
    renderApp('/runs/123')
    expect(screen.getByRole('heading', { name: 'Run 123' })).toBeTruthy()
    expect(screen.getByRole('navigation', { name: 'Druks pages' })).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Home', current: 'page' })).toBeTruthy()
    expect(screen.queryByRole('banner')).toBeNull()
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
    fireEvent.click(column.getByRole('link', { name: 'Back to Notes' }))
    expect(screen.getByRole('heading', { name: 'Notes home' })).toBeTruthy()
  })

  it.each([
    ['/headless', 'Headless', 'headless home'],
    ['/external', 'External', 'external mounted'],
  ])('opens %s from the dock with its home link above the title', async (path, name, heading) => {
    renderApp()
    const sidebar = within(screen.getByRole('complementary', { name: 'Druks navigation' }))
    const dock = within(sidebar.getByRole('navigation', { name: 'Apps' }))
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

  it('keeps the wake lock, bell and account together in the dock', () => {
    renderApp('/')
    const dock = screen.getByRole('navigation', { name: 'Apps' })
    const bell = within(dock).getByRole('button', { name: 'Notifications' })
    const tools = within(bell.parentElement!)
    expect(tools.getByRole('img', { name: 'Screen wake lock status' })).toBeTruthy()
    expect(tools.getByRole('img', { name: account.username }).textContent).toBe('O')
  })

  it('shows the username and timezone when the account initial gets focus', () => {
    renderApp('/')
    const avatar = screen.getByRole('img', { name: account.username })
    act(() => avatar.focus())
    const tooltip = document.getElementById(avatar.getAttribute('aria-describedby')!)
    expect(tooltip?.dataset.open).toBe('true')
    expect(tooltip?.textContent).toBe(`${account.username}. Times are shown in UTC.`)
  })

  it('opens the dock and column at 375px and closes them after a choice', async () => {
    setViewport(375)
    renderApp()
    await screen.findByRole('heading', { name: 'Notes home' })
    fireEvent.click(screen.getByRole('button', { name: 'Open navigation' }))
    const drawer = screen.getByRole('dialog', { name: 'Druks navigation' })
    expect(within(drawer).getByRole('navigation', { name: 'Apps' })).toBeTruthy()
    const pages = within(drawer).getByRole('navigation', { name: 'Notes pages' })
    fireEvent.click(within(pages).getByRole('link', { name: 'History' }))
    expect(drawer.hasAttribute('open')).toBe(false)
    expect(screen.getByRole('heading', { name: 'Note history' })).toBeTruthy()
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
    const apps = await screen.findByRole('navigation', { name: 'Apps' })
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
    const dock = within(screen.getByRole('navigation', { name: 'Apps' }))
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
    fireEvent.click(screen.getByRole('button', { name: 'All apps' }))
    const list = within(screen.getByRole('dialog', { name: 'All apps' }))
    for (const app of roster) expect(list.getByText(app.description).closest('a')).toBeTruthy()
    fireEvent.click(list.getByText('Standalone app'))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByRole('heading', { name: 'external mounted' })).toBeTruthy()
  })

  it('filters All apps without changing the dock', async () => {
    renderApp()
    await screen.findByRole('link', { name: 'External' })
    fireEvent.click(screen.getByRole('button', { name: 'All apps' }))
    const list = within(screen.getByRole('dialog', { name: 'All apps' }))
    const search = list.getByRole('searchbox', { name: 'Find an app' })
    fireEvent.change(search, { target: { value: ' EXTERNAL ' } })
    expect(list.getByRole('link').getAttribute('href')).toBe('/external')
    fireEvent.change(search, { target: { value: 'missing' } })
    expect(list.getByText('No matching apps.')).toBeTruthy()
    const dock = within(screen.getByRole('navigation', { name: 'Apps' }))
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
    fireEvent.click(within(drawer).getByRole('link', { name: 'Settings' }))
    await waitFor(() => expect(drawer.hasAttribute('open')).toBe(false))
    expect(screen.getByText('Settings form')).toBeTruthy()
    expect(window.location.pathname).toBe('/settings/providers')
  })

  it('opens the Dashboard at the root', async () => {
    renderApp('/')
    expect(await screen.findByRole('heading', { name: 'Dashboard page' })).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Dashboard' }).getAttribute('aria-current')).toBe('page')
  })

  it('opens Set up Druks at the root until the person is onboarded', async () => {
    vi.mocked(identityApi.me).mockResolvedValue(onboarding)
    renderApp('/', onboarding)

    expect(await screen.findByRole('heading', { name: `Conversation ${onboardingId}` })).toBeTruthy()
    expect(window.location.pathname).toBe(`/chat/${onboardingId}`)
    const work = screen.getByRole('navigation', { name: 'Apps' })
    expect(within(work).getByRole('link', { name: 'Chat' }).getAttribute('href')).toBe(`/chat/${onboardingId}`)
    expect(screen.queryByRole('link', { name: /Onboarding/ })).toBeNull()

    fireEvent.click(await within(work).findByRole('link', { name: 'Notes' }))
    await screen.findByRole('heading', { name: 'Notes home' })
    fireEvent.click(within(work).getByRole('link', { name: 'Home' }))
    expect(await screen.findByRole('heading', { name: `Conversation ${onboardingId}` })).toBeTruthy()
    fireEvent.click(screen.getByRole('link', { name: 'Settings' }))
    expect(window.location.pathname).toBe('/settings/providers')
  })

  it('opens the Dashboard at the root for an onboarded person while Chat leads to Set up Druks', async () => {
    const onboarded = { ...onboarding, onboardingStepsDone: 1, onboardedAt: '2026-12-05T09:00:00Z' }
    vi.mocked(identityApi.me).mockResolvedValue(onboarded)
    renderApp('/', onboarded)

    expect(await screen.findByRole('heading', { name: 'Dashboard page' })).toBeTruthy()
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

  it('leaves a shared page with Escape to where the operator came from', async () => {
    renderApp('/')
    await screen.findByRole('link', { name: 'External' })
    fireEvent.click(screen.getByRole('link', { name: 'Activity' }))
    await screen.findByRole('heading', { name: 'Activity feed' })
    const field = document.body.appendChild(document.createElement('input'))
    await act(async () => {
      fireEvent.keyDown(field, { key: 'Escape' })
    })
    expect(screen.getByRole('heading', { name: 'Activity feed' })).toBeTruthy()
    field.remove()
    await act(async () => {
      fireEvent.keyDown(window, { key: 'Escape' })
    })
    await screen.findByRole('heading', { name: 'Dashboard page' })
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
    fireEvent.click(screen.getByRole('button', { name: 'All apps' }))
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
    await screen.findByRole('link', { name: 'Department 39 With A Long App Name' })
    fireEvent.click(screen.getByRole('button', { name: 'All apps' }))
    fireEvent.change(screen.getByRole('searchbox', { name: 'Find an app' }), {
      target: { value: 'department 39' },
    })
    expect(
      within(screen.getByRole('dialog', { name: 'All apps' })).getAllByRole('link'),
    ).toHaveLength(1)
    expect(screen.getByRole('link', { name: 'Settings' })).toBeTruthy()
  })
})
