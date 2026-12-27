import { X } from 'lucide-react'
import { useId, useLayoutEffect, useRef, type ComponentProps, type ReactNode } from 'react'

import { Button } from './Control'
// The dialog also has the classes of these two, and its own rules must come after theirs.
import '../agents.css'
import '../workflows.css'
import '../connectionControls.css'

export interface DialogProps {
  busy: boolean
  error?: string
  onClose: () => void
}

export function Dialog({ title, description, children, submit, onSubmit, disabled, danger, extra, busy, error, onClose, done }: DialogProps & {
  title: string; description?: string; children: ReactNode; submit?: string; onSubmit: () => void
  disabled?: boolean; danger?: boolean; extra?: ReactNode; done?: boolean
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const id = useId()
  useLayoutEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    dialog.showModal()
    // Only a dialog that closes gives the focus back.
    return () => dialog.close()
  }, [])
  return (
    <dialog ref={ref} className="druks-dialog agents-dialog agents-dialog--small wf-alarm connection-dialog"
      aria-labelledby={id} onCancel={event => { event.preventDefault(); if (!busy) onClose() }}>
      <header className="agents-dialog-head">
        <div><h2 id={id}>{title}</h2>{description && <p>{description}</p>}</div>
        <Button size="compact" variant="quiet" iconOnly aria-label="Close" disabled={busy} onClick={onClose}><X size={16} aria-hidden="true" /></Button>
      </header>
      <form className="agents-dialog-body" id={`${id}-form`} onSubmit={event => { event.preventDefault(); if (!busy && !disabled) onSubmit() }}>
        {children}
        {error && <p className="mcp-error" role="alert">{error}</p>}
      </form>
      <footer className="agents-dialog-foot">
        <div>{!done && <Button size="compact" variant="quiet" disabled={busy} onClick={onClose}>Cancel</Button>}{extra}</div>
        {submit && <Button size="compact" type="submit" form={`${id}-form`} variant={danger ? 'danger' : 'primary'} disabled={busy || disabled}>{submit}</Button>}
      </footer>
    </dialog>
  )
}

export function LinkButton(props: Omit<ComponentProps<'button'>, 'type' | 'className'>) {
  return <button {...props} type="button" className="druks-action-link" />
}

export function Setting({ title, description, children }: { title: string; description: string; children: ReactNode }) {
  return (
    <div className="nv-pref">
      <div><strong>{title}</strong><p>{description}</p></div>
      <div className="connection-value">{children}</div>
    </div>
  )
}
