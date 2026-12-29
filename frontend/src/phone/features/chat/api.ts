import { PhoneTransportError, phoneFetch } from '../../core/http.ts'
import { waitForPhoneJob } from '../../core/jobs.ts'


export type PhoneChatThread = {
  id: string
  title: string
  chatModelId: string
  imageModelId: string | null
  videoModelId: string | null
  contextChars: number
  createdAt: string
  updatedAt: string
}

export type PhoneChatTool = {
  name: 'web_search' | 'generate_image' | string
  ok?: boolean
  status?: 'requested' | 'running' | 'done' | 'error'
  query?: string
  prompt?: string
  aspectRatio?: string
  resultUrl?: string
  jobId?: string
  sources?: Array<{ title: string; url: string }>
  error?: string
}

export type PhoneChatMessage = {
  id: string
  role: 'user' | 'assistant'
  content: string
  provider: string
  model: string
  tools: PhoneChatTool[]
  chargedTokens: number
  tokenKind: 'daily' | 'main' | ''
  createdAt: string
  status: 'done' | 'pending' | 'error'
}

export type PhoneChatModel = {
  id: string
  name: string
  provider: 'local' | 'api'
  tokenCost: number
  tokenKind: 'free' | 'daily' | 'main'
  description: string
  contextChars: number
  inputPerMillionUsd?: number
  outputPerMillionUsd?: number
  inputPerMillionProductTokens?: number
  outputPerMillionProductTokens?: number
  retailPerMillionProductTokens?: number
  available?: boolean
  unavailableReason?: string
  requiredPlans?: string[]
  requiredPlanLabels?: Record<string, string>
  usageBased?: boolean
  priceGuidance?: string
}

export async function listChatThreads(signal?: AbortSignal): Promise<PhoneChatThread[]> {
  const payload = await phoneFetch<{ threads?: PhoneChatThread[] }>('/api/phone/chat/threads', { signal })
  return Array.isArray(payload.threads) ? payload.threads : []
}

export async function createChatThread(modelId: string, signal?: AbortSignal): Promise<PhoneChatThread> {
  const payload = await phoneFetch<{ thread: PhoneChatThread }>('/api/phone/chat/threads', {
    method: 'POST', signal, headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title: 'Новый чат', chatModelId: modelId, contextChars: 60000 }),
  })
  return payload.thread
}

export async function updateChatThread(threadId: string, values: Partial<Pick<PhoneChatThread, 'title' | 'chatModelId' | 'imageModelId' | 'videoModelId' | 'contextChars'>>): Promise<PhoneChatThread> {
  const payload = await phoneFetch<{ thread: PhoneChatThread }>(`/api/phone/chat/threads/${encodeURIComponent(threadId)}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(values),
  })
  return payload.thread
}

export async function deleteChatThread(threadId: string): Promise<void> {
  await phoneFetch(`/api/phone/chat/threads/${encodeURIComponent(threadId)}`, { method: 'DELETE' })
}

export async function loadChatMessages(threadId: string, signal?: AbortSignal): Promise<{ thread: PhoneChatThread; messages: PhoneChatMessage[] }> {
  const payload = await phoneFetch<{ thread: PhoneChatThread; messages?: PhoneChatMessage[] }>(`/api/phone/chat/threads/${encodeURIComponent(threadId)}/messages`, { signal })
  return { thread: payload.thread, messages: Array.isArray(payload.messages) ? payload.messages : [] }
}

type ChatCatalog = { defaultModel: string; models: PhoneChatModel[] }
type ChatCatalogResponse = Partial<ChatCatalog> & { modelsPending?: boolean }

const chatCatalog = (data: ChatCatalogResponse): ChatCatalog => ({
  defaultModel: data.defaultModel ?? '',
  models: Array.isArray(data.models) ? data.models : [],
})

async function whenChatCatalogSettles(signal: AbortSignal, publish: (catalog: ChatCatalog) => void) {
  // A bounded, explicit pending state is the only reason for rechecking.
  for (const delay of [1_000, 2_500, 4_000, 5_000, 8_000, 10_000]) {
    const cancelled = await new Promise<boolean>((resolve) => {
      if (signal.aborted) { resolve(true); return }
      const finish = (aborted: boolean) => {
        window.clearTimeout(timer)
        signal.removeEventListener('abort', abort)
        resolve(aborted)
      }
      const abort = () => finish(true)
      const timer = window.setTimeout(() => finish(false), delay)
      signal.addEventListener('abort', abort, { once: true })
    })
    if (cancelled || signal.aborted) return
    const request = new AbortController()
    const abort = () => request.abort()
    const timeout = window.setTimeout(abort, 6_000)
    signal.addEventListener('abort', abort, { once: true })
    try {
      const data = await phoneFetch<ChatCatalogResponse>('/api/phone/chat/models', { signal: request.signal })
      if (data.modelsPending !== true && !signal.aborted && !request.signal.aborted) {
        publish(chatCatalog(data))
        return
      }
    } catch (error) {
      if (signal.aborted || !(error instanceof PhoneTransportError) || !error.retryable) return
    } finally {
      window.clearTimeout(timeout)
      signal.removeEventListener('abort', abort)
    }
  }
}

export async function loadChatModels(signal?: AbortSignal, publish?: (catalog: ChatCatalog) => void): Promise<ChatCatalog> {
  const data = await phoneFetch<ChatCatalogResponse>('/api/phone/chat/models', { signal })
  if (data.modelsPending === true && signal && publish) void whenChatCatalogSettles(signal, publish).catch(() => undefined)
  return chatCatalog(data)
}

// Refreshing prices must not create a thread or silently replace a chosen model.
export function refreshChatModels(
  current: { current: AbortController | null },
  update: (items: PhoneChatModel[]) => void,
  report: (message: string) => void,
) {
  current.current?.abort()
  const controller = new AbortController()
  current.current = controller
  const publish = (reply: ChatCatalog) => {
    if (!controller.signal.aborted) update(reply.models)
  }
  void loadChatModels(controller.signal, publish).then(publish).catch(() => {
    if (!controller.signal.aborted) report('Не удалось обновить модели чата. Повторите ещё раз.')
  })
}

export async function sendChatMessage(input: {
  threadId: string
  content: string
  modelId: string
  images: string[]
  requestId: string
  toolChoice?: 'auto' | 'web_search' | 'generate_image'
}): Promise<{
  reply: string
  modelId: string
  chargedTokens: number
  tokenKind: 'daily' | 'main'
  tools: PhoneChatTool[]
  messageId?: string | null
}> {
  return phoneFetch('/api/phone/chat', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      messages: [{ role: 'user', content: input.content }], threadId: input.threadId,
      modelId: input.modelId, route: 'auto', toolChoice: input.toolChoice || 'auto', requestId: input.requestId, images: input.images,
    }),
  })
}

export type ChatAnswer = {
  reply: string
  modelId: string
  chargedTokens: number
  tokenKind: 'daily' | 'main'
  tools: PhoneChatTool[]
  messageId?: string | null
}

// Incremental chat for the local llama.cpp model only: the backend emits our
// own SSE events (delta/done/error) and the terminal done arrives only after
// the answer is durably saved. Ollama/OpenRouter keep the JSON path.
export async function streamChatMessage(input: {
  threadId: string
  content: string
  modelId: string
  images: string[]
  requestId: string
  toolChoice?: 'auto' | 'web_search' | 'generate_image'
  onDelta: (text: string) => void
  signal?: AbortSignal
}): Promise<ChatAnswer> {
  let response: Response
  try {
    response = await fetch('/api/phone/chat/stream', {
      method: 'POST', credentials: 'include', signal: input.signal,
      headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
      body: JSON.stringify({
        messages: [{ role: 'user', content: input.content }], threadId: input.threadId,
        modelId: input.modelId, route: 'auto', toolChoice: input.toolChoice || 'auto', requestId: input.requestId, images: input.images,
      }),
    })
  } catch {
    throw new PhoneTransportError(0, 'Нет соединения с сервером.')
  }
  if (!response.ok || !response.body) {
    let detail: unknown
    try {
      detail = (await response.json() as { detail?: unknown }).detail
    } catch {
      detail = null
    }
    const fallback = response.status === 401
      ? 'Нужно снова войти в аккаунт.'
      : 'Сервис временно недоступен. Попробуйте ещё раз или обратитесь в поддержку.'
    const message = typeof detail === 'string' && detail.trim() ? detail.trim() : fallback
    throw new PhoneTransportError(response.status, message)
  }
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let answer: ChatAnswer | null = null
  let failure = ''
  const handleFrame = (frame: string) => {
    let event = 'message'
    let data = ''
    for (const line of frame.split('\n')) {
      if (line.startsWith('event: ')) event = line.slice(7).trim()
      else if (line.startsWith('data: ')) data += line.slice(6)
    }
    if (!data) return
    if (event === 'delta') {
      const parsed = JSON.parse(data) as { text?: unknown }
      if (typeof parsed.text === 'string' && parsed.text) input.onDelta(parsed.text)
    } else if (event === 'done') {
      const parsed = JSON.parse(data) as Partial<ChatAnswer>
      answer = {
        reply: String(parsed.reply || ''), modelId: String(parsed.modelId || input.modelId),
        chargedTokens: Number(parsed.chargedTokens || 0), tokenKind: (parsed.tokenKind || 'free') as ChatAnswer['tokenKind'],
        tools: Array.isArray(parsed.tools) ? parsed.tools : [], messageId: parsed.messageId ?? null,
      }
    } else if (event === 'error') {
      const parsed = JSON.parse(data) as { detail?: unknown }
      failure = typeof parsed.detail === 'string' && parsed.detail.trim() ? parsed.detail.trim() : 'Сервис временно недоступен. Попробуйте ещё раз или обратитесь в поддержку.'
    }
  }
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let boundary = buffer.indexOf('\n\n')
    while (boundary >= 0) {
      handleFrame(buffer.slice(0, boundary))
      buffer = buffer.slice(boundary + 2)
      boundary = buffer.indexOf('\n\n')
    }
  }
  if (failure) throw new PhoneTransportError(502, failure)
  if (!answer) throw new PhoneTransportError(0, 'Сервис временно недоступен. Попробуйте ещё раз или обратитесь в поддержку.')
  return answer
}

export async function saveChatTools(threadId: string, messageId: string, tools: PhoneChatTool[]): Promise<void> {
  await phoneFetch(`/api/phone/chat/threads/${encodeURIComponent(threadId)}/messages/${encodeURIComponent(messageId)}/tools`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ tools }),
  })
}

export async function runChatImageTool(tool: PhoneChatTool, onChange: (tool: PhoneChatTool) => void, preferredModelId?: string | null): Promise<PhoneChatTool> {
  const sizes: Record<string, [string, number, number]> = {
    '1:1': ['sq-hd', 1024, 1024], '9:16': ['v-hd', 720, 1280],
    '16:9': ['h-hd', 1280, 720], '3:2': ['p-hd', 1152, 768],
  }
  const access = await phoneFetch<{ modes?: Record<string, { models?: Array<{ id: string; provider: 'comfyui' | 'openrouter'; modelProfile: string }>; presets?: { fast?: string } }> }>('/api/model-access')
  const row = access.modes?.text_to_image
  const models = row?.models || []
  const selected = models.find((item) => item.id === preferredModelId) || models.find((item) => item.id === row?.presets?.fast) || models[0] || { id: 'server:local_flux_klein', provider: 'comfyui' as const, modelProfile: 'local_flux_klein' }
  const [resolutionId, width, height] = sizes[tool.aspectRatio || '1:1'] || sizes['1:1']
  const started = await phoneFetch<{ id?: string; jobId?: string }>('/api/generate', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      mode: 'text_to_image', provider: selected.provider, prompt: String(tool.prompt || '').slice(0, 3000),
      negativePrompt: '', seed: Math.floor(Math.random() * 2147483646) + 1, width, height,
      resolutionId, steps: 4, cfg: 1, guidance: 3.5, strength: .75,
      modelProfile: selected.modelProfile, loras: [],
    }),
  })
  const jobId = String(started.id || started.jobId || '')
  if (!jobId) throw new Error('Сервер не вернул номер генерации.')
  const running = { ...tool, status: 'running' as const, jobId }
  onChange(running)
  const job = await waitForPhoneJob(jobId, { onChange: () => undefined })
  if (job.status !== 'completed' || !job.result?.url) throw new Error(job.message || 'Изображение не создано.')
  const completed = { ...running, status: 'done' as const, resultUrl: job.result.url }
  onChange(completed)
  return completed
}

export async function transcribePhoneVoice(blob: Blob, durationMs: number): Promise<string> {
  const extension = blob.type.includes('ogg') ? 'ogg' : blob.type.includes('mp4') ? 'm4a' : 'webm'
  const form = new FormData()
  form.append('file', blob, `voice.${extension}`)
  const payload = await phoneFetch<{ text?: string }>(`/api/tools/transcribe?duration_ms=${Math.round(durationMs)}&language=ru`, { method: 'POST', body: form })
  return String(payload.text || '').trim()
}
