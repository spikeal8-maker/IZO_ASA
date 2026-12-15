import { useEffect, useState } from 'react'
import { normalizePrivateMediaPath } from './videoSourceHandoff'

type Draft = {
  model?: string; modelId?: string; prompt?: string; mode?: string
  duration?: number; aspectRatio?: string; resolution?: string; quality?: string; generateAudio?: boolean
  tab?: string; ratio?: string; tier?: string; styleId?: string
  firstFrame?: string; lastFrame?: string; references?: string[]; studio?: boolean
}

const key = (area: string, account: string) => 'izo.flow.v1.' + area + '.' + encodeURIComponent(account)

export function clearForeignFlow(account?: string) {
  if (!account) return
  try {
    for (const name of Object.keys(sessionStorage)) {
      if (!name.startsWith('izo.flow.v1.') && !name.startsWith('izo.gallery.view.v1.')) continue
      try {
        const {owner, draft} = JSON.parse(sessionStorage.getItem(name) || 'null')
        if (owner === account) continue
        sessionStorage.removeItem(name)
        // Keep only the non-sensitive workspace selection for a returning owner.
        if (draft?.mode || draft?.tab)
          sessionStorage.setItem(name, JSON.stringify({owner, draft:{mode:draft.mode, tab:draft.tab}}))
      } catch { sessionStorage.removeItem(name) }
    }
  } catch { /* Storage is optional. */ }
}

// Drafts contain only editable values, never quotes, job commands or authorization.
export function readFlow(area: string, account?: string): Draft {
  if (!account) return {}
  try {
    const raw = sessionStorage.getItem(key(area, account))
    if (!raw) return {}
    const { owner, draft } = JSON.parse(raw)
    if (owner !== account || !draft || typeof draft !== 'object') {
      sessionStorage.removeItem(key(area, account))
      return {}
    }
    return draft
  } catch { return {} }
}

export function saveFlow(area: string, account: string | undefined, draft: Draft) {
  if (!account) return
  const store = (value: Draft) => sessionStorage.setItem(key(area, account), JSON.stringify({owner:account, draft:value}))
  try { store(draft) } catch {
    // Never delete valid settings before a retry. Media occupies a separate key.
    try {
      const media = area.endsWith('.media') ? area : area + '.media'
      sessionStorage.removeItem(key(media, account))
      if (area !== media) store(draft)
    } catch { /* The in-memory form still works without storage. */ }
  }
}

export function useFlowDraft(area: string, account?: string) {
  const [saved] = useState(() => ({
    ...readFlow(area, account),
    ...readFlow(area + '.media', account),
  }))
  return saved
}

export function frameSource(value?: string) {
  if (typeof value !== 'string') return ''
  if (/^data:image\/(jpeg|png|webp);base64,/.test(value)) return value
  return normalizePrivateMediaPath(value) || ''
}

export function useVideoDraft(area: string, account: string | undefined, draft: Draft) {
  useEffect(() => {
    try { localStorage.removeItem('izo-video-draft-v2') } catch { /* legacy unowned draft */ }
  }, [])
  const { mode, modelId, prompt, quality, duration, resolution, aspectRatio, generateAudio, firstFrame, lastFrame, references, studio } = draft
  useEffect(() => {
    saveFlow(area, account, { mode, modelId, prompt, quality, duration, resolution, aspectRatio, generateAudio, studio })
  }, [area, account, mode, modelId, prompt, quality, duration, resolution, aspectRatio, generateAudio, studio])
  // A keystroke must not serialize the image bytes again.
  useEffect(() => {
    saveFlow(area + '.media', account, {firstFrame, lastFrame, references})
  }, [area, account, firstFrame, lastFrame, references])
}
