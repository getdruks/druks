import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Link } from 'wouter'

import { App } from './App'
import { api, identityApi } from './api/client'
import type { Identity, App as InstalledApp } from './api/types'
import { registerAppUI } from './apps/registry'

vi.mock('./apps', () => ({}))
vi.mock('./api/client', () => ({
  api: {
    listApps: vi.fn(),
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
vi.mock('./pages/UsagePage', () => ({ UsagePage: () => <h1>Usage report</h1> }))
vi.mock('./pages/SchedulesPage', () => ({ SchedulesPage: () => <h1>Schedule list</h1> }))
vi.mock('./pages/WorkflowsPage', () => ({ WorkflowsPage: () => <h1>Workflow list</h1> }))
vi.mock('./pages/WorkflowPage', () => ({ WorkflowPage: ({ name }: { name: string }) => <h1>Workflow {name}</h1> }))
vi.mock('./pages/WorkflowEditorPage', () => ({
  WorkflowEditorPage: () => <h1>Workflow editor</h1>,
  WorkflowEditPage: () => <h1>Workflow editor</h1>,
}))
vi.mock('./druksui/AppPage', () => ({
  AppPage: ({ app }: { app: string }) => <h1>{app} home</h1>,
}))
vi.mock('./apps/InstalledAppHost', () => ({
  InstalledAppHost: ({ name }: { name: string }) => <h1>{name} mounted</h1>,
}))
vi.mock('./lib/useScreenWakeLock', () => ({
  useScreenWakeLock: () => ({ active: true, supported: true, error: null }),
}))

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
    description: 'Notes',
    builtin: false,
    subjectTypes: [],
    hasFrontend: false,
    navigation: [
      ['/notes', 'Notes'],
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
    navigation: [],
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

afterEach(cleanup)

beforeEach(() => {
  vi.mocked(identityApi.me).mockResolvedValue(identity)
  vi.mocked(api.listApps).mockResolvedValue(roster)
  vi.mocked(api.getAppSettings).mockResolvedValue({ allowedEfforts: [], apps: [], channels: [] })
  vi.stubGlobal(
    'matchMedia',
    vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
  )
})

describe('command center navigation', () => {
  it('groups the work pages in the shared navigation and phone drawer', async () => {
    renderApp('/schedules?app=notes')
    await screen.findByRole('heading', { name: 'Schedule list' })
    const navigation = screen.getByRole('navigation', { name: 'Work' })
    expect(within(navigation).getAllByRole('link').map((link) => link.textContent)).toEqual([
      'Dashboard', 'Chat', 'Activity', 'Usage', 'Schedules', 'Agents', 'Browsers', 'Workflows',
    ])
    expect(within(navigation).getByRole('link', { name: 'Schedules' }).getAttribute('aria-current')).toBe('page')
    fireEvent.click(screen.getByRole('button', { name: 'Open navigation' }))
    const drawer = screen.getByRole('dialog', { name: 'Druks navigation' })
    const phoneNavigation = within(drawer).getByRole('navigation', { name: 'Work' })
    expect(within(phoneNavigation).getAllByRole('link').map((link) => link.textContent)).toEqual([
      'Dashboard', 'Chat', 'Activity', 'Usage', 'Schedules', 'Agents', 'Browsers', 'Workflows',
    ])
    fireEvent.click(within(drawer).getByRole('link', { name: 'Schedules' }))
    await waitFor(() => expect(drawer.hasAttribute('open')).toBe(false))
  })

  it('shows the Workflows page with no top bar of an app', async () => {
    renderApp('/workflows')
    await screen.findByRole('heading', { name: 'Workflow list' })
    await within(await screen.findByRole('navigation', { name: 'Apps' })).findByRole('link', { name: 'External' })
    expect(document.querySelector('.command-app-title')).toBeNull()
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
    expect(within(apps).getByRole('link', { name: 'Notes' }).getAttribute('aria-current')).toBe(
      'page',
    )
    expect(
      within(screen.getByRole('complementary', { name: 'Druks navigation' })).getByText(
        account.username,
      ),
    ).toBeTruthy()
  })

  it('selects deep links and follows browser history', async () => {
    renderApp('/notes/history')
    const pages = await screen.findByRole('navigation', { name: 'Notes pages' })
    expect(within(pages).getByRole('link', { name: 'History' }).getAttribute('aria-current')).toBe(
      'page',
    )
    fireEvent.click(screen.getByRole('link', { name: 'Activity' }))
    await screen.findByRole('heading', { name: 'Activity feed' })
    expect(screen.getByRole('link', { name: 'Activity' }).getAttribute('aria-current')).toBe('page')
    await act(async () => {
      window.history.back()
    })
    await screen.findByRole('heading', { name: 'Note history' })
    expect(
      within(screen.getByRole('navigation', { name: 'Notes pages' }))
        .getByRole('link', { name: 'History' })
        .getAttribute('aria-current'),
    ).toBe('page')
  })

  it('leaves a bundled UI out of the rail when the roster does not list its app', async () => {
    registerAppUI({
      name: 'bundled',
      routes: [{ path: '/bundled', render: () => <h1>Bundled home</h1> }],
    })
    renderApp()
    const apps = await screen.findByRole('navigation', { name: 'Apps' })
    await within(apps).findByRole('link', { name: 'External' })
    expect(within(apps).queryByRole('link', { name: 'Bundled' })).toBeNull()
  })

  it('opens installed generic and standalone apps', async () => {
    renderApp()
    fireEvent.click(await screen.findByRole('link', { name: 'Headless' }))
    await screen.findByRole('heading', { name: 'headless home' })
    fireEvent.click(screen.getByRole('link', { name: 'External' }))
    await screen.findByRole('heading', { name: 'external mounted' })
  })

  it('filters the roster without removing shared destinations', async () => {
    renderApp()
    await screen.findByRole('link', { name: 'External' })
    fireEvent.click(screen.getByRole('button', { name: 'Show app search' }))
    fireEvent.change(screen.getByRole('searchbox', { name: 'Find an app' }), {
      target: { value: 'EXTERNAL' },
    })
    const apps = screen.getByRole('navigation', { name: 'Apps' })
    expect(within(apps).getAllByRole('link')).toHaveLength(1)
    expect(screen.getByRole('link', { name: 'Activity' })).toBeTruthy()
    fireEvent.change(screen.getByRole('searchbox', { name: 'Find an app' }), {
      target: { value: 'missing' },
    })
    expect(within(apps).getByText('No matching apps.')).toBeTruthy()
  })

  it('clears the app filter when the search is hidden', async () => {
    renderApp()
    await screen.findByRole('link', { name: 'External' })
    fireEvent.click(screen.getByRole('button', { name: 'Show app search' }))
    fireEvent.change(screen.getByRole('searchbox', { name: 'Find an app' }), { target: { value: 'external' } })
    fireEvent.click(screen.getByRole('button', { name: 'Hide app search' }))

    expect(screen.queryByRole('searchbox', { name: 'Find an app' })).toBeNull()
    expect(within(screen.getByRole('navigation', { name: 'Apps' })).getAllByRole('link').length).toBeGreaterThan(1)
  })

  it('closes phone navigation before it opens the settings route', async () => {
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
    const work = screen.getByRole('navigation', { name: 'Work' })
    expect(within(work).getByRole('link', { name: 'Chat' }).getAttribute('href')).toBe(`/chat/${onboardingId}`)
    expect(screen.queryByRole('link', { name: /Onboarding/ })).toBeNull()

    fireEvent.click(within(work).getByRole('link', { name: 'Activity' }))
    await screen.findByRole('heading', { name: 'Activity feed' })
    fireEvent.click(within(work).getByRole('link', { name: 'Dashboard' }))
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
    renderApp('/notes')
    await screen.findByRole('heading', { name: 'Notes home' })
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
    await screen.findByRole('heading', { name: 'Notes home' })
  })

  it('returns focus to the opener when the phone drawer closes', async () => {
    renderApp()
    const opener = screen.getByRole('button', { name: 'Open navigation' })
    fireEvent.click(opener)
    const drawer = screen.getByRole('dialog', { name: 'Druks navigation' })
    fireEvent.click(within(drawer).getByRole('button', { name: 'Close navigation' }))
    await waitFor(() => expect(drawer.hasAttribute('open')).toBe(false))
    expect(document.activeElement).toBe(opener)
  })

  it('closes the phone drawer when the viewport grows to desktop', async () => {
    const listeners: Array<() => void> = []
    vi.stubGlobal(
      'matchMedia',
      vi.fn(() => ({
        matches: true,
        addEventListener: (_event: string, listener: () => void) => listeners.push(listener),
        removeEventListener: vi.fn(),
      })),
    )
    renderApp()
    fireEvent.click(screen.getByRole('button', { name: 'Open navigation' }))
    const drawer = screen.getByRole('dialog', { name: 'Druks navigation' })
    expect(drawer.hasAttribute('open')).toBe(true)
    act(() => listeners.forEach((listener) => listener()))
    await waitFor(() => expect(drawer.hasAttribute('open')).toBe(false))
  })

  it('shows roster errors with a retry action', async () => {
    vi.mocked(api.listApps).mockRejectedValueOnce(new Error('Offline'))
    renderApp()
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
    fireEvent.click(screen.getByRole('button', { name: 'Show app search' }))
    fireEvent.change(screen.getByRole('searchbox', { name: 'Find an app' }), {
      target: { value: 'department 39' },
    })
    expect(
      within(screen.getByRole('navigation', { name: 'Apps' })).getAllByRole('link'),
    ).toHaveLength(1)
    expect(screen.getByRole('link', { name: 'Settings' })).toBeTruthy()
  })
})
