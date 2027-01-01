import { CircleAlert, CircleCheck, X } from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Link } from 'wouter'

import { type ActionMessage, ActionMessageContext } from '../lib/shell'
import { useRawLocation } from '../lib/useRawLocation'

export function ActionMessageProvider({ children }: { children: ReactNode }) {
  const { path, search, base } = useRawLocation()
  // A message belongs to one address. Edit and Cancel differ only in the query.
  let address = path.slice(base.length)
  if (search) address += `?${search}`
  const [message, setMessage] = useState<(ActionMessage & { address: string }) | null>(null)
  if (message && message.address !== address) setMessage(null)

  function showMessage(next: ActionMessage | null, destination = address) {
    setMessage(next && { ...next, address: destination })
  }

  return (
    <ActionMessageContext.Provider value={{ message, showMessage }}>
      {children}
    </ActionMessageContext.Provider>
  )
}

/** The words that Druks says about an action, with the name between two asterisks in bold. */
export function MessageText({ text }: { text: string }) {
  const parts = text.split('**')
  return parts.map((part, index) => {
    if (index % 2 === 0) return part
    if (index === parts.length - 1) return `**${part}`
    return <strong key={index}>{part}</strong>
  })
}

export function MessageBar({ message, onClose }: {
  message: ActionMessage
  onClose: () => void
}) {
  const bar = useRef<HTMLDivElement>(null)
  const Icon = message.role === 'alert' ? CircleAlert : CircleCheck
  useEffect(() => {
    bar.current?.scrollIntoView({ block: 'nearest' })
  }, [message])
  return (
    <div ref={bar} className="message-bar" role={message.role}>
      <Icon size={18} aria-hidden="true" />
      <span><MessageText text={message.text} /></span>
      {message.run && <Link href={`/runs/${encodeURIComponent(message.run)}`}>Open</Link>}
      <button type="button" aria-label="Close the message" onClick={onClose}>
        <X size={16} aria-hidden="true" />
      </button>
    </div>
  )
}
