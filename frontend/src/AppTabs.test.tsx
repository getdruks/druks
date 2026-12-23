import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { navigate } from 'wouter/use-browser-location'

import { App } from './App'
import { api, identityApi, subjectApi } from './api/client'
import type { App as InstalledApp, Identity, PageEntry } from './api/types'
import { buildApi, type WorkItemDetail } from './apps/software_factory/api'

vi.mock('./api/sse', () => ({ useSSE: vi.fn() }))
vi.mock('./api/client', () => ({
  ApiError: class extends Error {},
  api: {
    dashboardWaiting: vi.fn(),
    getAppSettings: vi.fn(),
    getPersonalSettings: vi.fn(),
    listApps: vi.fn(),
    listNotifications: vi.fn().mockResolvedValue([]),
    readPage: vi.fn(),
  },
  identityApi: { me: vi.fn() },
  subjectApi: { read: vi.fn(), stream: vi.fn(() => '/stream') },
}))
vi.mock('./apps/software_factory/api', () => ({
  SOFTWARE_FACTORY: 'software_factory',
  buildApi: { workItem: vi.fn(), subjectStreamUrl: vi.fn(() => '/stream') },
}))
vi.mock('./apps/software_factory/HistoryPage', () => ({ HistoryPage: () => null }))
vi.mock('./pages/DashboardPage', () => ({ DashboardPage: () => null }))

const account = { id: 'operator', username: 'operator', isDefault: true, role: 'admin' as const }
const identity: Identity = {
  authMode: 'none', account, onboardingConversationId: null, onboardingStepsDone: null, onboardedAt: null,
}
const page = (order: number, name: string, path: string, parent = ''): PageEntry => ({
  name, label: name, path, parent, order, subjectType: '',
})
const installed = (name: string, fields: Partial<InstalledApp>): InstalledApp => ({
  name, icon: 'box', description: '', builtin: false, subjectTypes: [], hasFrontend: false,
  navigation: [], pages: [], operations: [], ...fields,
})
const roster = [
  installed('notes', {
    subjectTypes: ['note'],
    navigation: [['/notes', 'overview'], ['/notes/history', 'history']],
    // In the order in which routes match.
    pages: [
      page(1, 'history', '/notes/history'),
      page(2, 'write', '/notes/new'),
      page(3, 'peers', '/notes/peers'),
      page(4, 'archive', '/notes/history/archive', 'history'),
      page(5, 'peer', '/notes/peers/{peer_id}'),
      page(6, 'note', '/notes/{note_id}'),
      page(7, 'note run', '/notes/{note_id}/runs/{run_id}', 'note'),
      page(0, 'overview', '/notes'),
    ],
  }),
  // Its home is the platform's, and no tab.
  installed('homeless', {
    subjectTypes: ['note'],
    navigation: [['/homeless/a', 'a'], ['/homeless/b', 'b']],
    pages: [page(0, 'a', '/homeless/a'), page(1, 'b', '/homeless/b')],
  }),
  installed('software_factory', {}),
]
const subject = {
  summary: { id: '7', key: 'A note' },
  status: {
    state: null, run: null, kind: null, agent: null, gate: null, failure: null, reason: null,
    triggeredAt: null, accountUsername: null, phase: null, phaseEndsAt: null, label: '', canRetry: false,
  },
  timeline: [],
}

beforeEach(() => {
  vi.mocked(identityApi.me).mockResolvedValue(identity)
  vi.mocked(api.listApps).mockResolvedValue(roster)
  vi.mocked(api.dashboardWaiting).mockResolvedValue({ total: 0, byPage: {}, byApp: {} })
  vi.mocked(api.getAppSettings).mockResolvedValue({ allowedEfforts: [], apps: [], channels: [] })
  vi.mocked(api.readPage).mockResolvedValue({
    title: 'A page', description: '', controls: [], blocks: [], follows: null,
  })
  vi.mocked(subjectApi.read).mockResolvedValue(subject)
  vi.mocked(buildApi.workItem).mockResolvedValue({
    ...subject,
    summary: {
      id: '7', key: 'A task', title: 'A task', source: 'linear', repo: 'org/repo', projectName: 'Project',
      ticketKey: 'DRU-7', resolution: null, createdAt: '2026-09-01T00:00:00Z', updatedAt: '2026-09-01T00:00:00Z',
      links: { repo: 'https://example.invalid/repo' },
    },
  } satisfies WorkItemDetail)
  vi.stubGlobal(
    'matchMedia',
    vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
  )
})
afterEach(cleanup)

const factory = '/software_factory'
it.each([
  ['a subject', ['/notes/history', '/notes/note/7'], 'history', '← history', '/notes/history'],
  ['a subject opened directly', ['/notes/note/7'], 'overview', '← note', '/notes'],
  ['a work item', [`${factory}/history`, `${factory}/work-items/7`], 'history', '← history', `${factory}/history`],
  ['a work item opened directly', [`${factory}/work-items/7`], 'Overview', '← work items', factory],
  ['a declared page', ['/notes/history', '/notes/7'], 'history', '← history', '/notes/history'],
  ['a declared page after a form', ['/notes/history', '/notes/new', '/notes/7'], 'history', '← history', '/notes/history'],
  ['a declared page from a tab of a strip', ['/notes/history/archive', '/notes/7'], 'history', '← archive', '/notes/history/archive'],
  ['a page under a detail page', ['/notes/history', '/notes/7', '/notes/7/runs/1'], 'history', '← note', '/notes/7'],
  ['a page under a page that is no tab', ['/notes/history', '/notes/peers', '/notes/peers/1'], 'history', '← peers', '/notes/peers'],
  ['a page after a visit outside the app', ['/notes/history', '/', '/notes/7'], 'overview', '← overview', '/notes'],
  ['a subject opened from another app', ['/notes/history', '/homeless/note/7'], undefined, '← note', '/homeless'],
  ['a subject after a home that is no tab', ['/homeless/b', '/homeless', '/homeless/note/7'], undefined, '← note', '/homeless'],
])('links %s back to where the person was', async (_name, paths, selected, label, href) => {
  const container = await visit(paths)

  const back = await screen.findByText((_text, element) => element?.tagName === 'A' && element.textContent === label)
  expect(back.getAttribute('href')).toBe(href)
  expect(container.querySelector('.nv-panel [aria-current]')?.textContent).toBe(selected)
})

it('selects the list that the page names first, not the last opened tab', async () => {
  vi.mocked(api.readPage).mockImplementation(async (_app, path) => ({
    title: 'A page', description: '', controls: [], blocks: [], follows: null,
    parents: path === '/7'
      ? [{ block: 'link', label: 'overview', page: 'overview', arguments: {}, url: '', subject: null }]
      : [],
  }))
  const container = await visit(['/notes/history', '/notes/7'])

  await waitFor(() => expect(container.querySelector('.nv-panel [aria-current]')?.textContent).toBe('overview'))
  expect(container.querySelector('.dui-parent')).toBeNull()
})

async function visit(paths: string[]) {
  window.history.replaceState(null, '', paths[0])
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(['identity'], identity)
  const { container } = render(
    <QueryClientProvider client={client}>
      <App account={account} />
    </QueryClientProvider>,
  )
  await waitFor(() => expect(container.querySelector('.nv-panel')).toBeTruthy())
  for (const path of paths.slice(1)) act(() => navigate(path))
  return container
}
