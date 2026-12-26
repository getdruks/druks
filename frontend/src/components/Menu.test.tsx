import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { Menu } from './Menu'

afterEach(cleanup)

describe('Menu', () => {
  it('closes on a scroll that holds its anchor, and stays open on a scroll beside it', () => {
    render(
      <>
        <section aria-label="Editor">
          <button type="button">Model</button>
        </section>
        <section aria-label="Chat" />
      </>,
    )
    const onClose = vi.fn()
    render(
      <Menu anchor={screen.getByRole('button', { name: 'Model' })} onClose={onClose}>
        <button type="button" role="menuitem">Opus</button>
      </Menu>,
    )

    fireEvent.scroll(screen.getByRole('region', { name: 'Chat' }))
    expect(onClose).not.toHaveBeenCalled()
    fireEvent.scroll(document)
    expect(onClose).toHaveBeenCalledOnce()
  })

  it('keeps a wheel turn that the menu cannot scroll away from the page behind it', () => {
    render(<button type="button">Model</button>)
    render(
      <Menu anchor={screen.getByRole('button', { name: 'Model' })} onClose={vi.fn()}>
        <button type="button" role="menuitem">Opus</button>
      </Menu>,
    )
    const item = screen.getByRole('menuitem', { name: 'Opus' })

    expect(fireEvent.wheel(item, { deltaY: 100 })).toBe(false)
    const menu = item.parentElement!
    Object.defineProperties(menu, {
      scrollHeight: { configurable: true, value: 600 },
      clientHeight: { configurable: true, value: 300 },
      scrollTop: { configurable: true, value: 0 },
    })
    expect(fireEvent.wheel(item, { deltaY: 100 })).toBe(true)
    expect(fireEvent.wheel(item, { deltaY: -100 })).toBe(false)
  })
})
