import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronDown, Ellipsis, Lock, Pencil, Search, TriangleAlert } from 'lucide-react'
import {
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { Link as RouteLink, useLocation } from 'wouter'

import { appHome, appLabel } from '../apps/registry'
import { api, ApiError } from '../api/client'
import type { Action, Block, Field, Follows, FormOptions, PageEntry, PageSnapshot, RunDetail } from '../api/types'
import { Button } from '../components/Control'
import { Page } from '../components/Page'
import { CancelRun } from '../components/RunControls'
import { inboxWaitingQuery, refreshInbox } from '../lib/inbox'
import { pageTime } from '../lib/format'
import { useFormatters } from '../lib/preferences'
import { type ActionMessage, ActionMessageContext, AppPathContext } from '../lib/shell'
import { isActiveRun, workState } from '../lib/states'
import { useRawLocation } from '../lib/useRawLocation'
import { RunResults } from '../pages/RunPage'
import { AppSurface } from './AppSurface'
import { Blocks, EmptyPanel } from './Blocks'
import { Controls, PlainText, SubjectStatus, TitleText, WorkflowLine } from './DataBlocks'
import { Fields } from './Fields'
import { disconnected, formsNeedFreshValues, listForms } from './fieldValues'
import { GeneratedForm } from './Form'
import { Busy, WorkflowFailure } from './GateControls'
import { LinkControl } from './LinkControl'
import {
  childBlocks,
  followedSubjects,
  gateRuns,
  gateStatuses,
  hrefForLink,
  hrefUnder,
  isDetail,
  mergeRegions,
  OpenedTabContext,
  pageFilterSearch,
  pageQueryKey,
  PagesContext,
  pageWatches,
  parentOf,
  readPageSnapshot,
  subjectIdentity,
  tabAt,
  tabsFor,
  type Tab,
} from './pages'
import { Status } from './RunBlocks'
import { questionWord } from '../lib/states'
import { SubjectStream } from './SubjectStream'

// The wait before each attempt at one refresh. Three tries, then the page
// on screen keeps what it had. A page that waits for the read shows the error.
const REFRESH_WAITS = [0, 300, 1200]
const WHOLE_PAGE = 'page'

function usePageSnapshot(app: string, path: string, filters: string) {
  const queryClient = useQueryClient()
  const key = useMemo(() => pageQueryKey(app, path, filters), [app, path, filters])
  const readPage = useCallback(
    () => readPageSnapshot(app, path, filters),
    [app, path, filters],
  )
  const snapshot = useQuery({
    queryKey: key,
    queryFn: readPage,
    // Keep focus while filtering, and on the month arrows of a calendar. Other
    // query changes can give the same path different actions, which must leave
    // the screen at once.
    placeholderData: (previous, query) => {
      if (query?.queryKey[1] !== app || query.queryKey[2] !== path) return
      const before = new URLSearchParams(query.queryKey[3])
      const after = new URLSearchParams(filters)
      const names = (previous?.filters ?? []).map((field) => field.name)
      for (const name of [...names, 'month']) {
        before.delete(name)
        after.delete(name)
      }
      return before.toString() === after.toString() ? previous : undefined
    },
    // Actions invalidate only open pages. A background refetch on return
    // could land after a newer numbered read and overwrite it.
    staleTime: Infinity,
    refetchOnMount: false,
  })

  const [failure, setFailure] = useState<{ key: typeof key; error: unknown }>()
  const lastReadId = useRef(0)
  const pendingReads = useRef(new Map<string, number>())
  const reread = useCallback(async (subject?: Follows) => {
    // A filter can show the previous page during the first read for its own key.
    const current = queryClient.getQueryData<PageSnapshot>(key)
    if (!current) return
    const pending = pendingReads.current
    let target = WHOLE_PAGE
    if (subject && !pageWatches(current, subject)) {
      target = subjectIdentity(subject)
    }
    const readId = ++lastReadId.current
    pending.set(target, readId)
    let lastError: unknown
    for (const wait of REFRESH_WAITS) {
      if (wait) await new Promise((resume) => setTimeout(resume, wait))
      if (pending.get(target) !== readId) return
      let fresh: PageSnapshot
      try {
        fresh = await readPage()
      } catch (error) {
        lastError = error
        continue
      }
      if (pending.get(target) !== readId) return
      // Every read returns the whole page. While the page needs a full
      // refresh, a newer subject read can supply it first.
      const previous = queryClient.getQueryData<PageSnapshot>(key)
      let next = fresh
      if (subject && previous && !pending.has(WHOLE_PAGE)) {
        next = mergeRegions(previous, fresh, subject)
      }
      pending.delete(target)
      if (next === fresh) {
        for (const [name, pendingId] of pending) {
          if (pendingId < readId) pending.delete(name)
        }
      }
      queryClient.setQueryData(key, next)
      setFailure(undefined)
      // A snapshot can open, change, or close a gate on a run this page
      // already shows, so the gates read themselves again.
      void queryClient.invalidateQueries({ queryKey: ['gate'] })
      if (subject) refreshInbox(queryClient)
      return
    }
    if (pending.get(target) === readId) {
      pending.delete(target)
      if (!subject) throw lastError
    }
  }, [key, queryClient, readPage])

  const refresh = useCallback(() => {
    void reread().catch((error: unknown) => setFailure({ key, error }))
  }, [key, reread])

  useEffect(() => {
    const pending = pendingReads.current
    refresh()
    return () => pending.clear()
  }, [refresh])

  // Another person can answer a question that the row lists, and no stream of the
  // row reports it.
  const isRefreshedWithDock = snapshot.data?.isRefreshedWithDock || !!snapshot.data?.questionLinks?.length
  useEffect(() => {
    if (!isRefreshedWithDock) return
    const cache = queryClient.getQueryCache()
    return cache.subscribe((event) => {
      // The first dock read can finish just after the page opens.
      if (
        event.type === 'updated' &&
        event.action.type === 'success' &&
        event.query === cache.find(inboxWaitingQuery) &&
        event.query.state.dataUpdateCount > 1
      ) {
        refresh()
      }
    })
  }, [isRefreshedWithDock, queryClient, refresh])

  // A form with cached values could overwrite a later change.
  const hasCachedPage = snapshot.data && !snapshot.isPlaceholderData && !snapshot.isFetchedAfterMount
  const needsFreshRead = hasCachedPage && (!!snapshot.data.editForm || formsNeedFreshValues(snapshot.data.blocks))
  const refreshError = failure?.key === key ? failure.error : undefined
  // The row of a cached page can be deleted, and then the page has nothing true to show.
  const isDeleted = isNotFound(refreshError)
  const hasRefreshFailed = !!refreshError && (needsFreshRead || isDeleted)
  // A failed read keeps the page that the person already sees, unless the row is gone.
  const data = needsFreshRead || isDeleted || isNotFound(snapshot.error) ? undefined : snapshot.data
  return {
    data,
    cached: needsFreshRead ? snapshot.data : undefined,
    isLoading: snapshot.isLoading || (needsFreshRead && !hasRefreshFailed),
    isError: hasRefreshFailed || (snapshot.isError && !data),
    error: hasRefreshFailed ? refreshError : snapshot.error,
    reread,
    refresh,
    retry() {
      if (isDeleted) {
        // The cached page shows a deleted row, so the error stays until a read gives the page.
        refresh()
      } else if (hasRefreshFailed) {
        setFailure(undefined)
        refresh()
      } else {
        void snapshot.refetch()
      }
    },
  }
}

function contents(blocks: Block[]): Block[] {
  return blocks.flatMap(block => [
    block, ...contents(childBlocks(block) ?? []),
    ...('controls' in block ? contents(block.controls) : []),
  ])
}

function EditPage({ snapshot }: { snapshot: PageSnapshot }) {
  const blocks = contents(snapshot.blocks)
  const history = blocks.filter(block => block.block === 'subject_activity')
  const remove = blocks.filter(block => block.block === 'action' && snapshot.forms?.[block.operation]?.kind === 'remove')
  const boxes = snapshot.editBoxes ?? []
  const work = boxes.find(block => block.block === 'gate_controls')
  // A missing connection on the page can be unrelated to the failure. Join the
  // messages only when the failure explicitly names the disconnected service.
  const failure = work?.status.state === 'failed' && work.status.failure?.replaceAll('_', ' ').toLowerCase()
  const notice = failure && boxes.find(block => block.block === 'callout' &&
    block.title.endsWith(' is not connected') && failure.includes(block.title.toLowerCase()))
  const joined = work && notice && notice.block === 'callout' && <WorkflowFailure status={work.status}
    first="connect" inputs={<p>{notice.text}</p>} change={<Controls controls={notice.controls} />} />
  return <>
    <div className="dui-edit">
      <div className="dui-edit-main">
        {joined}
        <Blocks blocks={joined ? boxes.filter(block => block !== work && block !== notice) : boxes} />
        <Blocks blocks={[snapshot.editForm!]} />
      </div>
      {!!snapshot.editAside?.length && <aside className="dui-edit-aside">
        <h2 className="dui-section-title">Cannot be edited here</h2>
        <Blocks blocks={snapshot.editAside} />
      </aside>}
    </div>
    {!!history.length && <details className="dui-form-fold">
      <summary>What happened</summary>
      <Blocks blocks={history} />
    </details>}
    <Blocks blocks={remove} />
  </>
}

export function AppPage({ app, page }: { app: string; page: string }) {
  const { path: rawPath, search, base } = useRawLocation()
  const location = rawPath.slice(base.length)
  const query = new URLSearchParams(search)
  const run = query.get('run')
  const parkedAt = query.get('parkedAt')
  const target = run && parkedAt ? { run, parkedAt } : undefined
  const [formActionsElement, setFormActionsElement] = useState<HTMLDivElement | null>(null)
  const [extraActionsElement, setExtraActionsElement] = useState<HTMLDivElement | null>(null)
  const roster = useQuery({ queryKey: ['apps'], queryFn: api.listApps, staleTime: 60_000 })
  const installed = roster.data?.find((entry) => entry.name === app)
  const label = appLabel(app)
  const pages = installed?.pages ?? []
  const operations = installed?.operations ?? []
  const path = location.slice(`/${app}`.length)
  const filters = pageFilterSearch(search)
  const snapshot = usePageSnapshot(app, path, filters)
  const currentSubject = snapshot.data?.status?.subject
  const selection = useQuery({
    queryKey: ['run', run],
    queryFn: () => api.getRun(run!),
    enabled: !!run && !!currentSubject,
    retry: false,
    refetchInterval: ({ state }) => (state.data && isActiveRun(state.data.run) ? 2_000 : false),
  })

  // Keep the draft mounted when the first row arrives and the button moves to the header.
  const [dialog, setDialog] = useState<{ location: string; action: Action; options: FormOptions } | null>(null)
  const isEditing = query.get('edit') === '1'
  const wasEditing = useRef(isEditing)
  const { refresh } = snapshot
  // Edit keeps the page on screen, and the values on it can be old. The inputs that the
  // person has not changed take the values of a new read.
  useEffect(() => {
    if (isEditing && !wasEditing.current) refresh()
    wasEditing.current = isEditing
  }, [isEditing, refresh])

  const followed = useMemo(
    () => (snapshot.data ? followedSubjects(snapshot.data) : []),
    [snapshot.data],
  )

  const current = pages.find((entry) => entry.name === page)
  const root = pages.find((entry) => entry.name === current?.parent) ?? current
  // A page shows its family's tabs only when it is one of them. A
  // parameterized child is a detail page, so it gets the parent link instead.
  const family = root ? tabsFor(pages, root) : []
  let tabs = family.some((tab) => tab.name === page) ? family : []
  const counts = snapshot.data?.tabCounts
  if (counts && snapshot.data?.activityTab !== undefined) {
    const activity = snapshot.data?.activityTab
    tabs = !activity && !current?.parent && Object.keys(counts).length < 2 ? [] :
      tabs.filter((tab) => tab === root || tab.name === activity || tab.name in counts)
  }
  const parent = current && isDetail(pages, current) ? parentOf(pages, current) : undefined
  const openedTab = useContext(OpenedTabContext)
  let backLink: Tab | undefined
  if (parent) {
    const href = hrefUnder(location, parent)
    // A parent that is no tab is closer to this page than the tab, so its link stays.
    const parentTab = tabAt(installed?.navigation ?? [], pages, href)
    backLink = parentTab && openedTab ? openedTab : { href, label: parent.label }
  }
  const chrome = { app, page, location, back: backLink, root, tabs }
  const [, navigate] = useLocation()
  const { showMessage } = useContext(ActionMessageContext)
  const appPath = useContext(AppPathContext)
  const solo = installed?.hasAppFile && appPath

  if (snapshot.isLoading) {
    const cached = snapshot.cached
    const form = cached?.forms && (isEditing ? cached.editForm : listForms(cached.blocks)[0])
    if (form && cached) return <Page inset className="dui-page">
      <h1 className="dui-title">{isEditing ? 'Edit ' + (cached.editTitle || cached.title) : cached.title}</h1>
      <div className="dui-form" aria-busy="true">
        {form.fields.map(field => <div key={field.label} className="dui-field">
          <div className="dui-field-label">{field.label}</div>
          <div className="dui-skeleton-row" aria-hidden><span /></div>
        </div>)}
      </div>
    </Page>
    return (
      <Page inset className="dui-page">
        {!!pages.length && <PageChrome {...chrome} />}
        <div aria-busy="true">
          <span className="dim">Loading {current?.name.startsWith('list:') ? 'list' : label}</span>
          <div className="dui-skeleton-row" aria-hidden="true"><span /><span /><span /></div>
        </div>
      </Page>
    )
  }
  if (snapshot.isError || !snapshot.data) {
    const list = root?.subjectType && pages.find((entry) => entry.name === `list:${root.subjectType}`)
    const back = list && { href: list.path, label: `Go to ${list.label}` }
    if (isNotFound(snapshot.error)) {
      const detail = snapshot.error.detail
      const title = typeof detail === 'string' && detail.startsWith('This ') ? detail : 'This page is not here'
      return appError(title, 'It may have been removed, or you may not have access to it.', () => snapshot.retry(), 'missing', back || undefined)
    }
    if (snapshot.error instanceof ApiError && snapshot.error.status === 403) {
      return appError('You cannot see this', `Ask an admin to add you to a team that uses ${label}.`, () => snapshot.retry(), 'locked',
        installed?.hasAppFile ? { href: '/', label: 'Open Inbox' } : undefined, installed?.hasAppFile ? label : undefined)
    }
    return appError('This page did not load', 'Druks could not read it. Try again.', () => snapshot.retry(), 'failed', back || undefined)
  }

  const operation = query.get('edit')
  const settings = operation ? snapshot.data.forms?.[operation] : undefined
  const selected = settings && contents([
    ...snapshot.data.controls.flatMap((item): Block[] => item.block === 'menu' ? item.controls : [item]),
    ...snapshot.data.blocks,
  ]).find(block => block.block === 'action' && block.operation === operation)
  const action = selected?.block === 'action' && selected.fields.length ? selected : undefined
  const options = action && settings?.page ? settings : undefined
  // A refresh can take the button away, and the form that it opened stays.
  let openForm = dialog?.location === location ? dialog : null
  if (action && settings && !options) openForm = { location, action, options: settings }
  const back = location + (filters ? '?' + filters : '') + window.location.hash
  const shown: PageSnapshot = options ? {
    ...snapshot.data, title: options.title!, description: options.description || '',
    parents: [...snapshot.data.parents ?? [], { block: 'link', url: back, page: '', label: snapshot.data.title, arguments: {}, subject: null }],
    controls: [], tabCounts: undefined, status: null, image: undefined, external: undefined,
  } : snapshot.data
  let editHref
  let cancelHref
  // A form whose Save opens another page adds a thing. It has no read state.
  if (snapshot.data.editForm ? isEditing : listForms(snapshot.data.blocks).some((form) => form.layout === 'inplace' && !form.action.link)) {
    if (isEditing) {
      query.delete('edit')
      const address = query.size ? `${location}?${query}` : location
      cancelHref = address + window.location.hash
    } else {
      query.set('edit', '1')
      editHref = `${location}?${query}${window.location.hash}`
    }
  }

  const editing = isEditing && snapshot.data.editForm
  const noticesInDialog = openForm?.action.fields.flatMap(field => {
    const input = openForm.options.inputs[field.name]
    return field.isRequired && input && disconnected(field, input) ? [input.service + ' is not connected'] : []
  })
  const blocks = options ? [] : editing ? [editing] : snapshot.data.blocks.filter(block =>
    block.block !== 'callout' || !noticesInDialog?.includes(block.title))
  const pageFilters = editing || options ? [] : snapshot.data.filters
  const splitAt = blocks.findIndex((block) => !['callout', 'gate_controls', 'metrics', 'list'].includes(block.block) &&
    !(block.block === 'section' && block.name === 'short_questions'))
  const beforeTabs = !editing && (counts || snapshot.data.listPlural || installed?.hasAppFile && pageFilters?.length) ? blocks.slice(0, splitAt < 0 ? blocks.length : splitAt) : []
  const isSplit = hasSplit(blocks)
  const hasMetricsAboveFilters = !beforeTabs.length && blocks[0]?.block === 'metrics' && !!pageFilters?.length
  let kind: 'row' | 'overview' | undefined
  if (counts || current?.subjectType) kind = 'row'
  else if (snapshot.data.overview || page === 'app:overview') kind = 'overview'
  const narrow = !installed?.hasAppFile && !kind && !tabs.length && !pageFilters?.length && !snapshot.data.previews?.length &&
    blocks.length > 0 && blocks.every(isReadingBlock)
  const inPath = !!shown.parents?.length
  const menu = solo && <details className="dui-app-menu" onBlur={(event) => {
    if (!event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false
  }} onKeyDown={(event) => {
    if (event.key === 'Escape') {
      event.currentTarget.open = false
      event.currentTarget.querySelector('summary')?.focus()
    }
  }}>
    <summary className="druks-button druks-button--quiet" aria-label={inPath ? label : 'App menu'}>{inPath && label}<Ellipsis aria-hidden="true" /></summary>
    <div className="dui-menu">{!inPath && solo.home}{solo.controls}</div>
  </details>
  const range = snapshot.data.chartOptions?.range
  const filterBar = pageFilters?.length || range ? <PageFilters fields={pageFilters ?? []} range={range} /> : null
  const inlineView = snapshot.data.calendarOptions || counts && tabs.length === 0
  const { questionLinks = [], status } = snapshot.data
  const statusRun = status?.status
  let selectedDetail: RunDetail | undefined
  let isSelectionUnavailable = false
  let hasSelectionFailed = false
  if (run && currentSubject) {
    const { data, error } = selection
    if (
      data?.run.app === app &&
      data.subject?.app === currentSubject.subjectApp &&
      data.subject.type === currentSubject.subjectType && data.subject.id === currentSubject.subjectId
    ) {
      selectedDetail = data
    } else if (data || isNotFound(error)) {
      isSelectionUnavailable = true
    } else {
      // A read that got no answer says nothing about the run.
      hasSelectionFailed = !!error
    }
  }
  // The page of an App file stops the work from its working box and from the question of
  // the reader. Its header offers the stop only for a question that waits for someone else.
  const stopsInPlace = !!installed?.hasAppFile && !!statusRun &&
    (workState(statusRun) === 'working' || (!!statusRun.gate && !statusRun.waitingFor))
  // An address with a run leaves the stop to the selection.
  const cancellableRun = !run && statusRun && isActiveRun(statusRun) && !stopsInPlace ? statusRun.run : null
  const heading = (
    <>
      <PageChrome
        {...chrome}
        snapshot={shown}
        tabs={options ? [] : tabs}
        beforeTabs={<Blocks blocks={beforeTabs} />}
        menu={!inPath && menu}
        cancellableRun={cancellableRun}
        setFormActionsElement={setFormActionsElement}
        setExtraActionsElement={setExtraActionsElement}
      />
      {hasMetricsAboveFilters && <Blocks blocks={blocks.slice(0, 1)} />}
      {!inlineView && filterBar}
    </>
  )
  const questionIndex = questionLinks.findIndex(({ subject }) =>
    !!subject && !!currentSubject && subjectIdentity(subject) === subjectIdentity(currentSubject),
  )
  let question
  if (questionIndex >= 0) {
    const previous = questionLinks[questionIndex - 1]
    const next = questionLinks[questionIndex + 1]
    // After the last question, an earlier row that the person passed still waits.
    const otherPaths = [...questionLinks.slice(questionIndex + 1), ...questionLinks.slice(0, questionIndex)]
      .map((link) => hrefForLink(link, app, pages))
    question = {
      position: questionIndex + 1,
      total: questionLinks.length,
      previous: previous && hrefForLink(previous, app, pages),
      next: next && hrefForLink(next, app, pages),
      async onAnswer(message: string) {
        // Another person can have answered a row of the list since the read of this page.
        let waitingPath
        for (const otherPath of otherPaths) {
          const otherPage = await api.readPage(app, otherPath.slice(`/${app}`.length)).catch(() => undefined)
          if (otherPage?.questionLinks?.length) {
            waitingPath = otherPath
            break
          }
        }
        // The person can be on another page by now, and that page stays open.
        if (window.location.pathname !== rawPath) return
        const sent: ActionMessage = { role: message.includes(' is not valid:') ? 'alert' : 'status', text: message }
        // Another page would discard what the person typed in the form of this row.
        if (new URLSearchParams(window.location.search).get('edit') === '1') {
          // The person opened Edit after the answer, so the address is a new one.
          showMessage(sent, location + window.location.search)
          return
        }
        const destination = waitingPath ?? appHome(app)
        navigate(destination)
        showMessage(waitingPath ? { ...sent, text: message + ' Another question is below.' } : sent, destination)
      },
    }
  }

  return (
    <AppSurface
      key={path}
      fallback={(clear) =>
        appError('This page did not load', 'Druks could not read it. Try again.', () => {
          clear()
          snapshot.retry()
        })
      }
    >
      {followed.map((subject) => (
        <SubjectStream
          key={subjectIdentity(subject)}
          app={app}
          subject={subject}
          onSnapshot={snapshot.reread}
          // A read of one region keeps the page when the row is deleted, so the whole page reads.
          onGone={snapshot.refresh}
        />
      ))}
      <PagesContext.Provider
        value={{
          app, pages, operations, openDialog: (action, options) => setDialog({ location, action, options }),
          target, formActionsElement, extraActionsElement, editHref, cancelHref, question,
          previews: snapshot.data.previews, icon: installed?.icon,
          isOnPage: true, manifest: installed?.hasAppFile, snapshot: snapshot.data, refresh,
          listPlural: snapshot.data.listPlural, inlineFilters: inlineView && filterBar,
        }}
      >
        <AppPathContext.Provider value={solo ? null : appPath}>
          <Page
            inset
            kind={kind}
            parents={shown.parents}
            pathMenu={inPath && menu}
            scroll={isSplit ? 'internal' : 'page'}
            className={isSplit ? 'dui-page dui-page-split' : narrow ? 'dui-page dui-page-narrow' : installed?.hasAppFile ? 'dui-page dui-generated' : 'dui-page'}
            header={isSplit ? heading : undefined}
          >
            {!isSplit && heading}
            {openForm && <GeneratedForm action={openForm.action} fields={openForm.action.fields} options={openForm.options}
              onDismiss={() => { if (dialog) setDialog(null); else navigate(back, { replace: true }) }} />}
            {target && !gateRuns(snapshot.data.blocks).includes(target.run) && (
              <p role="alert">This input request is unavailable. Return to the Inbox to open the current request.</p>
            )}
            {/* A decision link reports its own missing request. */}
            {isSelectionUnavailable && !target && <p role="alert">This run is unavailable.</p>}
            {hasSelectionFailed && !target && (
              <p role="alert">
                Druks could not read this run.{' '}
                <button type="button" className="druks-button" onClick={() => void selection.refetch()}>
                  Try again
                </button>
              </p>
            )}
            {selectedDetail && (
              <SelectedRun
                key={selectedDetail.run.id}
                detail={selectedDetail}
                canRetry={statusRun?.run === run ? statusRun.canRetry : true}
                hasFailureCard={gateStatuses(blocks).some((shown) => shown.run === run && workState(shown) === 'stopped')}
                hasStop={stopsInPlace && statusRun?.run === run}
              />
            )}
            {options && action ? <GeneratedForm action={action} options={options} fields={action.fields} cancelHref={back} /> :
              editing && snapshot.data.forms ? <EditPage snapshot={snapshot.data} /> :
                <Blocks blocks={hasMetricsAboveFilters ? blocks.slice(1) : blocks.slice(beforeTabs.length)} />}
            {!options && snapshot.data.overview && snapshot.data.description && (
              <section className="dui-section dui-phone-about">
                <h2 className="dui-section-title">About this app</h2>
                <p className="dui-text">{snapshot.data.description}</p>
              </section>
            )}
            {!options && snapshot.data.follows?.subjectId && <TimelineLink subject={snapshot.data.follows} />}
          </Page>
        </AppPathContext.Provider>
      </PagesContext.Provider>
    </AppSurface>
  )
}

/** The pages of ``app`` from the roster, for its blocks outside its own pages. Blocks with
 * no app have no pages. */
export function AppPagesProvider({ app, path, children }: { app?: string | null; path?: string; children: ReactNode }) {
  const roster = useQuery({ queryKey: ['apps'], queryFn: api.listApps, staleTime: 60_000 })
  const installed = roster.data?.find((entry) => entry.name === app)
  return (
    <PagesContext.Provider
      value={{ app: app ?? '', icon: installed?.icon, manifest: installed?.hasAppFile, pages: installed?.pages ?? [], operations: installed?.operations ?? [], path }}
    >
      {children}
    </PagesContext.Provider>
  )
}

// Every page about one subject reaches that subject's own page, where the
// timeline of its runs lives.
function TimelineLink({ subject }: { subject: Follows }) {
  const label = `Everything Druks did about this ${subject.subjectType.replaceAll('_', ' ')}`
  return (
    <LinkControl
      link={{ block: 'link', label, page: '', arguments: {}, url: '', subject }}
    />
  )
}

/** The run that the address names: what it gave, why it stopped, or that it goes on.
 * A failure and a stop that the page has already are not shown again. */
function SelectedRun({ detail, canRetry, hasFailureCard, hasStop }: {
  detail: RunDetail
  /** Whether the person can start the run again, when it failed. */
  canRetry: boolean
  hasFailureCard: boolean
  /** Whether the page offers to stop this run in another place. */
  hasStop: boolean
}) {
  const { timezone } = useFormatters()
  const { id, label, state, failure = null, gate, updatedAt } = detail.run
  if (state === 'finished') {
    return (
      <section className="dui-section dui-selected-run" aria-label={label}>
        <div className="dui-section-head">
          <h2 className="dui-section-title">{label}</h2>
          <span className="dim">Finished <time dateTime={updatedAt}>{pageTime(updatedAt, timezone, true)}</time></span>
        </div>
        <RunResults detail={detail} />
      </section>
    )
  }
  // The gate of a run is current only while the run is parked.
  if (workState({ state, gate: null }) === 'stopped') {
    if (hasFailureCard) return null
    return <WorkflowFailure status={{ run: id, label, state, failure, canRetry: state === 'failed' && canRetry, finishedAt: updatedAt }} />
  }
  if (hasStop) return null
  return <Busy run={id} label={label} waits={state === 'parked' && !!gate}
    phase={state === 'scheduled' ? state : detail.phase} until={detail.phaseEndsAt} />
}

// The frame a page wears whether or not its body has arrived: where it sits,
// what it is called, and the tabs beside it.
function PageChrome({
  app,
  page,
  location,
  back,
  root,
  tabs,
  snapshot,
  menu,
  beforeTabs,
  cancellableRun,
  setFormActionsElement,
  setExtraActionsElement,
}: {
  app: string
  page: string
  location: string
  back?: Tab
  root?: PageEntry
  tabs: PageEntry[]
  snapshot?: PageSnapshot
  menu?: ReactNode
  beforeTabs?: ReactNode
  /** The active run of the row, when the header offers to cancel it. */
  cancellableRun?: string | null
  setFormActionsElement?: (element: HTMLDivElement | null) => void
  setExtraActionsElement?: (element: HTMLDivElement | null) => void
}) {
  // The title is the app's to compute, so it is held rather than
  // guessed: a page label would show the wrong words first.
  const { title: original = '…', editTitle, description: line, controls, status, parents, tabCounts } = snapshot ?? {}
  const { editHref, cancelHref, manifest } = useContext(PagesContext)
  const editing = manifest && cancelHref
  const name = editing && editTitle || original
  const title = editing ? `Edit ${name}` : name
  const description = editing && editTitle ? original : line
  const long = title.length > 80 || /\S{29}/u.test(title)
  function tabLabel(tab: PageEntry) {
    const count = tabCounts?.[tab.name]
    return <>{tab.label}{count !== undefined && <> <small>{count}</small></>}</>
  }
  function tabLinks(root: PageEntry, picker = false) {
    return tabs.map((tab) => (
      <RouteLink
        key={tab.name}
        href={hrefUnder(location, root) + tab.path.slice(root.path.length)}
        className={picker ? undefined : 'druks-tab'}
        aria-current={tab.name === page ? 'page' : undefined}
        onClick={picker ? (event) => { event.currentTarget.closest('details')!.open = false } : undefined}
      >
        {tabLabel(tab)}
      </RouteLink>
    ))
  }
  return (
    <>
      {manifest && snapshot && <title>{title}</title>}
      {!parents?.length && back && (
        <RouteLink href={back.href} className="breadcrumb dui-parent">
          {back.label}
        </RouteLink>
      )}
      <div className="dui-page-head">
        {snapshot?.image && <img className="dui-row-mark" alt="" src={snapshot.image.url} />}
        <div className="dui-page-head-copy">
          <div className="dui-title-row">
            <h1 className="dui-title" data-long={long || undefined} data-loading={!snapshot || undefined}>{editing && 'Edit '}{manifest ? <TitleText text={name} /> : name}</h1>
            {tabCounts ? <>
              {status?.default && <Status status={{ label: status.default, tone: 'neutral' }} />}
              {status?.status?.gate && !status.status.waitingFor &&
                <Status status={{ label: questionWord(status.status.isApproval), tone: 'warning' }} />}
            </> : status && <SubjectStatus value={status} isInHeader />}
          </div>
          {description && (
            <p className="dui-description">
              {manifest ? <PlainText text={description} /> : description}
            </p>
          )}
          {snapshot?.external && <LinkControl link={snapshot.external} />}
          {!tabCounts && <WorkflowLine status={status?.status} />}
          {cancellableRun && <CancelRun key={cancellableRun} runId={cancellableRun} />}
        </div>
        <div className="dui-page-actions">
          {editHref && <RouteLink href={editHref} className="dui-action druks-button"><Pencil aria-hidden="true" />Edit</RouteLink>}
          {!cancelHref && controls && <Controls controls={controls} isInHeader />}
          <div className="dui-form-actions" ref={setExtraActionsElement} />
          {cancelHref && !snapshot?.forms && <RouteLink href={cancelHref} className="dui-action druks-button druks-button--quiet">Cancel</RouteLink>}
          <div className="dui-form-actions" ref={setFormActionsElement} />
          {menu}
        </div>
      </div>
      {beforeTabs}
      {!editing && tabs.length > 0 && root && (
        <nav className="druks-tabs dui-tabs" aria-label={`${appLabel(app)} page tabs`}>
          {tabs.length >= 5 && (
            <details
              key={page}
              className="dui-tab-picker"
              onBlur={(event) => {
                if (!event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false
              }}
              onKeyDown={(event) => {
                if (event.key === 'Escape') {
                  event.currentTarget.open = false
                  event.currentTarget.querySelector('summary')?.focus()
                }
              }}
            >
              <summary>
                <span>{tabLabel(tabs.find((tab) => tab.name === page)!)}</span>
                <span>{tabs.length} sections <ChevronDown size={16} aria-hidden="true" /></span>
              </summary>
              <div className="dui-menu">{tabLinks(root, true)}</div>
            </details>
          )}
          {tabLinks(root)}
        </nav>
      )}
    </>
  )
}

/** Page filters keep their values in the address. Radio groups form switches. */
function PageFilters({ fields, range }: { fields: Field[]; range?: string }) {
  const { path: rawPath, search, base } = useRawLocation()
  const location = rawPath.slice(base.length)
  const [, navigate] = useLocation()
  const values = Object.fromEntries(
    fields.map((field) => [field.name, 'value' in field ? (field.value ?? '') : '']),
  )
  return (
    <div className="dui-filters" aria-label="Filters">
      {!!fields.length && <Fields
        fields={fields}
        values={values}
        errors={{}}
        resets={{}}
        onChange={(name, value) => {
          const query = new URLSearchParams(search.startsWith('?') ? search.slice(1) : search)
          const next = String(value ?? '')
          if (next) query.set(name, next)
          else query.delete(name)
          navigate(query.size ? `${location}?${query}` : location, { replace: true })
        }}
      />}
      {range && <span className="dui-chart-range">{range}</span>}
    </div>
  )
}

function isReadingBlock(block: Block): boolean {
  if (block.block === 'section' || block.block === 'stack') return block.blocks.every(isReadingBlock)
  if (block.block === 'form') return block.layout !== 'inplace' || Boolean(block.action.link)
  return ['text', 'markdown', 'quote', 'divider', 'link', 'action'].includes(block.block)
}

function hasSplit(blocks: Block[]): boolean {
  const [sole] = blocks
  return blocks.length === 1 && sole?.block === 'columns' && sole.layout === 'split'
}

function isNotFound(error: unknown): error is ApiError {
  if (!(error instanceof ApiError)) return false
  if (error.status === 404) return true
  const problems = error.status === 422 && Array.isArray(error.detail) ? error.detail as { loc?: unknown[] }[] : []
  return problems.length > 0 && problems.every((problem) => problem.loc?.[0] === 'path')
}

function appError(
  title: string,
  detail: string,
  retry: () => void,
  kind: 'missing' | 'locked' | 'failed' = 'failed',
  back?: { href: string; label: string },
  appTitle?: string,
): ReactNode {
  const Icon = { missing: Search, locked: Lock, failed: TriangleAlert }[kind]
  return (
    <Page inset className="dui-page">
      {appTitle && <h1 className="dui-title">{appTitle}</h1>}
      <EmptyPanel
        title={title}
        mark={<Icon size={28} />}
        failed={kind === 'failed'}
        description={detail}
      >
        {(!back || kind === 'failed') && <Button variant="primary" onClick={retry}>Try again</Button>}
        {back && <RouteLink href={back.href} className={kind === 'failed' ? 'druks-button' : 'druks-button druks-button--primary'}>{back.label}</RouteLink>}
      </EmptyPanel>
    </Page>
  )
}
