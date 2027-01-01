import { Fragment, useContext, type ReactNode } from 'react'

import type { Link } from '../api/types'
import { MessageBar } from './MessageBar'
import { LinkControl } from '../druksui/LinkControl'
import { ActionMessageContext, AppPathContext } from '../lib/shell'

/**
 * Page — the shell every route renders its content inside.
 *
 * - ``scroll="page"`` (default): the page-shell itself scrolls; the
 *   whole page scrolls as a unit. Use ``position: sticky`` on a child
 *   if you want it pinned.
 * - ``scroll="internal"``: header is pinned outside the scrolling body;
 *   ``children`` scroll independently. Use for filters above a list or
 *   multi-pane cockpits.
 *
 * The ``header`` slot is non-shrinking in both apps (rides along with
 * the body in ``scroll="page"``, stays pinned in ``scroll="internal"``).
 */
interface PageProps {
  children: ReactNode
  /** Page-specific styling. Page owns width, gutters, and scrolling. */
  className?: string
  header?: ReactNode
  parents?: Link[]
  pathMenu?: ReactNode
  scroll?: 'page' | 'internal'
  /** Apply shared content spacing. Omit for full-width lists and split panes. */
  inset?: boolean
  /** The page of one row, or the Overview of an app. */
  kind?: 'row' | 'overview'
}

export function Page({
  children,
  className,
  header,
  parents = [],
  pathMenu,
  scroll = 'page',
  inset = false,
  kind,
}: PageProps) {
  const { message, showMessage } = useContext(ActionMessageContext)
  const appPath = useContext(AppPathContext)
  const cls = ['page-shell', className].filter(Boolean).join(' ')
  return (
    <div className={cls} data-scroll={scroll} data-inset={inset} data-kind={kind}>
      {message && <MessageBar message={message} onClose={() => showMessage(null)} />}
      {(appPath || parents.length > 0) && (
        <nav className="nv-path" aria-label="App path">
          {appPath?.home}
          {parents.map((link, index) => (
            <Fragment key={index}>
              {(appPath || index > 0) && <span aria-hidden="true"> / </span>}
              <LinkControl link={link} className="" />
            </Fragment>
          ))}
          {appPath?.controls}
          {pathMenu}
        </nav>
      )}
      {header !== undefined && <div className="page-shell-header">{header}</div>}
      <div className="page-shell-body">{children}</div>
    </div>
  )
}
