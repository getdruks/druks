import { LoaderCircle, Trash2, X } from 'lucide-react'
import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

export function ConfirmDialog({ title, children, cancel, label, onConfirm, onClose, removing, danger = true }: {
  title: string
  children?: ReactNode
  cancel: string
  label: string
  onConfirm: () => Promise<void> | void
  onClose: () => void
  removing?: boolean
  danger?: boolean
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const id = useId()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => { ref.current!.showModal() }, [])
  return createPortal(<dialog ref={ref} className="dui-dialog dui-confirm" data-small data-remove={removing || undefined} aria-labelledby={id}
    onCancel={event => {
      // React passes these to the dialog that holds this one, which would close it too.
      event.stopPropagation()
      if (busy) event.preventDefault()
    }} onClose={event => { event.stopPropagation(); onClose() }}>
    <div className="dui-dialog-head">
      {removing && <span className="dui-dialog-mark"><Trash2 size={20} aria-hidden /></span>}
      <h2 className="dui-dialog-title" data-long={title.length > 60 || undefined} id={id}>{title}</h2>
      <button type="button" className="druks-button druks-button--quiet druks-button--icon-only" aria-label="Close"
        disabled={busy} onClick={onClose}><X aria-hidden /></button>
    </div>
    {(children || error) && <div className="dui-dialog-body">
      {children}
      {error && <p className="dui-field-error" role="alert">{error}</p>}
    </div>}
    <div className="dui-form-submit">
      <button type="button" className={cancel === 'Keep editing' ? 'druks-button' : 'druks-button druks-button--quiet'}
        disabled={busy} onClick={onClose}>{cancel}</button>
      <button type="button" className={'druks-button druks-button--' + (danger ? 'danger' : 'primary')} disabled={busy} onClick={async () => {
        setBusy(true)
        try {
          await onConfirm()
        } catch (caught) {
          setBusy(false)
          setError(caught instanceof Error ? caught.message : 'Druks could not be reached. Try again.')
        }
      }}>{busy && <LoaderCircle aria-hidden className="dui-spin" />}
        {busy && removing ? 'Removing…' : label}</button>
    </div>
  </dialog>, document.body)
}
