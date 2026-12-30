import { useEffect, type RefObject } from 'react'

/** Show a file that the person picked in an element, before the upload gives it an address. */
export function usePickedFile(element: RefObject<HTMLElement | null>, attribute: 'src' | 'poster', file: unknown) {
  useEffect(() => {
    if (!(file instanceof File)) return
    const shown = element.current!
    const url = URL.createObjectURL(file)
    shown.setAttribute(attribute, url)
    return () => {
      shown.removeAttribute(attribute)
      URL.revokeObjectURL(url)
    }
  }, [element, attribute, file])
}
