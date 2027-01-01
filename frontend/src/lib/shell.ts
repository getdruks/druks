import { createContext, type ReactNode, type RefObject } from 'react'

import type { UnsavedForm } from '../components/settings'

export const UnsavedContext = createContext<RefObject<UnsavedForm | null> | null>(null)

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
