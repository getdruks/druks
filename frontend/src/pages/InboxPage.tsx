import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, Inbox } from 'lucide-react'
import { Fragment, useContext, useEffect, useState } from 'react'
import { Link } from 'wouter'

import { api } from '../api/client'
import type { App, InboxItem, InboxNotice } from '../api/types'
import { appHome, appLabel, getAppUI } from '../apps/registry'
import { Page } from '../components/Page'
import { GateControls } from '../druksui/GateControls'
import { LinkControl } from '../druksui/LinkControl'
import { PagesContext } from '../druksui/pages'
import { dashboardPoll, inboxQuery } from '../lib/dashboard'
import { calendarDaysSince } from '../lib/format'
import { subscriptionPlan } from '../lib/harnessDisplay'
import { useFormatters } from '../lib/preferences'
import { ActionMessageContext } from '../lib/shell'
import '../workflows.css'
import './InboxPage.css'

function itemId(item: InboxItem) {
  return 'run' in item ? item.run : item.id
}

function noticeText(notice: InboxNotice, timezone: string) {
  const message = { source: 'Druks', body: notice.body }
  if (notice.reason === 'browser.shared_profile_signed_out') {
    return {
      ...message,
      title: `Shared profile for ${notice.loginName} signed out`,
      action: 'Sign in again',
      heading: `Sign in to ${notice.loginName} again`,
      section: 'Browsers', sectionPath: '/browsers', page: notice.loginName,
      path: `/browsers/profiles/${notice.profileId}/login`, button: 'Open sign-in window',
    }
  }
  const plan = subscriptionPlan(notice.loginName)
  const providers = {
    ...message,
    section: 'Settings', sectionPath: '/settings', page: 'Providers',
    path: '/settings/providers', button: 'Open Providers',
  }
  if (notice.reason === 'subscription.disconnected') {
    return {
      ...providers,
      title: `${plan} subscription disconnected`,
      action: 'Reconnect the subscription',
      heading: `Reconnect your ${plan} subscription`,
    }
  }
  const day = new Date(notice.loginExpiresAt).toLocaleDateString('en-GB', {
    timeZone: timezone, day: 'numeric', month: 'short',
  })
  return {
    ...providers,
    title: `${plan} login expires on ${day}`,
    action: 'Sign in again',
    heading: `Sign in to ${plan} again`,
  }
}

export function InboxPage({ apps, active }: { apps?: App[], active: boolean }) {
  const inbox = useQuery({ ...inboxQuery, ...dashboardPoll })
  const client = useQueryClient()
  const { showMessage } = useContext(ActionMessageContext)
  const { timezone, absDay, clockTime, dayAndTime } = useFormatters()
  const [wide] = useState(() => window.matchMedia('(min-width: 900px)'))
  const [split, setSplit] = useState(wide.matches)
  useEffect(() => {
    const resize = () => setSplit(wide.matches)
    wide.addEventListener('change', resize)
    return () => wide.removeEventListener('change', resize)
  }, [wide])

  const items = inbox.data ?? []
  // When the open item leaves the list, open the item that took its place.
  const [open, setOpen] = useState<{ id: string, at: number }>()
  const picked = items.find((item) => itemId(item) === open?.id)
  const current = picked ?? (split ? items[Math.min(open?.at ?? 0, items.length - 1)] : undefined)
  const at = current ? items.indexOf(current) : -1
  if (current && (open?.id !== itemId(current) || open.at !== at)) {
    setOpen({ id: itemId(current), at })
  }
  const workflow = current && 'run' in current ? current : undefined
  const notice = current && 'reason' in current ? noticeText(current, timezone) : undefined
  const { mutate: markRead } = useMutation({
    mutationFn: api.markNotificationRead,
    onSuccess: (_, id) => {
      client.setQueryData<InboxItem[]>(inboxQuery.queryKey, (items) =>
        items?.map((item) => 'unreadNotification' in item && item.unreadNotification === id
          ? { ...item, unreadNotification: null } : item),
      )
      void client.invalidateQueries({ queryKey: ['notifications'] })
    },
  })
  const unread = active && current && 'unreadNotification' in current && current.unreadNotification
  useEffect(() => {
    if (unread) markRead(unread)
  }, [unread, markRead])

  const app = apps?.find(({ name }) => name === workflow?.app)
  const row = workflow?.app && workflow.subjectType && workflow.subjectId
    ? getAppUI(workflow.app)?.subjectPath?.(
        { type: workflow.subjectType, id: workflow.subjectId },
        { run: workflow.run, parkedAt: workflow.askedAt },
      )
    : undefined

  function onAnswer(answered: InboxItem, message: string) {
    client.setQueryData<InboxItem[]>(inboxQuery.queryKey, (items) =>
      items?.filter((item) => itemId(item) !== itemId(answered) || item.askedAt !== answered.askedAt),
    )
    showMessage({ role: 'status', text: message })
  }

  return (
    <Page inset>
      <header className="wf-detail-head">
        <div>
          <h1>Inbox</h1>
          <p>What needs you, what happened, and what is done.</p>
        </div>
      </header>
      {inbox.isPending && <p role="status">Loading Inbox…</p>}
      {inbox.isError && (
        <p role="alert">
          Could not read the Inbox. {inbox.error.message}{' '}
          <button className="druks-button" disabled={inbox.isFetching} onClick={() => void inbox.refetch()}>Retry</button>
        </p>
      )}
      {inbox.data && (
        <div className="ib">
          {(split || !current) && (
            <div>
              <div className="druks-tabs" role="tablist" aria-label="Inbox">
                <button className="druks-tab" role="tab" aria-selected="true" id="needs-you">
                  Needs you{items.length > 0 && <>{' '}<span className="ib-n">{items.length}</span></>}
                </button>
              </div>
              <div role="tabpanel" aria-labelledby="needs-you">
                {!items.length && split && <p className="dim">Nothing needs you.</p>}
                {items.map((item, index) => {
                  const chat = 'conversation' in item
                  const { source, title, action } = 'reason' in item ? noticeText(item, timezone) : {
                    source: chat ? 'Chat' : item.app ? appLabel(item.app) : 'Workflow',
                    title: item.title, action: chat ? 'Answer in Chat' : item.question,
                  }
                  const days = calendarDaysSince(new Date(item.askedAt), timezone)
                  const timestamp = dayAndTime(item.askedAt)
                  const when = days === 0 ? clockTime(item.askedAt) : days === 1 ? 'Yesterday' : timestamp.split(',')[0]
                  const content = (
                    <>
                      <span className="ib-src">
                        <span>{source}</span>
                        <time dateTime={item.askedAt} title={timestamp}>{when}</time>
                      </span>
                      <span className="ib-title">
                        {!chat && item.unreadNotification && <i className="ib-dot" aria-label="Not read" />}
                        {title}
                      </span>
                      <span className="ib-ask">{action}</span>
                    </>
                  )
                  const className = item === current ? 'ib-item on' : 'ib-item'
                  return chat ? (
                    <Link key={item.id} className={className} href={`/chat/${item.conversation}`}>{content}</Link>
                  ) : (
                    <button key={itemId(item)} className={className} aria-pressed={item === current} onClick={() => setOpen({ id: itemId(item), at: index })}>
                      {content}
                    </button>
                  )
                })}
              </div>
            </div>
          )}
          {current ? (
            <div className="ib-d" key={itemId(current)}>
              {!split && (
                <button className="druks-button druks-button--quiet druks-button--compact" onClick={() => setOpen(undefined)}>
                  <ArrowLeft size={16} aria-hidden="true" /> Back to the list
                </button>
              )}
              {notice && (
                <>
                  <div className="ib-top">
                    <nav className="nv-path" aria-label="Breadcrumb">
                      <Link href={notice.sectionPath}>{notice.section}</Link>
                      <span aria-hidden="true">/</span>
                      <Link href={notice.path}>{notice.page}</Link>
                    </nav>
                  </div>
                  <h2 className="ib-h">{notice.title}</h2>
                  <section className="dui-decision dui-question">
                    <header>
                      <h2>{notice.heading}</h2>
                      <time dateTime={current.askedAt}>
                        {calendarDaysSince(new Date(current.askedAt), timezone) === 0 ? 'today' : absDay(current.askedAt)}
                        {' '}{clockTime(current.askedAt)}
                      </time>
                    </header>
                    <p className="ib-body">{notice.body}</p>
                    <div className="review-controls">
                      <Link className="druks-button druks-button--primary" href={notice.path}>{notice.button}</Link>
                    </div>
                  </section>
                </>
              )}
              {'conversation' in current && (
                <>
                  <h2 className="ib-h">{current.title}</h2>
                  <Link className="druks-button" href={`/chat/${current.conversation}`}>Answer in Chat</Link>
                </>
              )}
              {'run' in current && (
                <PagesContext.Provider value={{
                  app: current.app ?? '', pages: app?.pages ?? [], operations: app?.operations ?? [],
                  question: { onAnswer: (message) => onAnswer(current, message) },
                }}>
                  <div className="ib-top">
                    <nav className="nv-path" aria-label="Breadcrumb">
                      {current.app && (
                        <>
                          <Link href={appHome(current.app)}>{appLabel(current.app)}</Link>
                          <span aria-hidden="true">/</span>
                        </>
                      )}
                      {current.parents.map((parent, index) => (
                        <Fragment key={index}>
                          <LinkControl link={parent} className="" />
                          <span aria-hidden="true">/</span>
                        </Fragment>
                      ))}
                      <Link href={row ?? `/runs/${current.run}`}>{current.title}</Link>
                    </nav>
                    <Link className="druks-button druks-button--compact" href={row ?? `/runs/${current.run}`}>
                      Open the {row && current.subjectLabel ? current.subjectLabel.toLowerCase() : 'workflow'}
                    </Link>
                  </div>
                  <GateControls key={current.askedAt} run={current.run} />
                </PagesContext.Provider>
              )}
            </div>
          ) : !items.length && (
            <div className="ib-none">
              <Inbox size={28} aria-hidden="true" />
              <h2>Nothing needs you</h2>
              <p>When a workflow or an agent asks you something, the question shows here, and you answer it here.</p>
              <div>
                <Link className="druks-button druks-button--primary" href="/workflows">Start a workflow</Link>
                <Link className="druks-button" href="/chat">Open Chat</Link>
              </div>
            </div>
          )}
        </div>
      )}
    </Page>
  )
}
