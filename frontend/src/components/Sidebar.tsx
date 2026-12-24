import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Menu, X } from 'lucide-react'
import { Link, useLocation } from 'wouter'

import brandLockup from '../foundation/brand-lockup.svg?raw'

const DESKTOP_QUERY = '(min-width: 650px)'

export function Sidebar({
  home,
  hasBrandName = true,
  children,
}: {
  home: string
  hasBrandName?: boolean
  children: ReactNode
}) {
  const [location] = useLocation()
  const [isDesktop, setIsDesktop] = useState(() => window.matchMedia(DESKTOP_QUERY).matches)
  const drawer = useRef<HTMLDialogElement>(null)
  const opener = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    if (drawer.current?.open) drawer.current.close('navigation')
  }, [location])

  useEffect(() => {
    const desktop = window.matchMedia(DESKTOP_QUERY)
    const updateIsDesktop = () => setIsDesktop(desktop.matches)
    desktop.addEventListener('change', updateIsDesktop)
    return () => desktop.removeEventListener('change', updateIsDesktop)
  }, [])

  const content = (
    <>
      <Link href={home} className="sidebar-brand brand-lockup" aria-label="Druks home">
        <span
          className={hasBrandName ? undefined : 'brand-mark'}
          aria-hidden="true"
          dangerouslySetInnerHTML={{ __html: brandLockup }}
        />
      </Link>
      {children}
    </>
  )

  if (isDesktop) return <aside className="sidebar" aria-label="Druks navigation">{content}</aside>

  return (
    <>
      <button
        ref={opener}
        type="button"
        className="navigation-toggle druks-button druks-button--icon-only"
        aria-label="Open navigation"
        aria-haspopup="dialog"
        onClick={() => {
          drawer.current!.returnValue = ''
          drawer.current!.showModal()
        }}
      >
        <Menu size={20} aria-hidden="true" />
      </button>
      <dialog
        ref={drawer}
        className="sidebar-drawer"
        aria-label="Druks navigation"
        onClose={(event) => {
          if (event.currentTarget.returnValue !== 'navigation' && !opener.current?.closest('[hidden]'))
            opener.current?.focus()
        }}
        onClick={(event) => {
          if (event.target === event.currentTarget) drawer.current?.close()
        }}
      >
        <div
          className="sidebar"
          onClick={(event) => {
            if ((event.target as Element).closest('a')) drawer.current?.close('navigation')
          }}
        >
          <button
            type="button"
            className="navigation-close druks-button druks-button--icon-only"
            aria-label="Close navigation"
            onClick={() => drawer.current?.close()}
          >
            <X size={20} aria-hidden="true" />
          </button>
          {content}
        </div>
      </dialog>
    </>
  )
}
