import { useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react'

// Six lines of text at 14px and a line height of 1.6, with the gaps between paragraphs.
const TEXT_FOLD_HEIGHT = 152.4

/** A long text shows its first part and "Show more". The text stays open after the
 * press. */
export function FoldedText({ children }: { children: ReactNode }) {
  const textId = useId()
  const text = useRef<HTMLDivElement>(null)
  const [isLong, setIsLong] = useState(false)
  const [isOpen, setIsOpen] = useState(false)
  const isFolded = isLong && !isOpen

  // The text draws its links again on each render, so each render marks them again.
  useLayoutEffect(() => {
    if (isOpen) return
    const content = text.current!.firstElementChild!
    // A code block or a table that scrolls takes focus as a link does.
    const controls = content.querySelectorAll('a, pre, table')
    function measure() {
      const { top, height } = content.getBoundingClientRect()
      const isOverFold = height > TEXT_FOLD_HEIGHT
      setIsLong(isOverFold)
      // The keyboard must not reach a control that the fold hides.
      controls.forEach((control) => {
        const isHidden = isOverFold && control.getBoundingClientRect().bottom > top + TEXT_FOLD_HEIGHT
        control.toggleAttribute('inert', isHidden)
      })
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(content)
    return () => {
      observer.disconnect()
      controls.forEach((control) => control.removeAttribute('inert'))
    }
  })

  return (
    <>
      <div
        className="dui-card-markdown"
        id={textId}
        ref={text}
        tabIndex={-1}
        style={isFolded ? { maxHeight: TEXT_FOLD_HEIGHT, overflow: 'clip' } : undefined}
      >
        {children}
      </div>
      {isFolded && (
        <button
          type="button"
          className="druks-action-link dui-show-more"
          aria-controls={textId}
          aria-expanded={false}
          onClick={() => {
            setIsOpen(true)
            // The button goes away, and the focus would go with it.
            text.current!.focus({ preventScroll: true })
          }}
        >
          Show more
        </button>
      )}
    </>
  )
}
