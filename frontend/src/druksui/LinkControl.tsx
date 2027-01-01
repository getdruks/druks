import { ArrowUpRight, Pencil, Plus } from 'lucide-react'
import { useContext } from 'react'
import { Link as RouteLink } from 'wouter'

import type { Link } from '../api/types'
import { hrefForLink, isServerHref, opensInNewTab, PagesContext } from './pages'

/** A control that navigates. It is a block of its own, or the link on a value,
    which shows the value's own text. A relative `url` stays in this tab; only
    an absolute http(s) URL is outbound. A `/api/` path is a server route, so it
    gets a full navigation instead of the router. A file opens in a new tab, and
    so does every server route from a page that a message shows. */
export function LinkControl({
  link,
  label = link.label,
  className = 'dui-link',
  onSelect,
}: {
  link: Link
  label?: string
  className?: string
  onSelect?: () => void
}) {
  const { app, pages, path } = useContext(PagesContext)
  const menuItem = onSelect ? { role: 'menuitem', tabIndex: -1, onClick: onSelect } : {}
  const href = hrefForLink(link, app, pages)
  if (opensInNewTab(link, href, path)) {
    return (
      <a
        {...menuItem}
        className={className}
        href={href}
        target="_blank"
        rel="noreferrer"
        title="Opens in a new tab"
        aria-label={`${label} (opens in a new tab)`}
      >
        {label}
        <ArrowUpRight className="dui-link-external" size={12} aria-hidden="true" />
      </a>
    )
  }
  if (isServerHref(href)) {
    return (
      <a {...menuItem} className={className} href={href}>
        {label}
      </a>
    )
  }
  if (href) {
    return (
      <RouteLink {...menuItem} href={href} className={className}>
        {link.arguments?.edit && className.includes('druks-button') && <Pencil aria-hidden="true" />}
        {link.tone === 'primary' && link.page.startsWith('add:') && <Plus aria-hidden="true" />}
        {label}
      </RouteLink>
    )
  }
  return (
    <span className={`${className} dui-link-broken`} title={`no page named ${link.page}`}>
      {label}
    </span>
  )
}
