import { useState } from 'react'

export function BrowserScreenshot({ src, alt, linked }: { src: string; alt: string; linked?: boolean }) {
  const [missing, setMissing] = useState('')
  if (missing === src) return <small>Druks deleted this screenshot.</small>
  const image = <img src={src} alt={alt} onError={() => setMissing(src)} />
  return linked ? <a className="br-screenshot" href={src} target="_blank" rel="noreferrer">{image}</a> : image
}
