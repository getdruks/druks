import { CircleAlert, CircleCheck, X } from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'

import { useRawLocation } from '../lib/useRawLocation'
import { type ActionMessage, ActionMessageContext } from './pages'

export function ActionMessages({ children }: { children: ReactNode }) {
  const { path, base } = useRawLocation()
  const location = path.slice(base.length)
  const [message, setMessage] = useState<(ActionMessage & { path: string }) | null>(null)
  if (message && message.path !== location) setMessage(null)

  function showMessage(next: ActionMessage | null, destination = location) {
    setMessage(next && { ...next, path: destination })
  }

  return (
    <ActionMessageContext.Provider value={{ message, showMessage }}>
      {children}
    </ActionMessageContext.Provider>
  )
}

export function ActionBar({ message, onClose }: {
  message: ActionMessage
  onClose: () => void
}) {
  const bar = useRef<HTMLDivElement>(null)
  const Icon = message.role === 'alert' ? CircleAlert : CircleCheck
  const parts = message.text.split('**')
  useEffect(() => {
    bar.current?.scrollIntoView({ block: 'nearest' })
  }, [message])
  return (
    <div ref={bar} className="dui-action-bar" role={message.role}>
      <Icon size={18} aria-hidden="true" />
      <span>
        {parts.map((part, index) => {
          if (index % 2 === 0) return part
          if (index === parts.length - 1) return `**${part}`
          return <strong key={index}>{part}</strong>
        })}
      </span>
      <button type="button" aria-label="Close the message" onClick={onClose}>
        <X size={16} aria-hidden="true" />
      </button>
    </div>
  )
}
