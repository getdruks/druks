import { createContext, useEffect, useState } from 'react'

const SCREEN_KEY = 'druks:screen'

export const ScreenWakeLockContext = createContext<ReturnType<typeof useScreenWakeLock> | null>(null)

export function useScreenWakeLock() {
  const isSupported = Boolean(navigator.wakeLock)
  const [isEnabled, setIsEnabled] = useState(() => {
    try {
      return isSupported && localStorage.getItem(SCREEN_KEY) !== 'off'
    } catch {
      return isSupported
    }
  })
  const [isVisible, setIsVisible] = useState(document.visibilityState === 'visible')
  const [isActive, setIsActive] = useState(false)
  const [error, setError] = useState<string | null>(null)

  function keepScreenOn(on: boolean) {
    setIsEnabled(on)
    try {
      localStorage.setItem(SCREEN_KEY, on ? 'on' : 'off')
    } catch {
      // The browser can refuse storage. The choice then holds until the page closes.
    }
  }

  useEffect(() => {
    if (!isSupported) return
    function onStorage(event: StorageEvent) {
      if (event.key === SCREEN_KEY || event.key === null) setIsEnabled(event.newValue !== 'off')
    }
    function onVisibilityChange() {
      setIsVisible(document.visibilityState === 'visible')
    }
    window.addEventListener('storage', onStorage)
    document.addEventListener('visibilitychange', onVisibilityChange)
    return () => {
      window.removeEventListener('storage', onStorage)
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
  }, [isSupported])

  useEffect(() => {
    if (!isEnabled || !isVisible) return

    let cancelled = false
    let lock: WakeLockSentinel | undefined
    void navigator.wakeLock.request('screen').then(
      (sentinel) => {
        if (cancelled) {
          void sentinel.release()
          return
        }
        lock = sentinel
        setIsActive(true)
        sentinel.addEventListener('release', () => {
          if (!cancelled) setIsActive(false)
        })
      },
      (cause: unknown) => {
        if (!cancelled) setError(cause instanceof Error ? cause.message || cause.name : String(cause))
      },
    )
    return () => {
      cancelled = true
      void lock?.release()
      setIsActive(false)
      setError(null)
    }
  }, [isEnabled, isVisible])

  return { isSupported, isEnabled, keepScreenOn, isActive, error }
}
