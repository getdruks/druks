import {
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type RefObject,
} from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Activity, AppWindow, ArrowLeft, Bot, CalendarDays, ChartNoAxesCombined, LayoutGrid, Settings, Workflow,
  type LucideIcon,
} from 'lucide-react'
import { Link, Redirect, Route, Router, Switch, useLocation, type RouterProps } from 'wouter'
import { navigate as browserNavigate, useLocationProperty } from 'wouter/use-browser-location'

import { api, identityApi } from './api/client'
import type { Account, Identity, App as InstalledApp, PageSnapshot } from './api/types'
import { onboardingSteps } from './chat/state'
import type { UnsavedForm } from './components/settings'
import { Dock, DockPin, WaitingCount } from './components/Dock'
import { EmptyState } from './components/EmptyState'
import { ActionMessageProvider } from './components/MessageBar'
import { Page } from './components/Page'
import { SettingsPages } from './components/SettingsPages'
import { Sidebar } from './components/Sidebar'
import { hrefForLink, OpenedTabContext, pageFilterSearch, pageQueryKey, tabAt, type Tab } from './druksui/pages'
import { dashboardPoll, dashboardWaitingQuery } from './lib/dashboard'
import { type ActionMessage, ActionMessageContext, AppPathContext } from './lib/shell'
import { useRawLocation } from './lib/useRawLocation'
import { EventsPage } from './pages/EventsPage'
import { RunPage } from './pages/RunPage'
import { DashboardPage } from './pages/DashboardPage'
import { ChatPage } from './pages/ChatPage'
import { LoginWindowPage } from './pages/LoginWindowPage'
import { StepPage } from './pages/StepPage'
import { SchedulesPage } from './pages/SchedulesPage'
import { UsagePage } from './pages/UsagePage'
import { WorkflowEditPage, WorkflowEditorPage } from './pages/WorkflowEditorPage'
import { WorkflowPage } from './pages/WorkflowPage'
import { WorkflowsPage } from './pages/WorkflowsPage'
import { AgentPage } from './pages/AgentPage'
import { AgentEditorPage } from './pages/AgentEditorPage'
import { AgentsPage } from './pages/AgentsPage'
import { BrowsersPage } from './pages/BrowsersPage'
import { RecordingPage } from './pages/RecordingPage'
import './apps'
import { registerInstalledApps } from './apps/installed'
import { appHome, appLabel, appOwning, getAppUI, registeredApps } from './apps/registry'

const ROUTER_BASE = import.meta.env.BASE_URL.replace(/\/$/, '')
const DOCK_SAVE_ERROR = 'Could not save your dock. Try again.'
/** One link of the column: its address, its name, and for a page of Druks its icon and
 * the count that it shows. */
type ColumnLink = readonly [url: string, name: string, icon?: LucideIcon, countKey?: 'total']
const DRUKS_PAGES: readonly ColumnLink[] = [
  ['/', 'Dashboard', LayoutGrid, 'total'],
  ['/events', 'Activity', Activity],
  ['/workflows', 'Workflows', Workflow],
  ['/agents', 'Agents', Bot],
  ['/schedules', 'Schedules', CalendarDays],
  ['/browsers', 'Browsers', AppWindow],
  ['/usage', 'Usage', ChartNoAxesCombined],
]

// Chat leads to Set up Druks until its steps are done.
function unfinishedOnboardingPath(identity: Identity | undefined): string | undefined {
  return identity?.onboardingConversationId && identity.onboardingStepsDone !== onboardingSteps(identity.account).length
    ? `/chat/${identity.onboardingConversationId}`
    : undefined
}

export function App({ account }: { account: Account }) {
  const unsavedFormRef = useRef<UnsavedForm | null>(null)
  const position = useRef(window.history.state?.druksPosition ?? 0)
  const currentUrl = useRef(window.location.href)
  const workEntry = useRef(window.history.state?.druksWork)
  const restoring = useRef(false)
  const acceptedPop = useRef(false)
  const settingsPath = `${ROUTER_BASE}/settings`

  useLayoutEffect(() => {
    window.history.replaceState({ ...window.history.state, druksPosition: position.current }, '')
    function onPop(event: PopStateEvent) {
      if (restoring.current) {
        restoring.current = false
        event.stopImmediatePropagation()
        return
      }
      const previous = new URL(currentUrl.current)
      if (
        previous.pathname === window.location.pathname &&
        previous.search === window.location.search &&
        (event.state?.druksPosition === undefined || event.state.druksPosition === position.current)
      )
        return
      const destination = event.state?.druksPosition ?? 0
      const form = unsavedFormRef.current
      const leavesForm =
        form &&
        window.location.pathname !== form.path &&
        !window.location.pathname.startsWith(`${form.path}/`)
      if (form && leavesForm && !acceptedPop.current) {
        event.stopImmediatePropagation()
        const distance = position.current - destination
        restoring.current = true
        window.history.go(distance)
        form.confirm(() => {
          acceptedPop.current = true
          window.history.go(-distance)
        })
      } else {
        acceptedPop.current = false
        position.current = destination
        workEntry.current = event.state?.druksWork
        currentUrl.current = window.location.href
      }
    }
    function onHashChange(event: HashChangeEvent) {
      if (restoring.current) {
        event.stopImmediatePropagation()
      } else if (currentUrl.current !== window.location.href) {
        position.current += 1
        currentUrl.current = window.location.href
        window.history.replaceState(
          {
            ...window.history.state,
            druksPosition: position.current,
            druksWork: workEntry.current,
          },
          '',
        )
      }
    }
    window.addEventListener('popstate', onPop, true)
    window.addEventListener('hashchange', onHashChange, true)
    return () => {
      window.removeEventListener('popstate', onPop, true)
      window.removeEventListener('hashchange', onHashChange, true)
    }
  }, [settingsPath])

  const aroundNav: NonNullable<RouterProps['aroundNav']> = (navigate, to, options) => {
    const proceed = () => {
      position.current += options?.replace ? 0 : 1
      const work =
        !window.location.pathname.startsWith(settingsPath) && to.startsWith(settingsPath)
          ? {
              path: window.location.pathname,
              search: window.location.search.slice(1),
              hash: window.location.hash,
            }
          : window.history.state?.druksWork
      workEntry.current = work
      navigate(to, {
        ...options,
        state: { ...options?.state, druksPosition: position.current, druksWork: work },
      })
      currentUrl.current = window.location.href
    }
    const form = unsavedFormRef.current
    if (form && to !== form.path && !to.startsWith(`${form.path}/`)) {
      form.confirm(proceed)
    } else {
      proceed()
    }
  }

  return (
    <Router base={ROUTER_BASE} aroundNav={aroundNav}>
      <ActionMessageProvider>
        <AppContexts account={account} unsavedFormRef={unsavedFormRef} aroundNav={aroundNav} />
      </ActionMessageProvider>
    </Router>
  )
}

function AppContexts({
  account,
  unsavedFormRef,
  aroundNav,
}: {
  account: Account
  unsavedFormRef: RefObject<UnsavedForm | null>
  aroundNav: NonNullable<RouterProps['aroundNav']>
}) {
  const [location] = useLocation()
  const search = useLocationProperty(() => window.location.search.slice(1))
  const rawPath = useLocationProperty(() => window.location.pathname)
  const hash = useLocationProperty(() => window.location.hash)
  const isSettings = location === '/settings' || location.startsWith('/settings/')
  const wasSettings = useRef(isSettings)
  useLayoutEffect(() => {
    if (wasSettings.current && !isSettings)
      document.querySelector<HTMLElement>('#main-content')?.focus({ preventScroll: true })
    wasSettings.current = isSettings
  }, [isSettings])
  const storedWork = useLocationProperty(() => window.history.state?.druksWork)
  const [work, setWork] = useState<{ path: string; search: string; hash: string }>(
    () => window.history.state?.druksWork ?? { path: `${ROUTER_BASE}/`, search: '', hash: '' },
  )
  if (!isSettings && (work.path !== rawPath || work.search !== search || work.hash !== hash))
    setWork({ path: rawPath, search, hash })
  if (
    isSettings &&
    storedWork &&
    (work.path !== storedWork.path ||
      work.search !== storedWork.search ||
      work.hash !== storedWork.hash)
  )
    setWork(storedWork)
  const workPath = work.path
  const workSearch = work.search
  const workLocation = useCallback(
    () => [workPath, browserNavigate] as [string, typeof browserNavigate],
    [workPath],
  )
  const workQuery = useCallback(() => workSearch, [workSearch])

  if (location === '/settings/connections' && new URLSearchParams(search).get('tab') === 'browser') {
    return <Redirect to="/browsers" replace />
  }

  return (
    <>
      <Router base={ROUTER_BASE} hook={workLocation} searchHook={workQuery} aroundNav={aroundNav}>
        <AppShell account={account} hidden={isSettings} unsavedFormRef={unsavedFormRef} />
      </Router>
      {isSettings && (
        <SettingsPages
          account={account}
          returnTo={`${workPath.slice(ROUTER_BASE.length)}${workSearch ? `?${workSearch}` : ''}${work.hash}`}
          unsavedFormRef={unsavedFormRef}
        />
      )}
    </>
  )
}

function AppShell({
  account,
  hidden,
  unsavedFormRef,
}: {
  account: Account
  hidden: boolean
  unsavedFormRef: RefObject<UnsavedForm | null>
}) {
  const [location, navigate] = useLocation()
  const [chatReturnPath, setChatReturnPath] = useState('/chat')
  const identity = useQuery({
    queryKey: ['identity'],
    queryFn: identityApi.me,
    // A credential or a run sends no event, so the shell reads the steps again while one is left.
    refetchInterval: (query) => (unfinishedOnboardingPath(query.state.data) ? 10_000 : false),
  })
  const onboardingPath = unfinishedOnboardingPath(identity.data)
  const chatPath = onboardingPath ?? '/chat'
  // The Dashboard has nothing for a person with no model, so it opens Set up Druks.
  const setupPath = identity.data?.onboardedAt ? undefined : onboardingPath
  const waitingQuery = useQuery({ ...dashboardWaitingQuery, ...dashboardPoll })
  const rosterQuery = useQuery({
    queryKey: ['apps'],
    queryFn: api.listApps,
    staleTime: 60_000,
  })
  const settingsQuery = useQuery({
    queryKey: ['appSettings'],
    queryFn: api.getAppSettings,
    staleTime: 60_000,
  })
  const registered = useMemo(() => {
    registerInstalledApps(rosterQuery.data)
    // A bundled UI registers at import; the roster says whether its app is installed.
    const installed = new Map(
      rosterQuery.data?.filter((entry) => !entry.builtin).map((entry) => [entry.name, entry]),
    )
    return registeredApps().flatMap(({ name }) => installed.get(name) ?? [])
  }, [rosterQuery.data])
  const queryClient = useQueryClient()
  const personalQuery = useQuery({
    queryKey: ['personalSettings'],
    queryFn: api.getPersonalSettings,
    // Another tab can change the dock, and a save from this tab would then write the old dock over it.
    refetchOnWindowFocus: 'always',
  })
  const { message, showMessage } = useContext(ActionMessageContext)
  const allAppsDialog = useRef<HTMLDialogElement>(null)
  const [saveError, setSaveError] = useState<ActionMessage | null>(null)
  const dockApps = personalQuery.data?.dockApps
  const saveDock = useMutation({
    mutationFn(apps: InstalledApp[]) {
      const names = apps.map(({ name }) => name)
      // An app that is not available now keeps its place in the saved dock.
      for (const [index, name] of (dockApps ?? []).entries()) {
        const isAvailable = registered.some((app) => app.name === name)
        if (!isAvailable) names.splice(index, 0, name)
      }
      return api.updatePersonalSettings({ dockApps: names })
    },
    onSuccess(saved) {
      queryClient.setQueryData(['personalSettings'], saved)
      setSaveError(null)
      // The message of another action stays.
      if (message?.text === DOCK_SAVE_ERROR) showMessage(null)
    },
    onError() {
      const error: ActionMessage = { role: 'alert', text: DOCK_SAVE_ERROR }
      if (allAppsDialog.current?.open) setSaveError(error)
      else showMessage(error)
    },
  })
  let pinnedApps: InstalledApp[] = []
  if (dockApps) {
    pinnedApps = dockApps.flatMap((name) => registered.find((app) => app.name === name) ?? [])
  } else if (dockApps === null || personalQuery.isError) {
    // A person who made no change has every app, and so does a dock that Druks could not read.
    pinnedApps = registered
  }
  const changeDock = personalQuery.data && !saveDock.isPending ? saveDock.mutate : undefined
  const defaultApp = registered[0]?.name
  const [lastApp, setLastApp] = useState<string | null>(null)
  const urlApp = appOwning(location, rosterQuery.data)
  if (urlApp && urlApp !== lastApp) setLastApp(urlApp)
  const app = urlApp ?? lastApp ?? defaultApp
  const ui = app ? getAppUI(app) : undefined
  const navCount = useRef(-1)
  useEffect(() => {
    navCount.current += 1
  }, [location])

  useEffect(() => {
    if (app) document.body.dataset.app = app
  }, [app])

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (hidden || document.querySelector('dialog[open]')) return
      const meta = event.metaKey || event.ctrlKey
      if (meta && event.key.toLowerCase() === 'k' && defaultApp) {
        event.preventDefault()
        navigate(appHome(defaultApp))
        return
      }
      // Escape in a field belongs to the field, so typing never leaves the page.
      const isInField = event.target instanceof HTMLElement
        && (event.target.isContentEditable || event.target.matches('input, select, textarea'))
      if (event.key === 'Escape' && !isInField) {
        const isBelowDashboard = DRUKS_PAGES.some(([url]) => url !== '/' && url === location)
        const parent = ui?.parentPath?.(location) ?? (isBelowDashboard ? '/' : undefined)
        if (parent) {
          if (navCount.current > 0) window.history.back()
          else navigate(parent)
        }
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [location, app, ui, navigate, defaultApp, hidden])

  const isChat = location === '/chat' || location.startsWith('/chat/')
  // Back to Chat returns to the conversation that the person left for Chat Settings.
  if (isChat && chatReturnPath !== location) setChatReturnPath(location)
  const isChatSettings = location === '/apps/chat/settings' || location.startsWith('/apps/chat/settings/')
  const openApp = registered.find((entry) => entry.name === urlApp)
  // The address of an app is no page of Druks, also before the apps load and after that read fails.
  const isDruksPage = location.startsWith('/runs/')
    || DRUKS_PAGES.some(([url]) => location === url || location.startsWith(`${url}/`))
  let pages: readonly ColumnLink[] = []
  if (openApp) {
    pages = ui?.navigationFor?.(settingsQuery.data) ?? ui?.navigation ?? openApp.navigation
  } else if (isDruksPage) {
    pages = DRUKS_PAGES
  }
  const hasColumn = !isChat && !isChatSettings && pages.length > 1
  const pageUrls = pages.map(([url]) => url)
  const urlsMatching = (path: string) => pageUrls
    .filter((url) => path === url || path.startsWith(`${url}/`))
    .sort((left, right) => right.length - left.length)
  const matchingUrls = urlsMatching(location)
  const [lastTab, setLastTab] = useState<Tab>()
  // The tab stays open on the pages that lead from it. It ends when the person leaves the
  // app, or opens a home that is no tab.
  const staysOpen =
    lastTab && openApp && appOwning(lastTab.href, rosterQuery.data) === openApp.name && location !== appHome(openApp.name)
  const openedTab = (openApp && tabAt(pages, openApp.pages, location)) ?? (staysOpen ? lastTab : undefined)
  if (openedTab?.href !== lastTab?.href) setLastTab(openedTab)
  // The settings of an app are no page of the column.
  const isAppPage = openApp && !location.startsWith('/apps/')
  let currentPage = isAppPage && openedTab ? urlsMatching(openedTab.href)[0] : matchingUrls[0]
  const { path: rawPath, search, base } = useRawLocation()
  const openAppName = openApp?.name ?? ''
  // AppPage reads the open page and keeps it in the cache. The shell watches that entry
  // and reads nothing.
  const openPage = useQuery<PageSnapshot>({
    queryKey: pageQueryKey(
      openAppName,
      rawPath.slice(base.length + openAppName.length + 1),
      pageFilterSearch(search),
    ),
    enabled: false,
  })
  const listLink = openPage.data?.parents?.[0]
  const home = openApp && appHome(openApp.name)
  // The address of a row is outside the address of its list, so only the home of the app
  // matches it. The page of the row names the list first.
  if (openApp && listLink && location !== home && matchingUrls.every((url) => url === home)) {
    const listUrl = hrefForLink(listLink, openApp.name, openApp.pages)
    if (pageUrls.includes(listUrl)) currentPage = listUrl
  }
  const title = openApp ? appLabel(openApp.name) : 'Druks'
  const pin = openApp && personalQuery.data && (
    <DockPin app={openApp} pinnedApps={pinnedApps} onChange={changeDock} hasLabel={!hasColumn} />
  )
  let settingsLink
  if (openApp && account.role === 'admin' && settingsQuery.data?.apps.some((entry) => entry.name === openApp.name)) {
    const appSettingsPath = `/apps/${openApp.name}/settings`
    const isAppSettings = location === appSettingsPath || location.startsWith(`${appSettingsPath}/`)
    const label = isAppSettings ? `Back to ${title}` : `${title} app settings`
    settingsLink = (
      <Link
        href={isAppSettings ? appHome(openApp.name) : appSettingsPath}
        className="druks-button druks-button--quiet druks-button--compact druks-button--icon-only"
        aria-label={label}
        title={label}
      >
        {isAppSettings ? <ArrowLeft aria-hidden="true" /> : <Settings aria-hidden="true" />}
      </Link>
    )
  }

  let appPath = null
  if (openApp && !hasColumn) {
    appPath = {
      home: <Link href={appHome(openApp.name)}>{title}</Link>,
      controls: <>{pin}{settingsLink}</>,
    }
  }

  return (
    <div className="command-center" hidden={hidden}>
      <a className="skip-navigation" href="#main-content">
        Skip to content
      </a>
      <Sidebar home="/" hasBrandName={hasColumn}>
        <Dock
          apps={registered}
          pinnedApps={pinnedApps}
          onChange={changeDock}
          dialog={allAppsDialog}
          saveError={saveError}
          onCloseMessage={() => setSaveError(null)}
          personal={personalQuery}
          waiting={waitingQuery.data}
          roster={rosterQuery}
          openApp={openApp}
          isHome={isDruksPage}
          isChat={isChat || isChatSettings}
          chatPath={chatPath}
          username={account.username}
        />
        {hasColumn && (
          <nav className="nv-panel" aria-label={`${title} pages`}>
            {openApp && (
              <div className="nv-panel-title">
                <span title={title}>{title}</span>
                {pin}
                {settingsLink}
              </div>
            )}
            {pages.map(([url, name, Icon, countKey]) => (
              <Link
                key={url}
                href={url}
                className="sidebar-link"
                aria-current={url === currentPage ? 'page' : undefined}
              >
                {Icon && <Icon size={17} aria-hidden="true" />}
                {name}
                <WaitingCount count={countKey ? waitingQuery.data?.[countKey] : waitingQuery.data?.byPage[url]} />
              </Link>
            ))}
          </nav>
        )}
      </Sidebar>
      <main id="main-content" tabIndex={-1} className="app-main" data-app={app ?? undefined}>
        <AppPathContext.Provider value={appPath}>
          <OpenedTabContext.Provider value={openedTab}>
            <Switch>
              <Route path="/">
                {setupPath ? <Redirect to={setupPath} replace /> : (
                  <DashboardPage
                    isAdmin={account.role === 'admin'}
                    apps={
                      rosterQuery.data?.filter((entry) => !entry.builtin).map((entry) => entry.name) ?? []
                    }
                  />
                )}
              </Route>
              <Route path="/apps/:name/settings/:tab?">
                {(params) => (
                  <SettingsPages
                    account={account}
                    returnTo={appHome(params.name)}
                    unsavedFormRef={unsavedFormRef}
                    appName={params.name}
                    headingActions={isChatSettings ? (
                      <Link
                        href={chatReturnPath}
                        className="druks-button druks-button--compact"
                      >
                        <ArrowLeft size={16} aria-hidden="true" />
                        Back to Chat
                      </Link>
                    ) : undefined}
                    active={!hidden}
                  />
                )}
              </Route>
              <Route path="/chat/:id?">
                {(params) => <ChatPage id={params.id} account={account} />}
              </Route>
              <Route path="/usage">
                <UsagePage />
              </Route>
              <Route path="/schedules">
                <SchedulesPage isAdmin={account.role === 'admin'} />
              </Route>
              <Route path="/agents">
                <AgentsPage account={account} />
              </Route>
              <Route path="/agents/new">
                <AgentEditorPage account={account} />
              </Route>
              <Route path="/agents/:id/edit">
                {(params) => <AgentEditorPage key={params.id} id={params.id} account={account} />}
              </Route>
              <Route path="/agents/:id">
                {(params) => <AgentPage id={params.id} account={account} />}
              </Route>
              <Route path="/events">
                <EventsPage />
              </Route>
              <Route path="/runs/:id">
                {(params) => <RunPage id={params.id} />}
              </Route>
              <Route path="/workflows">
                <WorkflowsPage isAdmin={account.role === 'admin'} />
              </Route>
              {/* Only an admin saves a workflow, so no other account gets the editor. */}
              {account.role === 'admin' && (
                <Route path="/workflows/new">
                  <WorkflowEditorPage />
                </Route>
              )}
              {account.role === 'admin' && (
                <Route path="/workflows/edit">
                  <WorkflowEditPage />
                </Route>
              )}
              {account.role === 'admin' && (
                <Route path="/workflows/steps/:name">
                  {(params) => <StepPage name={params.name} />}
                </Route>
              )}
              <Route path="/workflows/:name">
                {(params) => <WorkflowPage key={params.name} name={params.name} account={account} />}
              </Route>
              <Route path="/browsers">
                <BrowsersPage isAdmin={account.role === 'admin'} />
              </Route>
              <Route path="/browsers/recordings">
                <BrowsersPage isAdmin={account.role === 'admin'} recordings />
              </Route>
              <Route path="/browsers/recordings/:id">
                {(params) => <RecordingPage key={params.id} id={params.id} />}
              </Route>
              <Route path="/browsers/profiles/:id/login">
                {(params) => <LoginWindowPage id={params.id} />}
              </Route>
              {registered.flatMap(({ name }) =>
                (getAppUI(name)?.routes ?? []).map((route) => (
                  <Route key={`${name}:${route.path}`} path={route.path}>
                    {(params) => route.render(params as Record<string, string>)}
                  </Route>
                )),
              )}
              <Route>
                <Page>
                  {rosterQuery.isPending ? (
                    <p role="status">Loading apps…</p>
                  ) : (
                    <EmptyState
                      glyph="∅"
                      msg={
                        rosterQuery.isError
                          ? 'Could not load this app. Open All apps and select Try again.'
                          : "No page matches this address, or you can't use its app. Ask an admin if you need it."
                      }
                    />
                  )}
                </Page>
              </Route>
            </Switch>
          </OpenedTabContext.Provider>
        </AppPathContext.Provider>
      </main>
    </div>
  )
}
