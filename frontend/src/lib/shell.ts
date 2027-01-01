import { createContext, type ReactNode } from 'react'

export const AppPathContext = createContext<{ home: ReactNode; controls: ReactNode } | null>(null)

export type ActionMessage = { role: 'status' | 'alert'; text: string; run?: string }

export const ActionMessageContext = createContext<{
  message: ActionMessage | null
  showMessage: (message: ActionMessage | null, destination?: string) => void
}>({
  message: null,
  showMessage() {
    throw new Error('An action needs ActionMessageProvider.')
  },
})
