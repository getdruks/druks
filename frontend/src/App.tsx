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
  Activity, AppWindow, ArrowLeft, Bot, CalendarDays, ChartNoAxesCombined, Radar, Settings, Waypoints, Workflow,
  type LucideIcon,
} from 'lucide-react'
import { Link, Redirect, Route, Router, Switch, useLocation, useRouter, type RouterProps } from 'wouter'
import { navigate as browserNavigate, useLocationProperty } from 'wouter/use-browser-location'

import { api, identityApi } from './api/client'
import type { Account, Identity, App as InstalledApp, PageSnapshot } from './api/types'
import { onboardingSteps } from './chat/state'
import type { UnsavedForm } from './components/settings'
import { Dock, DockPin, MAX_DOCK_APPS, WaitingCount } from './components/Dock'
import { EmptyState } from './components/EmptyState'
import { ActionMessageProvider } from './components/MessageBar'
import { Page } from './components/Page'
import { SettingsPages } from './components/SettingsPages'
import { Sidebar } from './components/Sidebar'
import { hrefForLink, OpenedTabContext, pageFilterSearch, pageQueryKey, readPageSnapshot, tabAt } from './druksui/pages'
import { dashboardPoll } from './lib/dashboard'
import { inboxWaitingQuery } from './lib/inbox'
import { type ActionMessage, ActionMessageContext, AppPathContext, UnsavedContext } from './lib/shell'
import { useRawLocation } from './lib/useRawLocation'
import { ScreenWakeLockContext, useScreenWakeLock } from './lib/useScreenWakeLock'
import { EventsPage } from './pages/EventsPage'
import { RunPage } from './pages/RunPage'
import { InboxPage } from './pages/InboxPage'
import { ChatPage } from './pages/ChatPage'
import { MapPage } from './pages/MapPage'
import { LoginWindowPage } from './pages/LoginWindowPage'
import { StepPage } from './pages/StepPage'
import { SchedulesPage } from './pages/SchedulesPage'
import { UsagePage } from './pages/UsagePage'
import { WatchersPage } from './pages/WatchersPage'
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
/** One link of the column: its address, its name, and for a page of Druks itself its icon. */
type ColumnLink = readonly [url: string, name: string, icon?: LucideIcon]
const ACTIVITY_PAGES: readonly ColumnLink[] = [
  ['/events', 'Activity', Activity],
  ['/usage', 'Usage', ChartNoAxesCombined],
]
const STUDIO_PAGES: readonly ColumnLink[] = [
  ['/agents', 'Agents', Bot],
  ['/workflows', 'Workflows', Workflow],
  ['/watchers', 'Watchers', Radar],
  ['/map', 'Map', Waypoints],
  ['/schedules', 'Schedules', CalendarDays],
  ['/browsers', 'Browsers', AppWindow],
]

// Chat leads to Set up Druks until its steps are done.
function unfinishedOnboardingPath(identity: Identity | undefined): string | undefined {
  if (identity?.onboardingConversationId && identity.onboardingStepsDone !== onboardingSteps(identity.account).length)
    return `/chat/${identity.onboardingConversationId}`
  return undefined
}

function tabPath(tab: string | undefined): string {
  return tab?.split('?')[0] ?? ''
}

export function App({ account }: { account: Account }) {
  const unsavedFormRef = useRef<UnsavedForm | null>(null)
  const position = useRef(window.history.state?.druksPosition ?? 0)
  const currentUrl = useRef(window.location.href)
  const isRestoring = useRef(false)
  const hasAcceptedPop = useRef(false)

  useLayoutEffect(() => {
    window.history.replaceState({ ...window.history.state, druksPosition: position.current }, '')
    function onPop(event: PopStateEvent) {
      if (isRestoring.current) {
        isRestoring.current = false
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
        (form.exact
          ? window.location.pathname + window.location.search !== form.path
          : window.location.pathname !== form.path &&
            !window.location.pathname.startsWith(`${form.path}/`))
      if (form && leavesForm && !hasAcceptedPop.current) {
        event.stopImmediatePropagation()
        const distance = position.current - destination
        isRestoring.current = true
        window.history.go(distance)
        form.confirm(() => {
          hasAcceptedPop.current = true
          window.history.go(-distance)
        })
      } else {
        hasAcceptedPop.current = false
        position.current = destination
        currentUrl.current = window.location.href
      }
    }
    function onHashChange(event: HashChangeEvent) {
      if (isRestoring.current) {
        event.stopImmediatePropagation()
      } else if (currentUrl.current !== window.location.href) {
        position.current += 1
        currentUrl.current = window.location.href
        window.history.replaceState(
          {
            ...window.history.state,
            druksPosition: position.current,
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
  }, [])

  const aroundNav: NonNullable<RouterProps['aroundNav']> = (navigate, to, options) => {
    const proceed = () => {
      position.current += options?.replace ? 0 : 1
      navigate(to, {
        ...options,
        // The next page keeps the tab that the person opened this one from.
        state: { druksTab: window.history.state?.druksTab, ...options?.state, druksPosition: position.current },
      })
      currentUrl.current = window.location.href
    }
    const form = unsavedFormRef.current
    if (form && to !== form.path && (form.exact || !to.startsWith(`${form.path}/`))) {
      form.confirm(proceed)
    } else {
      proceed()
    }
  }

  return (
    <Router base={ROUTER_BASE} aroundNav={aroundNav}>
      <ActionMessageProvider>
        <UnsavedContext.Provider value={unsavedFormRef}>
          <AppShell account={account} unsavedFormRef={unsavedFormRef} />
        </UnsavedContext.Provider>
      </ActionMessageProvider>
    </Router>
  )
}

function AppShell({
  account,
  unsavedFormRef,
}: {
  account: Account
  unsavedFormRef: RefObject<UnsavedForm | null>
}) {
  const isAdmin = account.role === 'admin'
  const [location, navigate] = useLocation()
  const { aroundNav } = useRouter()
  const { path: rawPath, search, base } = useRawLocation()
  const screenWakeLock = useScreenWakeLock()
  const isSettings = location === '/settings' || location.startsWith('/settings/')
  const [settingsColumn, setSettingsColumn] = useState<HTMLElement | null>(null)
  const wasSettings = useRef(isSettings)
  useLayoutEffect(() => {
    if (wasSettings.current && !isSettings)
      document.querySelector<HTMLElement>('#main-content')?.focus({ preventScroll: true })
    wasSettings.current = isSettings
  }, [isSettings])
  // The page that the person left for Settings stays mounted, so the Back button of the
  // browser returns to it with its draft.
  const [work, setWork] = useState({ path: '', search: '' })
  if (!isSettings && (work.path !== rawPath || work.search !== search))
    setWork({ path: rawPath, search })
  const workLocation = useCallback(
    () => [work.path, browserNavigate] as [string, typeof browserNavigate],
    [work.path],
  )
  const workQuery = useCallback(() => work.search, [work.search])
  const [chatReturnPath, setChatReturnPath] = useState('/chat')
  const identity = useQuery({
    queryKey: ['identity'],
    queryFn: identityApi.me,
    // A credential or a run sends no event, so the shell reads the steps again while one is left.
    refetchInterval: (query) => (unfinishedOnboardingPath(query.state.data) ? 10_000 : false),
  })
  const onboardingPath = unfinishedOnboardingPath(identity.data)
  const chatPath = onboardingPath ?? '/chat'
  const setupPath = identity.data?.onboardedAt ? undefined : onboardingPath
  const waitingQuery = useQuery({ ...inboxWaitingQuery, ...dashboardPoll })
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
  const dockApps = personalQuery.data?.dockApps ?? []
  const pinnedApps = dockApps
    .flatMap((name) => registered.find((app) => app.name === name) ?? [])
    .slice(0, MAX_DOCK_APPS)
  const saveDock = useMutation({
    mutationFn(apps: InstalledApp[]) {
      const names = apps.map(({ name }) => name)
      // A pin that the dock does not show now keeps its place: its app is unavailable, or
      // the dock is full.
      for (const [index, name] of dockApps.entries()) {
        if (!pinnedApps.some((app) => app.name === name)) names.splice(index, 0, name)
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
  const changeDock = personalQuery.data && !saveDock.isPending ? saveDock.mutate : undefined
  const defaultApp = registered[0]?.name
  const [lastApp, setLastApp] = useState<string | null>(null)
  const urlApp = isSettings ? null : appOwning(location, rosterQuery.data)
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
      if (isSettings || document.querySelector('dialog[open]')) return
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
        const parent = ui?.parentPath?.(location)
        if (parent) {
          if (navCount.current > 0) window.history.back()
          else navigate(parent)
        }
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [location, app, ui, navigate, defaultApp, isSettings])

  const isChat = location === '/chat' || location.startsWith('/chat/')
  // Back to Chat returns to the conversation that the person left for Chat Settings.
  if (isChat && chatReturnPath !== location) setChatReturnPath(location)
  const isChatSettings = location === '/apps/chat/settings' || location.startsWith('/apps/chat/settings/')
  const openApp = registered.find((entry) => entry.name === urlApp)
  // Activity lists the runs, so the page of a run belongs to Activity.
  const columnPath = location.startsWith('/runs/') ? '/events' : location
  const matchesPage = (url: string, path = columnPath) => path === url || path.startsWith(`${url}/`)
  // The address of an app is no page of these two columns, also before the apps load and after
  // that read fails.
  const isActivity = ACTIVITY_PAGES.some(([url]) => matchesPage(url))
  const studioPages = STUDIO_PAGES.filter(([url]) => isAdmin || (url !== '/map' && url !== '/watchers'))
  const isStudio = studioPages.some(([url]) => matchesPage(url))
  let title = ''
  let pages: readonly ColumnLink[] = []
  if (openApp) {
    title = appLabel(openApp.name)
    pages = ui?.navigationFor?.(settingsQuery.data) ?? ui?.navigation ?? openApp.navigation
  } else if (isActivity) {
    title = 'Activity'
    pages = ACTIVITY_PAGES
  } else if (isStudio) {
    title = 'Studio'
    pages = studioPages
  }
  const hasColumn = !isChat && !isChatSettings && pages.length > 1
  const pageUrls = pages.map(([url]) => url)
  const urlsMatching = (path: string) => pageUrls
    .filter((url) => matchesPage(url, path))
    .sort((left, right) => right.length - left.length)
  const matchingUrls = urlsMatching(columnPath)
  const home = openApp && appHome(openApp.name)
  // Each entry of the browser's history keeps the tab that the person opened its page from,
  // with the filters of that tab. Back, Forward and a reload then show the same link back.
  const keptTab: string | undefined = useLocationProperty(() => window.history.state?.druksTab)
  let entryTab = keptTab
  // Settings covers the page, and its entry keeps the tab for the way back.
  if (rosterQuery.data && !isSettings) {
    if (openApp && tabAt(pages, openApp.pages, location)) {
      entryTab = search ? `${location}?${search}` : location
    } else if (
      // The tab ends when the person leaves the app, or opens a home that is no tab.
      !openApp || location === home || appOwning(tabPath(keptTab), rosterQuery.data) !== openApp.name
    ) {
      entryTab = undefined
    }
  }
  useEffect(() => {
    if (entryTab !== keptTab) window.history.replaceState({ ...window.history.state, druksTab: entryTab }, '')
  }, [entryTab, keptTab])
  // The address of a row is outside the address of its list, so only the home of the app
  // matches it. An address under another link of the column belongs to that link, whichever
  // tab the person came from.
  const isOutsideLists = matchingUrls.every((url) => url === home)
  const tab = openApp && isOutsideLists ? tabAt(pages, openApp.pages, tabPath(entryTab)) : undefined
  const openedTab = tab && entryTab ? { ...tab, href: entryTab } : undefined
  // The settings of an app are no page of the column.
  const isAppPage = openApp && !location.startsWith('/apps/')
  let currentPage = (isAppPage && openedTab && urlsMatching(tabPath(entryTab))[0]) || matchingUrls[0]
  const openAppName = openApp?.name ?? ''
  const openPagePath = rawPath.slice(base.length + openAppName.length + 1)
  const openPageFilters = pageFilterSearch(search)
  // AppPage reads the open page and keeps it in the cache. The shell only watches that
  // entry. Its options replace those of AppPage, so a retry runs this queryFn.
  const openPage = useQuery<PageSnapshot>({
    queryKey: pageQueryKey(openAppName, openPagePath, openPageFilters),
    queryFn: () => readPageSnapshot(openAppName, openPagePath, openPageFilters),
    enabled: false,
  })
  const listLink = openPage.data?.parents?.[0]
  // The page of a row names its list first.
  if (openApp && listLink && location !== home && isOutsideLists) {
    const listUrl = hrefForLink(listLink, openApp.name, openApp.pages)
    if (pageUrls.includes(listUrl)) currentPage = listUrl
  }
  const pin = openApp && personalQuery.data && (
    <DockPin app={openApp} pinnedApps={pinnedApps} onChange={changeDock} hasLabel={!hasColumn} />
  )
  const canOpenAppSettings = isAdmin && Boolean(
    openApp && settingsQuery.data?.apps.some((entry) => entry.name === openApp.name),
  )
  let settingsLink
  if (openApp && canOpenAppSettings) {
    const appSettingsPath = `/apps/${openAppName}/settings`
    const isAppSettings = location === appSettingsPath || location.startsWith(`${appSettingsPath}/`)
    // The gear of an App file opens a page of the app, so it stays a gear there.
    const isBackLink = isAppSettings && !openApp.hasAppFile
    const label = isBackLink ? `Back to ${title}` : `${title} app settings`
    const settingsHome = openApp.hasAppFile ? `${appSettingsPath}/details` : appSettingsPath
    settingsLink = (
      <Link
        href={isBackLink ? appHome(openAppName) : settingsHome}
        className="druks-button druks-button--quiet druks-button--compact druks-button--icon-only"
        aria-label={label}
        title={label}
      >
        {isBackLink ? <ArrowLeft aria-hidden="true" /> : <Settings aria-hidden="true" />}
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

  if (location === '/settings/connections' && new URLSearchParams(search).get('tab') === 'browser') {
    return <Redirect to="/browsers" replace />
  }

  const workPage = work.path && (
    <Router base={base} hook={workLocation} searchHook={workQuery} aroundNav={aroundNav}>
      <main id="main-content" hidden={isSettings} tabIndex={-1} className="app-main" data-app={app}>
        <AppPathContext.Provider value={appPath}>
          <OpenedTabContext.Provider value={openedTab}>
            <Switch>
              <Route path="/">
                {setupPath ? <Redirect to={setupPath} replace /> : <InboxPage apps={rosterQuery.data} active={!isSettings} username={account.username} />}
              </Route>
              <Route path="/apps/:name/settings/:tab?">
                {(params) => (
                  <SettingsPages
                    account={account}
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
                    active={!isSettings}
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
                <SchedulesPage isAdmin={isAdmin} />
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
                {(params) => <RunPage id={params.id} username={account.username} isAdmin={account.role === 'admin'} />}
              </Route>
              <Route path="/workflows">
                <WorkflowsPage isAdmin={isAdmin} />
              </Route>
              {isAdmin && (
                <Route path="/watchers">
                  <WatchersPage username={account.username} />
                </Route>
              )}
              {isAdmin && (
                <Route path="/map">
                  <MapPage />
                </Route>
              )}
              {/* Only an admin saves a workflow, so no other account gets the editor. */}
              {isAdmin && (
                <Route path="/workflows/new">
                  <WorkflowEditorPage />
                </Route>
              )}
              {isAdmin && (
                <Route path="/workflows/edit">
                  <WorkflowEditPage />
                </Route>
              )}
              {isAdmin && (
                <Route path="/workflows/steps/:name">
                  {(params) => <StepPage name={params.name} />}
                </Route>
              )}
              <Route path="/workflows/:name">
                {(params) => <WorkflowPage key={params.name} name={params.name} account={account} />}
              </Route>
              <Route path="/browsers">
                <BrowsersPage isAdmin={isAdmin} />
              </Route>
              <Route path="/browsers/recordings">
                <BrowsersPage isAdmin={isAdmin} recordings />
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
    </Router>
  )

  return (
    <div className="command-center">
      <a className="skip-navigation" href={isSettings ? '#settings-content' : '#main-content'}>
        Skip to content
      </a>
      <Sidebar home="/" hasBrandName={isSettings || hasColumn}>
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
          isInbox={location === '/'}
          isActivity={isActivity}
          isStudio={isStudio}
          isChat={isChat || isChatSettings}
          isSettings={isSettings}
          chatPath={chatPath}
          username={account.username}
        />
        {isSettings && <nav ref={setSettingsColumn} className="nv-panel" aria-label="Settings" />}
        {hasColumn && (
          <nav className="nv-panel" aria-label={`${title} pages`}>
            {openApp && (
              <div className="nv-panel-title">
                <span title={title}>{title}</span>
                {pin}
                {settingsLink}
              </div>
            )}
            {pages.map(([url, name, Icon]) => (
              <Link
                key={url}
                href={url}
                className="sidebar-link"
                aria-current={url === currentPage ? 'page' : undefined}
              >
                {Icon && <Icon size={17} aria-hidden="true" />}
                {name}
                <WaitingCount count={waitingQuery.data?.byPage[url]} />
              </Link>
            ))}
          </nav>
        )}
      </Sidebar>
      {isSettings && (
        <ScreenWakeLockContext.Provider value={screenWakeLock}>
          <SettingsPages account={account} column={settingsColumn} unsavedFormRef={unsavedFormRef} />
        </ScreenWakeLockContext.Provider>
      )}
      {workPage}
    </div>
  )
}
