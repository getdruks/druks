import { useId, useState } from 'react'

import type { Fact, Field, PageSnapshot } from '../api/types'
import { PostPreview, type PostFile } from './PostPreview'

/** The post on each account that the person picked in the add form, as the form is now. */
export function PostTabs({ posts, fields, values }: {
  posts: NonNullable<PageSnapshot['postFields']>
  fields: (Field | Fact)[]
  values: Record<string, unknown>
}) {
  const id = useId()
  const accounts = fields.flatMap((field) => {
    if (!('field' in field) || (field.field !== 'select' && field.field !== 'multi_select')) return []
    const post = posts.find((entry) => entry.account === field.name)
    if (!post) return []
    const selected = values[field.name]
    const network = post.network === 'facebook' ? 'Facebook' : 'Instagram'
    return field.options
      .filter(({ value }) => Array.isArray(selected) ? selected.includes(value) : selected === value)
      .map(({ value, label }) => ({ key: `${post.account}:${value}`, label, network, post }))
  })
  const [openKey, setOpenKey] = useState(accounts[0]?.key)
  const current = accounts.find(({ key }) => key === openKey) ?? accounts[0]
  if (openKey !== current?.key) setOpenKey(current?.key)

  function valueOf<T>(name: string | null) {
    return (name ? values[name] : null) as T | null
  }

  return (
    <aside className="dui-card dui-post-tabs" aria-labelledby={id}>
      <h2 className="dui-card-title" id={id}>Preview</h2>
      {current ? (
        <>
          <div className="druks-tabs" role="tablist" aria-label="Accounts">
            {accounts.map(({ key, label, network }, index) => (
              <button
                key={key}
                id={`${id}-${key}`}
                type="button"
                className="druks-tab"
                role="tab"
                aria-selected={key === openKey}
                aria-controls={`${id}-panel`}
                tabIndex={key === openKey ? 0 : -1}
                onClick={() => setOpenKey(key)}
                onKeyDown={(event) => {
                  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
                  event.preventDefault()
                  const step = event.key === 'ArrowLeft' ? -1 : 1
                  const next = accounts[(index + step + accounts.length) % accounts.length]!
                  setOpenKey(next.key)
                  document.getElementById(`${id}-${next.key}`)!.focus()
                }}
              >
                {network} · {label}
              </button>
            ))}
          </div>
          <div role="tabpanel" id={`${id}-panel`} aria-labelledby={`${id}-${openKey}`}>
            <PostPreview
              key={current.key}
              network={current.post.network}
              account={current.label}
              text={valueOf<string>(current.post.text) ?? ''}
              time={valueOf<string>(current.post.time)}
              file={valueOf<PostFile>(current.post.file)}
              cover={valueOf<PostFile>(current.post.cover)}
            />
          </div>
        </>
      ) : <p className="dim">Pick an account to see the post.</p>}
    </aside>
  )
}
