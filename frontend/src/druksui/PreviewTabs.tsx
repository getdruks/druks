import { useId, type ReactNode } from 'react'

import type { AccountPreview, Fact, Field, FormPreview } from '../api/types'
import { listKeys, PREVIEWS, useOpenPreview } from './previews'

/** One tab for each account, named for its service and its account, and the panel of the
 * open one, ``current``, which holds ``children``. */
export function PreviewTabs({ previews, current, onOpen, className, children }: {
  previews: AccountPreview[]
  current: AccountPreview
  onOpen: (preview: AccountPreview) => void
  className?: string
  children: ReactNode
}) {
  const id = useId()
  const keys = listKeys(previews)
  return (
    <>
      <div className="druks-tabs dui-tabs" role="tablist" aria-label="Accounts">
        {previews.map((preview, index) => (
          <button
            key={keys[index]}
            id={`${id}-${index}`}
            type="button"
            className="druks-tab"
            role="tab"
            aria-selected={preview === current}
            aria-controls={`${id}-panel`}
            tabIndex={preview === current ? 0 : -1}
            onClick={() => onOpen(preview)}
            onKeyDown={(event) => {
              if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
              event.preventDefault()
              const step = event.key === 'ArrowLeft' ? -1 : 1
              const next = (index + step + previews.length) % previews.length
              onOpen(previews[next]!)
              document.getElementById(`${id}-${next}`)!.focus()
            }}
          >
            {PREVIEWS[preview.service]!.label} · {preview.account}
          </button>
        ))}
      </div>
      <div
        // A drawing starts again when another account opens.
        key={keys[previews.indexOf(current)]}
        role="tabpanel"
        id={`${id}-panel`}
        className={className}
        aria-labelledby={`${id}-${previews.indexOf(current)}`}
      >
        {children}
      </div>
    </>
  )
}

/** Accounts that publish the same post on one network share its drawing. */
export function PostFigure({ accounts, values, markdown, children }: {
  accounts: AccountPreview[]; values: Record<string, unknown>; markdown: boolean; children?: ReactNode
}) {
  const post = accounts[0]!
  const text = post.fields.text
  const shown = markdown && text ? {
    ...values,
    [text]: String(values[text] ?? '').replace(/^#{1,6} /gm, '').replace(/^[-*] /gm, '• ')
      .replace(/(\*\*|__|`|\*)(.+?)\1/g, '$2').replace(/\[([^\]]+)\]\(([^)]+)\)/g, '$1 ($2)'),
  } : values
  return <figure>
    {accounts.length > 1 && <figcaption>{PREVIEWS[post.service]!.label}
      {accounts.map(({ account }, i) => <span className="dui-chip" key={i}>{account}</span>)}
    </figcaption>}
    <AccountDrawing preview={post} values={shown} />
    {children}
  </figure>
}

/** ``preview`` as its service draws it, from ``values``, the values by the name of their field. */
function AccountDrawing({ preview, values }: { preview: AccountPreview; values: Record<string, unknown> }) {
  const { Preview } = PREVIEWS[preview.service]!
  const inputs = Object.entries(preview.fields).map(([input, field]) => [input, values[field]] as const)
  return <Preview account={preview.account} values={Object.fromEntries(inputs)} />
}

function hasValue(value: unknown) {
  return typeof value === 'string' ? Boolean(value.trim()) : Boolean(value)
}

/** Each account that the person picked in the add form, drawn from the form as it is now.
 * A drawing shows the first field of each input that has a value. */
export function PreviewCard({ previews, fields, values }: {
  previews: FormPreview[]
  fields: (Field | Fact)[]
  values: Record<string, unknown>
}) {
  const id = useId()
  // The shell draws only the accounts of a service that it has a drawing of.
  const drawn = previews.filter(({ service }) => PREVIEWS[service])
  const accounts = drawn.flatMap(({ service, field, inputs }) => {
    const options = fields.flatMap((one) => ('options' in one && one.name === field ? one.options : []))
    const filled = Object.entries(inputs).flatMap(([input, names]) => {
      const name = names.find((one) => hasValue(values[one]))
      return name ? [[input, name] as const] : []
    })
    return [values[field]].flat().filter(hasValue).map((picked): AccountPreview => ({
      service,
      account: options.find(({ value }) => value === picked)?.label ?? String(picked),
      fields: Object.fromEntries(filled),
    }))
  })
  const { current, open } = useOpenPreview(accounts)
  if (!drawn.length) return null
  return (
    <aside className="dui-card dui-preview-tabs" aria-labelledby={id}>
      <h2 className="dui-card-title" id={id}>Preview</h2>
      {current ? (
        <PreviewTabs previews={accounts} current={current} onOpen={open}>
          <AccountDrawing preview={current} values={values} />
        </PreviewTabs>
      ) : <p className="dim">Pick an account to see its preview.</p>}
    </aside>
  )
}
