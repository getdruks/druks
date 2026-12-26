import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, Inbox } from 'lucide-react'
import { Fragment, useContext, useEffect, useState } from 'react'
import { Link } from 'wouter'

import { api } from '../api/client'
import type { App, InboxQuestion } from '../api/types'
import { appHome, appLabel, getAppUI } from '../apps/registry'
import { Page } from '../components/Page'
import { GateControls } from '../druksui/GateControls'
import { LinkControl } from '../druksui/LinkControl'
import { PagesContext } from '../druksui/pages'
import { dashboardPoll, inboxQuery } from '../lib/dashboard'
import { calendarDaysSince } from '../lib/format'
import { useFormatters } from '../lib/preferences'
import { ActionMessageContext } from '../lib/shell'
import '../workflows.css'
import './InboxPage.css'

function questionId(item: InboxQuestion) {
  return 'run' in item ? item.run : item.id
}

export function InboxPage({ apps }: { apps?: App[] }) {
  const inbox = useQuery({ ...inboxQuery, ...dashboardPoll })
  const client = useQueryClient()
  const { showMessage } = useContext(ActionMessageContext)
  const { timezone, clockTime, dayAndTime } = useFormatters()
  const [wide] = useState(() => window.matchMedia('(min-width: 900px)'))
  const [split, setSplit] = useState(wide.matches)
  useEffect(() => {
    const resize = () => setSplit(wide.matches)
    wide.addEventListener('change', resize)
    return () => wide.removeEventListener('change', resize)
  }, [wide])

  const items = inbox.data ?? []
  // The place of the open question stays with its id. When the question leaves the list,
  // the question that is then at that place opens.
  const [open, setOpen] = useState<{ id: string, at: number }>()
  const picked = items.find((item) => questionId(item) === open?.id)
  const current = picked ?? (split ? items[Math.min(open?.at ?? 0, items.length - 1)] : undefined)
  const at = current ? items.indexOf(current) : -1
  if (current && (open?.id !== questionId(current) || open.at !== at)) {
    setOpen({ id: questionId(current), at })
  }
  const workflow = current && 'run' in current ? current : undefined
  const { mutate: markRead } = useMutation({
    mutationFn: api.markNotificationRead,
    onSuccess: (_, id) => {
      client.setQueryData<InboxQuestion[]>(inboxQuery.queryKey, (questions) =>
        questions?.map((item) => 'run' in item && item.unreadNotification === id
          ? { ...item, unreadNotification: null } : item),
      )
      void client.invalidateQueries({ queryKey: ['notifications'] })
    },
  })
  const unread = workflow?.unreadNotification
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

  function onAnswer(answered: InboxQuestion, message: string) {
    client.setQueryData<InboxQuestion[]>(inboxQuery.queryKey, (questions) =>
      questions?.filter((item) => questionId(item) !== questionId(answered) || item.askedAt !== answered.askedAt),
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
                  const days = calendarDaysSince(new Date(item.askedAt), timezone)
                  const timestamp = dayAndTime(item.askedAt)
                  const when = days === 0 ? clockTime(item.askedAt) : days === 1 ? 'Yesterday' : timestamp.split(',')[0]
                  const content = (
                    <>
                      <span className="ib-src">
                        <span>{chat ? 'Chat' : item.app ? appLabel(item.app) : 'Workflow'}</span>
                        <time dateTime={item.askedAt} title={timestamp}>{when}</time>
                      </span>
                      <span className="ib-title">
                        {!chat && item.unreadNotification && <i className="ib-dot" aria-label="Not read" />}
                        {item.title}
                      </span>
                      <span className="ib-ask">{chat ? 'Answer in Chat' : item.question}</span>
                    </>
                  )
                  const className = item === current ? 'ib-item on' : 'ib-item'
                  return chat ? (
                    <Link key={item.id} className={className} href={`/chat/${item.conversation}`}>{content}</Link>
                  ) : (
                    <button key={item.run} className={className} aria-pressed={item === current} onClick={() => setOpen({ id: item.run, at: index })}>
                      {content}
                    </button>
                  )
                })}
              </div>
            </div>
          )}
          {current ? (
            <div className="ib-d" key={questionId(current)}>
              {!split && (
                <button className="druks-button druks-button--quiet druks-button--compact" onClick={() => setOpen(undefined)}>
                  <ArrowLeft size={16} aria-hidden="true" /> Back to the list
                </button>
              )}
              {'conversation' in current ? (
                <>
                  <h2 className="ib-h">{current.title}</h2>
                  <Link className="druks-button" href={`/chat/${current.conversation}`}>Answer in Chat</Link>
                </>
              ) : (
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
