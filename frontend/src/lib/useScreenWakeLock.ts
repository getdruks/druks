import { createContext, useEffect, useState } from 'react'

const SCREEN_KEY = 'druks:screen'

export const ScreenWakeLockContext = createContext<ReturnType<typeof useScreenWakeLock> | null>(null)

export function useScreenWakeLock() {
  const supported = Boolean(navigator.wakeLock)
  const [enabled, setEnabled] = useState(() => supported && localStorage.getItem(SCREEN_KEY) !== 'off')
  const [visible, setVisible] = useState(document.visibilityState === 'visible')
  const [active, setActive] = useState(false)
  const [error, setError] = useState<string | null>(null)

  function keepScreenOn(on: boolean) {
    localStorage.setItem(SCREEN_KEY, on ? 'on' : 'off')
    setEnabled(on)
  }

  useEffect(() => {
    if (!supported) return
    function onStorage(event: StorageEvent) {
      if (event.key === SCREEN_KEY || event.key === null) setEnabled(event.newValue !== 'off')
    }
    function onVisibilityChange() {
      setVisible(document.visibilityState === 'visible')
    }
    window.addEventListener('storage', onStorage)
    document.addEventListener('visibilitychange', onVisibilityChange)
    return () => {
      window.removeEventListener('storage', onStorage)
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
  }, [supported])

  useEffect(() => {
    if (!enabled || !visible) return

    let cancelled = false
    let lock: WakeLockSentinel | undefined
    void navigator.wakeLock.request('screen').then(
      (sentinel) => {
        if (cancelled) {
          void sentinel.release()
          return
        }
        lock = sentinel
        setActive(true)
        sentinel.addEventListener('release', () => {
          if (!cancelled) setActive(false)
        })
      },
      (cause: unknown) => {
        if (!cancelled) setError(cause instanceof Error ? cause.message || cause.name : String(cause))
      },
    )
    return () => {
      cancelled = true
      void lock?.release()
      setActive(false)
      setError(null)
    }
  }, [enabled, visible])

  return { supported, enabled, keepScreenOn, active, error }
}
