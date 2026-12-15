import { useStudioPreview, useNativeHistory } from './studio/videoCatalogLoad'
import PolzaStudio from './PolzaStudio'
import { publicModel, studioMessage, videoCatalogue, recoverProviderCatalogue, studioUpgradePlanLabel } from './profileSupport'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ChangeEvent, DragEvent, KeyboardEvent as ReactKeyboardEvent, PointerEvent as ReactPointerEvent, ReactElement } from 'react'
import {
  AlertTriangle, CheckCircle2, ChevronDown, CircleHelp, Clock3, Copy, Download, Film, ImagePlus, Images,
  LoaderCircle, Mic2, MoreVertical, Play, RotateCcw, Settings2,
  Share2, Sparkles, Trash2, Upload, Volume2, VolumeX, WandSparkles, X,
} from 'lucide-react'
import { ensureSessionRefreshedV2 } from './authV2'
import { modelOptionById } from './profileSupport'
import { tokenVisualClass, tokenVisualLabel, videoTokenVisualKind } from './tokenVisual'
import { apiUrl, verifyPrivateImage } from './studio/studioApi'
import {
  VIDEO_SOURCE_DEFAULT_PROMPT,
  clearVideoSourceHandoff,
  closestVideoAspectRatio,
  readVideoSourceHandoff,
  resolveVerifiedVideoSource,
} from './studio/videoSourceHandoff'
import { normalizeVideoFeedHistory } from './studio/videoFeedHistory'
import { aspectPreviewWidth, aspectStyle, formatElapsed, secondsLabel, statusLabel } from './studio/videoPresentation'
import previewPlaceholderUrl from './assets/preview-placeholder.jpg'
import { browserVideoPurchases, fetchPolzaVideoOffer, postPolzaVideoPurchase, polzaVideoModel, MODEL as POLZA_VIDEO } from './studio/polzaVideoPurchase'
import './videoStudio.css'
import './studio/videoFlow.css'
import { frameSource, useFlowDraft, useVideoDraft } from './studio/flowState'

type VideoMode = 'text_to_video' | 'image_to_video' | 'first_last_frame' | 'reference_to_video'
type VideoQuality = 'fast' | 'standard' | 'max'
type FrameKey = 'first' | 'last' | 'reference'

type VideoPriceExample = { duration: number; resolution: string; aspectRatio: string; tokens: number }
type VideoEstimate = {
  chargedTokens: number
  estimatedCostRub?: number
  profitRub?: number
  rateUsd?: number
  pricingKey?: string | null
}
type VideoModel = {
  available?: boolean
  requiredPlans?: string[]
  requiredPlanLabels?: Record<string, string>
  id: string
  provider?: string
  name: string
  description: string
  supportedResolutions: string[]
  supportedAspectRatios: string[]
  supportedDurations: number[]
  supportedFrameImages: string[]
  generateAudio: boolean | null
  publicPricing?: { fromTokens?: number | null; examples?: VideoPriceExample[] }
}
type VideoConfig = {
  providerCataloguePending?: boolean
  modes: Record<VideoMode, VideoModel[]>
  plan: string
  videoSlots: number
  feedPublicationEnabled?: boolean
  videoStorage?: { used: number; limit: number; free: number; full: boolean; storedBytes: number }
  economy: { tokenRub: number; minMarginPercent: number }
  availability?: Record<VideoMode, { enabled: number; tariff: number; reason?: string }>
}
type VideoJob = {
  id: string
  mode: VideoMode
  status: string
  progress: number
  prompt: string
  error?: string | null
  reviewRequired?: boolean
  createdAt: string
  completedAt?: string | null
  model?: string
  duration?: number
  resolution?: string
  aspectRatio?: string
  tokenCost?: number
  videoUrl?: string | null
  galleryVideoId?: string | null
  galleryDeleted?: boolean
  generateAudio?: boolean
  published?: boolean
  publicationId?: string | null
  publicationStatus?: 'preparing' | 'published' | 'failed' | 'hidden' | null
  publicationError?: string | null
  sourceHistory?: Array<{ id: string; roleLabel?: string; thumbUrl?: string; width?: number; height?: number }>
  publicFeedItem?: boolean
  publicModelLabel?: string
}
type GalleryImage = {
  id: string
  mediaType?: 'image' | 'video'
  url?: string
  src?: string
  viewerSrc?: string
  thumbnailUrl?: string
  width?: number
  height?: number
  promptOriginal?: string
  createdAt?: string
  aspectRatio?: string
  modelProfile?: string
}
type VideoStudioProps = {
  accountId?: string
  authStatus?: 'loading' | 'anon' | 'authed'
  onStudioRefresh?: () => void
  onTokenBalanceChange?: (balance: number) => void
}

const MODE_META: Array<{ id: VideoMode; label: string; note: string; empty: string }> = [
  { id: 'text_to_video', label: 'Текст → видео', note: 'Создать сцену по тексту', empty: 'Опишите сцену, движение камеры и настроение ролика' },
  { id: 'image_to_video', label: 'Изображение → видео', note: 'Оживить изображение', empty: 'Загрузите исходный кадр и опишите движение' },
  { id: 'first_last_frame', label: 'Начало и конец', note: 'Переход кадров', empty: 'Добавьте начальный и конечный кадры' },
  { id: 'reference_to_video', label: 'По референсам', note: 'Собрать ролик', empty: 'Добавьте изображения героя, предмета или стиля' },
]
const QUALITY_META: Array<{ id: VideoQuality; label: string }> = [
  { id: 'fast', label: 'Быстро' },
  { id: 'standard', label: 'Стандарт' },
  { id: 'max', label: 'Максимум' },
]
const EXAMPLE_PROMPTS: Record<VideoMode, string[]> = {
  text_to_video: [
    'На рассвете камера плавно летит над футуристическим городом у моря. На улицах просыпается жизнь, транспорт мягко движется между зданиями, солнечные лучи отражаются в стекле, лёгкий туман растворяется в тёплом свете. Кинематографичная композиция, естественная динамика и реалистичная атмосфера.',
    'Камера медленно движется вдоль вечерней набережной после дождя. Неон отражается в мокром асфальте, прохожие раскрывают зонты, лёгкий пар поднимается от люков, а вдали проходит трамвай. Реалистичная оптика и спокойный кинематографичный ритм.',
    'Макросъёмка капли росы на листе. Камера плавно приближается, в отражении появляется рассветный лес, лист слегка колышется от ветра, мягкий контровой свет подчёркивает фактуру и прозрачность воды.',
    'Широкий кадр пустынной планеты: исследователь идёт к огромной светящейся арке, пыль медленно стелется по земле, камера следует сзади и постепенно поднимается, открывая масштабный пейзаж и далёкие спутники.',
  ],
  image_to_video: [
    'Камера медленно приближается к главному объекту. Волосы, одежда и детали окружения естественно движутся от лёгкого ветра, свет мягко меняется, исходная композиция и внешность сохраняются.',
    'Сохрани исходный кадр и внешность героя. Добавь едва заметное дыхание, естественное моргание, мягкое движение камеры вправо и живые световые блики на фоне без деформации лица.',
    'Оживи сцену лёгким параллаксом: передний план движется быстрее дальнего, камера плавно отъезжает, листья и ткань естественно реагируют на ветер, исходные цвета и композиция сохраняются.',
    'Камера делает медленный полукруг вокруг объекта. Сохрани форму, материалы и все надписи, добавь реалистичные отражения, мягкое изменение света и спокойное движение окружения.',
  ],
  first_last_frame: [
    'Создай плавный кинематографичный переход от первого кадра к последнему. Сохрани объекты и композицию, добавь естественное движение камеры, света и окружающей среды без резких скачков.',
    'Плавно свяжи начальный и конечный кадры через движение камеры вперёд. Все изменения должны происходить последовательно, без внезапного появления объектов, мерцания и деформаций.',
    'Сделай переход через мягкий поворот камеры влево: пространство и персонажи постепенно принимают положение финального кадра, свет меняется естественно, движение остаётся непрерывным.',
    'Соедини кадры как один непрерывный план. Камера медленно поднимается, детали окружения логично трансформируются, а финальная композиция точно совпадает с последним изображением.',
  ],
  reference_to_video: [
    'Собери цельную динамичную сцену по загруженным референсам. Сохрани внешность, предметы и визуальный стиль, добавь естественное движение камеры, реалистичный свет и последовательное действие.',
    'Используй персонажа, одежду и окружение из референсов в одной сцене. Камера плавно следует за героем, пропорции и узнаваемые детали сохраняются, движение выглядит физически правдоподобно.',
    'Объедини референсы в рекламный ролик продукта: чистое движение камеры по дуге, аккуратные световые блики, точные материалы и цвета, без изменения формы предмета и логотипа.',
    'Создай короткую сюжетную сцену на основе всех референсов. Сохрани идентичность персонажей и стиль окружения, добавь последовательное действие, естественную мимику и согласованный свет.',
  ],
}
const PRIMARY_ASPECT_RATIOS = ['16:9', '9:16', '1:1', '4:3']
const CORE_RESOLUTIONS = ['480p', '720p', '1080p', '4K']
const VISIBILITY_KEY = 'izo:video-model-visibility'
const QUALITY_MODELS_KEY = 'izo:video-quality-models'

async function apiFetch(path: string, init?: RequestInit) {
  let response = await fetch(`/api${path}`, { ...init, credentials: 'include' })
  if (response.status === 401 && await ensureSessionRefreshedV2()) response = await fetch(`/api${path}`, { ...init, credentials: 'include' })
  return response
}
async function responseError(response: Response, fallback: string) {
  try {
    const data = await response.json()
    const detail = data.detail || data.error
    if (typeof detail === 'string' && detail.trim()) return detail
    if (detail && typeof detail === 'object' && typeof detail.message === 'string' && detail.message.trim()) return detail.message
    return fallback
  } catch { return fallback }
}
function readStorage<T>(key: string, fallback: T): T {
  try { const value = localStorage.getItem(key); return value ? JSON.parse(value) as T : fallback } catch { return fallback }
}
function fileAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    if (!file.type.startsWith('image/')) return reject(new Error('Выберите изображение.'))
    if (file.size > 12 * 1024 * 1024) return reject(new Error('Изображение должно быть меньше 12 МБ.'))
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result || ''))
    reader.onerror = () => reject(new Error('Не удалось прочитать изображение.'))
    reader.readAsDataURL(file)
  })
}
function errorText(detail: unknown, fallback: string) {
  if (typeof detail === 'string' && detail.trim()) return detail.trim()
  if (detail && typeof detail === 'object' && 'message' in detail && typeof detail.message === 'string') return detail.message
  return fallback
}
function shortModelName(model: VideoModel | undefined) {
  if (!model) return 'Нет модели'
  return publicModel(model.name).replace(/^.*?:\s*/, '').replace(/\s+(Preview|Standard)$/i, ' $1')
}
function publicVideoDescription(model: VideoModel) {
  const key = `${model.id} ${model.name}`.toLowerCase()
  if (key.includes('seedance')) return 'Быстро создаёт плавные ролики из текста и изображений. Хороший выбор для большинства задач.'
  if (key.includes('happyhorse')) return 'Аккуратно оживляет персонажей и сцены, сохраняя композицию и детали исходного кадра.'
  if (key.includes('sora')) return 'Максимальная детализация, сложное движение камеры и кинематографичные сцены.'
  if (key.includes('veo')) return 'Универсальная модель для реалистичных сцен, движения камеры и роликов со звуком.'
  if (key.includes('kling')) return 'Подходит для динамичного движения, людей, предметов и рекламных сцен.'
  if (key.includes('ltx') || key.includes('local')) return 'Подходит для быстрых экспериментов и черновиков.'
  if (/[А-Яа-яЁё]/.test(model.description || '')) return studioMessage(model.description, 'Настройте длительность и формат видео.')
  return 'Создаёт видео по описанию и выбранным исходным кадрам. Доступные параметры показаны ниже.'
}
function publicVideoSpecs(model: VideoModel) {
  const sound = model.generateAudio === true ? 'со звуком' : model.generateAudio === false ? 'без звука' : 'звук зависит от режима'
  return `${model.supportedResolutions.join(', ') || 'качество авто'} · ${model.supportedDurations.map(secondsLabel).join(', ') || 'длительность авто'} · ${sound}`
}
function publicImageModelName(item: GalleryImage) {
  const raw = String(item.modelProfile || '').trim()
  if (!raw) return 'Модель изображения'
  if (/comfyui|local[_-]?flux|klein/i.test(raw)) return 'ИЗО Base'
  const option = modelOptionById(raw)
  return option.provider === 'comfyui' ? 'ИЗО Base' : publicModel(option.label)
}
function formatTokenRate(value: number) {
  return new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 }).format(value)
}
export default function VideoStudio({ authStatus = 'loading', accountId, onStudioRefresh, onTokenBalanceChange }: VideoStudioProps = {}): ReactElement {
  const initialDraft = useFlowDraft('video',accountId)
  const [studioHost, setStudioHost] = useState<HTMLDivElement | null>(null)
  const [studio, setStudio] = useState(initialDraft.studio === true)
  const initialVideoSource = useMemo(() => readVideoSourceHandoff(), [])
  const initialMode = initialVideoSource ? 'image_to_video' : MODE_META.find(item=>item.id===initialDraft.mode)?.id || 'text_to_video'
  const initialPrompt = String(initialDraft.prompt || '')
  const [mode, setMode] = useState<VideoMode>(initialMode)
  const [quality, setQuality] = useState<VideoQuality>((initialDraft.quality as VideoQuality) || 'fast')
  const [prompt, setPrompt] = useState(initialPrompt.trim() ? initialPrompt : initialVideoSource ? VIDEO_SOURCE_DEFAULT_PROMPT : '')
  const [config, setConfig] = useState<VideoConfig | null>(null)
  const [polzaOffer, setPolzaOffer] = useState<{ owner: string; quote: NonNullable<Awaited<ReturnType<typeof fetchPolzaVideoOffer>>> } | null>(null)
  const [polzaAttempt, setPolzaAttempt] = useState<{ owner: string; state: 'pending' | 'accepted' } | null>(null)
  const polzaPurchases = useMemo(() => browserVideoPurchases(postPolzaVideoPurchase), [])
  const [polzaRefresh, setPolzaRefresh] = useState(0)
  const [polzaPriceOwner, setPolzaPriceOwner] = useState<string | null>(null)
  const polzaQuote = polzaOffer?.owner === accountId ? polzaOffer?.quote : null
  const polzaState = polzaAttempt?.owner === accountId ? polzaAttempt?.state : undefined
  const polzaRecovering = polzaState === 'pending'
  const polzaRepricing = polzaPriceOwner !== null && polzaPriceOwner === accountId
  useEffect(() => {
    if (authStatus !== 'authed' || !accountId || !polzaPurchases) return
    const controller = new AbortController()
    const syncAttempt = () => {
      try { const attempt = polzaPurchases.read(accountId); setPolzaAttempt(attempt ? { owner: accountId, state: attempt.state } : null) } catch { /* An invalid local attempt cannot start a Polza purchase. */ }
    }
    syncAttempt()
    window.addEventListener('storage',syncAttempt)
    void fetchPolzaVideoOffer(controller.signal).then(quote => {
      if (!controller.signal.aborted) {
        setPolzaOffer(quote ? { owner: accountId, quote } : null)
        setPolzaPriceOwner(null)
      }
    })
    return () => { controller.abort(); window.removeEventListener('storage',syncAttempt) }
  }, [authStatus, accountId, polzaPurchases, polzaRefresh])
  const [modelId, setModelId] = useState(String(initialDraft.modelId || ''))
  const [duration, setDuration] = useState(Number(initialDraft.duration || 0))
  const [resolution, setResolution] = useState(String(initialDraft.resolution || ''))
  const [aspectRatio, setAspectRatio] = useState(String(initialDraft.aspectRatio || '16:9'))
  const [generateAudio, setGenerateAudio] = useState(Boolean(initialDraft.generateAudio))
  const [firstFrame, setFirstFrame] = useState(() => initialVideoSource ? '' : frameSource(initialDraft.firstFrame))
  const [lastFrame, setLastFrame] = useState(() => frameSource(initialDraft.lastFrame))
  const [references, setReferences] = useState<string[]>(() => Array.isArray(initialDraft.references) ? initialDraft.references.map(frameSource).filter(Boolean).slice(0,4) : [])
  const [history, setHistory] = useState<VideoJob[]>([])
  const [imageHistory, setImageHistory] = useState<GalleryImage[]>([])
  const [feedHistory, setFeedHistory] = useState<{ videos: VideoJob[]; images: GalleryImage[] }>({ videos: [], images: [] })
  const [activeJob, setActiveJob] = useState<VideoJob | null>(null)
  const [selectedJob, setSelectedJob] = useState<VideoJob | null>(null)
  const [selectedHistoryImage, setSelectedHistoryImage] = useState<GalleryImage | null>(null)
  const [estimate, setEstimate] = useState<VideoEstimate | null>(null)
  const [estimateKey, setEstimateKey] = useState('')
  const [estimateLoading, setEstimateLoading] = useState(false)
  const [qualityEstimates, setQualityEstimates] = useState<Partial<Record<VideoQuality, VideoEstimate>>>({})
  const clip=useStudioPreview(accountId)
  const [studioMode, setStudioMode] = useState('')
  const studioEligible = !!accountId && (mode==='image_to_video'||mode==='text_to_video')
  const studioAvailable = studioEligible && studioMode===mode
  const [loading, setLoading] = useState(true)
  const [configAttempt, retryConfig] = useState(0)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')
  const [galleryOpen, setGalleryOpen] = useState<FrameKey | null>(null)
  const [gallery, setGallery] = useState<GalleryImage[]>([])
  const [galleryLoading, setGalleryLoading] = useState(false)
  const [uploadTarget, setUploadTarget] = useState<FrameKey>('first')
  const [proOpen, setProOpen] = useState(false)
  const [formatExpanded, setFormatExpanded] = useState(false)
  const [durationOpen, setDurationOpen] = useState(false)
  const [mobileModeOpen, setMobileModeOpen] = useState(false)
  const [menuOpen, setMenuOpen] = useState(false)
  const [shareOpen, setShareOpen] = useState(false)
  const [publishJob, setPublishJob] = useState<VideoJob | null>(null)
  const [publishTitle, setPublishTitle] = useState('')
  const [publishDescription, setPublishDescription] = useState('')
  const [publishVisibility, setPublishVisibility] = useState<'open' | 'partial' | 'hidden'>('open')
  const [publishCategory, setPublishCategory] = useState('other')
  const [publishTags, setPublishTags] = useState('')
  const [publishBusy, setPublishBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [autoPlayJobId, setAutoPlayJobId] = useState('')
  const [guideOpen, setGuideOpen] = useState(false)
  const [previewCleared, setPreviewCleared] = useState(false)
  const [voiceRecording, setVoiceRecording] = useState(false)
  const [voiceBusy, setVoiceBusy] = useState(false)
  const [improveBusy, setImproveBusy] = useState(false)
  const [lastImprovedPrompt, setLastImprovedPrompt] = useState('')
  const [clockNow, setClockNow] = useState(() => Date.now())
  const fileRef = useRef<HTMLInputElement>(null)
  const promptTextareaRef = useRef<HTMLTextAreaElement>(null)
  const durationMenuRef = useRef<HTMLDivElement>(null)
  const durationTriggerRef = useRef<HTMLButtonElement>(null)
  const voiceRecorderRef = useRef<MediaRecorder | null>(null)
  const voiceStreamRef = useRef<MediaStream | null>(null)
  const voiceStartedAtRef = useRef(0)
  const historyStripRef = useRef<HTMLDivElement>(null)
  const historyPointerRef = useRef({ pointerId: -1, startX: 0, scrollLeft: 0, moved: false })
  const historyClickSuppressedRef = useRef(false)
  const stageVideoRef = useRef<HTMLVideoElement>(null)
  const contextVideoRef = useRef<HTMLVideoElement>(null)

  const visibility = useMemo(
    () => authStatus === 'authed'
      ? readStorage<Record<VideoMode, Record<string, boolean>>>(VISIBILITY_KEY, {} as Record<VideoMode, Record<string, boolean>>)
      : {} as Record<VideoMode, Record<string, boolean>>,
    [authStatus],
  )
  const qualityModels = useMemo(() => readStorage<Record<VideoMode, Partial<Record<VideoQuality, string>>>>(QUALITY_MODELS_KEY, {} as Record<VideoMode, Partial<Record<VideoQuality, string>>>), [])
  const catalogForMode = useCallback((catalog: VideoConfig | null, candidateMode: VideoMode) =>
    (catalog?.modes[candidateMode] || []).filter((item) =>
      item.id !== POLZA_VIDEO && item.available !== false && visibility[candidateMode]?.[item.id] !== false
    ), [visibility])
  const lockedVideoModels = (config?.modes[mode] || []).filter((model) => model.available === false && studioUpgradePlanLabel(model.requiredPlans, model.requiredPlanLabels))
  const lockedVideoLinks = lockedVideoModels.map((model) => <a className="video-tariff-locked" key={model.id} href="/profile/tariffs"><strong>{publicModel(model.name)}</strong><small>{studioUpgradePlanLabel(model.requiredPlans, model.requiredPlanLabels)}</small></a>)
  const models = useMemo(() => {
    const regular = catalogForMode(config, mode)
    const allowPolza = authStatus === 'authed' && accountId && polzaPurchases && mode === 'text_to_video'
    return allowPolza && config && polzaQuote ? [...regular, { ...polzaVideoModel(polzaQuote), supportedFrameImages: [] }] : regular
  }, [config, catalogForMode, mode, authStatus, accountId, polzaPurchases, polzaQuote])
  const showStudio = studioEligible && (!models.length || (studioAvailable && studio)) && !polzaRecovering
  const sortedModels = useMemo(() => [...models].sort((a, b) => Number(a.publicPricing?.fromTokens ?? 999999) - Number(b.publicPricing?.fromTokens ?? 999999)), [models])
  const qualityModel = useCallback((nextQuality: VideoQuality, candidates = sortedModels) => {
    const stored = qualityModels[mode]?.[nextQuality]
    if (stored && candidates.some((item) => item.id === stored)) return candidates.find((item) => item.id === stored)
    if (nextQuality === 'fast') return candidates[0]
    if (nextQuality === 'max') return candidates[candidates.length - 1]
    return candidates[Math.floor((candidates.length - 1) / 2)] || candidates[0]
  }, [mode, qualityModels, sortedModels])
  const selectedModel = models.find((item) => item.id === modelId) || qualityModel(quality) || models[0]
  const durationOptions = selectedModel?.supportedDurations || []
  const resolutionOptions = useMemo(() => {
    const supported = selectedModel?.supportedResolutions || []
    const byKey = new Map(supported.map((value) => [value.toLowerCase(), value]))
    const core = CORE_RESOLUTIONS.map((label) => ({
      label,
      value: byKey.get(label.toLowerCase()) || label,
      supported: byKey.has(label.toLowerCase()),
    }))
    const coreKeys = new Set(CORE_RESOLUTIONS.map((value) => value.toLowerCase()))
    return [
      ...core,
      ...supported.filter((value) => !coreKeys.has(value.toLowerCase())).map((value) => ({ label: value, value, supported: true })),
    ]
  }, [selectedModel])
  const qualityChoices = useMemo(() => Object.fromEntries(QUALITY_META.map((item) => [item.id, qualityModel(item.id)])) as Record<VideoQuality, VideoModel | undefined>, [qualityModel])

  const syncModelDefaults = useCallback((model: VideoModel | undefined) => {
    if (!model) return
    setModelId(model.id)
    setDuration((value) => model.supportedDurations.includes(value) ? value : (model.supportedDurations[0] || 5))
    setResolution((value) => model.supportedResolutions.includes(value) ? value : (model.supportedResolutions[0] || '720p'))
    setAspectRatio((value) => model.supportedAspectRatios.includes(value) ? value : (model.supportedAspectRatios[0] || '16:9'))
    if (model.generateAudio === false) setGenerateAudio(false)
  }, [])
  const {preferNative}=clip
  const loadHistory = useCallback(async (signal?:AbortSignal) => {
    const response = await apiFetch('/video/history?limit=40', {signal})
    const data = response.ok ? await response.json() as { items?: VideoJob[] } : null
    if(signal?.aborted||!Array.isArray(data?.items))return false
    const items = data.items.filter((item) => !item.galleryDeleted)
    setHistory(items)
    const running = items.find((item) => !item.reviewRequired && !['completed', 'failed', 'cancelled', 'expired'].includes(item.status)) || null
    if(signal&&running)preferNative()
    setActiveJob(running)
    setSelectedJob((current) => current ? items.find((item) => item.id === current.id) || items.find((item) => item.status === 'completed') || running || items.find((item) => item.reviewRequired) || null : items.find((item) => item.status === 'completed') || running || items.find((item) => item.reviewRequired) || null)
    return true
  }, [preferNative])
  const recovery=useNativeHistory(accountId,loadHistory)
  useEffect(() => {
    const controller = new AbortController()
    const loadConfig = () => apiFetch('/video/config', { signal: controller.signal })
    const aux = (path: string, receive: (data: {items?: GalleryImage[]}) => void) => {
      void apiFetch(path, {signal:controller.signal}).then(async response=>{
        if (!response.ok) return
        const data = await response.json()
        if (!controller.signal.aborted) receive(data)
      }).catch(()=>{})
    }
    aux('/gallery/items?limit=40&filter=image', data=>setImageHistory((data.items||[]).filter(item=>item.mediaType!=='video')))
    aux('/feed?type=new&limit=10', data=>setFeedHistory(normalizeVideoFeedHistory(data)))
    const timer=window.setTimeout(()=>{controller.abort();setLoading(false);setConfig(null)},15000)
    void loadConfig().then(async configResponse => {
      if(controller.signal.aborted)return
      if (!configResponse.ok) setConfig(null)
      else {
        const nextConfig = videoCatalogue(await configResponse.json() as VideoConfig)
        if(controller.signal.aborted)return
        setConfig(nextConfig)
        void recoverProviderCatalogue(nextConfig, async () => {
          const response = await loadConfig(); if (!response.ok) throw new Error('Unconfirmed catalogue')
          return videoCatalogue(await response.json() as VideoConfig)
        }, setConfig, controller.signal)
        const candidates = catalogForMode(nextConfig, initialMode)
        const storedModel = candidates.find((item) => item.id === String(initialDraft.modelId || ''))
        const ranked = [...candidates].sort((a, b) => Number(a.publicPricing?.fromTokens ?? 999999) - Number(b.publicPricing?.fromTokens ?? 999999))
        const preferred = storedModel || (initialDraft.quality === 'max' ? ranked[ranked.length - 1] : initialDraft.quality === 'standard' ? ranked[Math.floor((ranked.length - 1) / 2)] : ranked[0])
        syncModelDefaults(preferred)
        const inheritedAspectRatio = initialVideoSource ? closestVideoAspectRatio(initialVideoSource, preferred?.supportedAspectRatios || []) : null
        if (inheritedAspectRatio) setAspectRatio(inheritedAspectRatio)
      }
    }).catch(() => { if (!controller.signal.aborted) setConfig(null) }).finally(() => { clearTimeout(timer); if (!controller.signal.aborted) setLoading(false) })
    return () => {clearTimeout(timer);controller.abort()}
  }, [configAttempt, catalogForMode, initialDraft.modelId, initialDraft.quality, initialMode, initialVideoSource, syncModelDefaults])

  useEffect(() => {
    if (!initialVideoSource) return undefined
    let cancelled = false
    void resolveVerifiedVideoSource(initialVideoSource, verifyPrivateImage).then((result) => {
      if (cancelled) return
      clearVideoSourceHandoff()
      if (result.ok) { setFirstFrame(apiUrl(result.source.mediaUrl)); setError('') }
      else { setFirstFrame(''); setError(result.message) }
    })
    return () => { cancelled = true }
  }, [initialVideoSource])

  useVideoDraft('video',accountId,{mode, quality, prompt, modelId, duration, resolution, aspectRatio, generateAudio, studio,
    firstFrame: initialVideoSource && apiUrl(initialVideoSource.mediaUrl)===firstFrame ? '' : firstFrame, lastFrame, references})

  useEffect(() => {
    if (!notice) return undefined
    const timeout = window.setTimeout(() => setNotice(''), 9000)
    return () => window.clearTimeout(timeout)
  }, [notice])

  useEffect(() => {
    if (!error) return undefined
    const timeout = window.setTimeout(() => setError(''), 12000)
    return () => window.clearTimeout(timeout)
  }, [error])
  const hasPreparingPublication = history.some((item) => item.publicationStatus === 'preparing')
  const historyPollInterval = hasPreparingPublication ? 2500 : activeJob && !submitting ? 3000 : null
  useEffect(() => {
    if (!historyPollInterval) return
    const timer = window.setInterval(() => void loadHistory(), historyPollInterval)
    return () => window.clearInterval(timer)
  }, [historyPollInterval, loadHistory])
  useEffect(() => {
    if (!activeJob) return
    const timer = window.setInterval(() => setClockNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [activeJob])
  useEffect(() => {
    if (!durationOpen) return
    const closeOnOutside = (event: PointerEvent) => {
      if (!durationMenuRef.current?.contains(event.target as Node)) setDurationOpen(false)
    }
    document.addEventListener('pointerdown', closeOnOutside)
    return () => document.removeEventListener('pointerdown', closeOnOutside)
  }, [durationOpen])

  const selectMode = (nextMode: VideoMode) => {
    setMode(nextMode)
    setMobileModeOpen(false)
    setError('')
    const candidates = catalogForMode(config, nextMode)
    const sorted = [...candidates].sort((a, b) => Number(a.publicPricing?.fromTokens ?? 999999) - Number(b.publicPricing?.fromTokens ?? 999999))
    const stored = qualityModels[nextMode]?.[quality]
    syncModelDefaults(candidates.find((item) => item.id === stored) || (quality === 'max' ? sorted[sorted.length - 1] : quality === 'standard' ? sorted[Math.floor((sorted.length - 1) / 2)] : sorted[0]))
  }
  const selectQuality = (next: VideoQuality) => { setQuality(next); syncModelDefaults(qualityModel(next)) }
  const selectDuration = (value: number) => {
    setDuration(value)
    setDurationOpen(false)
    window.setTimeout(() => durationTriggerRef.current?.focus(), 0)
  }
  const handleDurationKeyDown = (event: ReactKeyboardEvent<HTMLElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault()
      setDurationOpen(false)
      durationTriggerRef.current?.focus()
      return
    }
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
    event.preventDefault()
    if (!durationOpen) {
      setDurationOpen(true)
      window.setTimeout(() => {
        const options = durationMenuRef.current?.querySelectorAll<HTMLButtonElement>('.video-duration-option')
        const current = Array.from(options || []).find((option) => Number(option.dataset.value) === duration)
        current?.focus()
      }, 0)
      return
    }
    const options = Array.from(durationMenuRef.current?.querySelectorAll<HTMLButtonElement>('.video-duration-option') || [])
    if (!options.length) return
    const currentIndex = Math.max(0, options.indexOf(document.activeElement as HTMLButtonElement))
    const nextIndex = event.key === 'ArrowDown' ? (currentIndex + 1) % options.length : (currentIndex - 1 + options.length) % options.length
    options[nextIndex]?.focus()
  }
  const useNextExample = () => {
    const examples = EXAMPLE_PROMPTS[mode]
    const currentIndex = examples.indexOf(prompt)
    const nextIndex = currentIndex >= 0 ? (currentIndex + 1) % examples.length : Math.floor(Math.random() * examples.length)
    setPrompt(examples[nextIndex])
    setLastImprovedPrompt('')
  }

  const improvePrompt = async () => {
    const original = prompt.trim()
    if (!original || improveBusy) return
    setImproveBusy(true); setError('')
    try {
      const response = await apiFetch('/tools/improve-prompt', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ prompt: original, mode, language: 'ru', technicalPrompt: '' }),
      })
      const payload = await response.json().catch(() => ({})) as { improvedPrompt?: string; detail?: unknown }
      if (!response.ok || !payload.improvedPrompt?.trim()) throw new Error(errorText(payload.detail, 'Не удалось улучшить описание.'))
      const improved = payload.improvedPrompt.trim().slice(0, 3000)
      setPrompt(improved); setLastImprovedPrompt(improved)
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Не удалось улучшить описание.') }
    finally { setImproveBusy(false) }
  }

  const toggleVoiceInput = async () => {
    if (voiceRecording) { voiceRecorderRef.current?.stop(); return }
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      setError('Этот браузер не поддерживает запись голоса.'); return
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      const preferredType = ['audio/webm;codecs=opus', 'audio/ogg;codecs=opus', 'audio/webm'].find((value) => MediaRecorder.isTypeSupported(value)) || ''
      const recorder = new MediaRecorder(stream, preferredType ? { mimeType: preferredType } : undefined)
      const chunks: BlobPart[] = []
      recorder.ondataavailable = (event) => { if (event.data.size) chunks.push(event.data) }
      recorder.onerror = () => setError('Не удалось записать голос.')
      recorder.onstop = async () => {
        const durationMs = Math.max(0, Date.now() - voiceStartedAtRef.current)
        setVoiceRecording(false)
        voiceStreamRef.current?.getTracks().forEach((track) => track.stop())
        voiceStreamRef.current = null; voiceRecorderRef.current = null
        if (durationMs < 1000) { setError('Говорите не меньше одной секунды.'); return }
        const blob = new Blob(chunks, { type: recorder.mimeType || 'audio/webm' })
        const form = new FormData()
        form.append('file', blob, `voice.${blob.type.includes('ogg') ? 'ogg' : 'webm'}`)
        setVoiceBusy(true); setError('')
        try {
          const response = await apiFetch(`/tools/transcribe?duration_ms=${durationMs}&language=ru`, { method: 'POST', body: form })
          const payload = await response.json().catch(() => ({})) as { text?: string; detail?: unknown }
          if (!response.ok || !payload.text?.trim()) throw new Error(errorText(payload.detail, 'Не удалось распознать речь.'))
          const spoken = payload.text.trim()
          setPrompt((current) => `${current.trim()}${current.trim() ? ' ' : ''}${spoken}`.slice(0, 3000))
        } catch (reason) { setError(reason instanceof Error ? reason.message : 'Не удалось распознать речь.') }
        finally { setVoiceBusy(false) }
      }
      voiceStreamRef.current = stream; voiceRecorderRef.current = recorder; voiceStartedAtRef.current = Date.now()
      recorder.start(250); setVoiceRecording(true); setError('')
    } catch { setError('Разрешите доступ к микрофону в браузере.') }
  }

  useEffect(() => () => {
    if (voiceRecorderRef.current?.state === 'recording') voiceRecorderRef.current.stop()
    voiceStreamRef.current?.getTracks().forEach((track) => track.stop())
  }, [])

  const requestForModel = useCallback((model: VideoModel | undefined) => {
    if (!model) return null
    const nextDuration = model.supportedDurations.includes(duration) ? duration : (model.supportedDurations[0] || 4)
    const nextResolution = model.supportedResolutions.includes(resolution) ? resolution : (model.supportedResolutions[0] || '720p')
    const nextAspectRatio = model.supportedAspectRatios.includes(aspectRatio) ? aspectRatio : (model.supportedAspectRatios[0] || '16:9')
    return {
      mode,
      model: model.id,
      prompt: 'preview',
      duration: nextDuration,
      resolution: nextResolution,
      aspectRatio: nextAspectRatio,
      generateAudio: model.generateAudio !== false && generateAudio,
      firstFrame: mode === 'image_to_video' || mode === 'first_last_frame' ? firstFrame || null : null,
      lastFrame: mode === 'first_last_frame' ? lastFrame || null : null,
      references: mode === 'reference_to_video' ? references : [],
    }
  }, [aspectRatio, duration, firstFrame, generateAudio, lastFrame, mode, references, resolution])
  const selectedIsPolza = selectedModel?.id === POLZA_VIDEO
  const estimateRequest = useMemo(() => selectedIsPolza ? null : requestForModel(selectedModel), [requestForModel, selectedModel, selectedIsPolza])
  const estimateRequestKey = useMemo(() => estimateRequest ? JSON.stringify(estimateRequest) : '', [estimateRequest])
  const requestBody = useMemo(() => {
    const body = estimateRequest
    return body ? { ...body, prompt: prompt.trim() || 'preview' } : null
  }, [estimateRequest, prompt])
  useEffect(() => {
    if (!estimateRequest) return
    const requestKey = JSON.stringify(estimateRequest)
    const controller = new AbortController()
    const timer = window.setTimeout(async () => {
      setEstimateLoading(true)
      try {
        const response = await apiFetch('/video/estimate', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(estimateRequest),
          signal: controller.signal,
        })
        if (!response.ok) {
          setEstimate(null)
          setEstimateKey(requestKey)
          return
        }
        const data = await response.json() as VideoEstimate
        setEstimate(Number(data.chargedTokens || 0) > 0 ? data : null)
        setEstimateKey(requestKey)
      } catch (reason) {
        if (!(reason instanceof DOMException && reason.name === 'AbortError')) {
          setEstimate(null)
          setEstimateKey(requestKey)
        }
      } finally {
        if (!controller.signal.aborted) setEstimateLoading(false)
      }
    }, 250)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [estimateRequest])
  useEffect(() => {
    const controller = new AbortController()
    const timer = window.setTimeout(async () => {
      const entries = await Promise.all(QUALITY_META.map(async (item) => {
        const body = requestForModel(qualityChoices[item.id])
        if (!body) return [item.id, null] as const
        try {
          const response = await apiFetch('/video/estimate', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
            signal: controller.signal,
          })
          if (!response.ok) return [item.id, null] as const
          const data = await response.json() as VideoEstimate
          return [item.id, Number(data.chargedTokens || 0) > 0 ? data : null] as const
        } catch {
          return [item.id, null] as const
        }
      }))
      if (!controller.signal.aborted) setQualityEstimates(Object.fromEntries(entries.filter((entry) => entry[1])) as Partial<Record<VideoQuality, VideoEstimate>>)
    }, 320)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [qualityChoices, requestForModel])
  const assignImage = (target: FrameKey, value: string) => {
    if (target === 'first') setFirstFrame(value)
    else if (target === 'last') setLastFrame(value)
    else setReferences((current) => current.length < 4 ? [...current, value] : current)
  }
  const removeImage = (target: FrameKey, index = -1) => {
    if (target === 'first') setFirstFrame('')
    else if (target === 'last') setLastFrame('')
    else setReferences((current) => current.filter((_, itemIndex) => itemIndex !== index))
  }
  const openUpload = (target: FrameKey) => { setUploadTarget(target); fileRef.current?.click() }
  const handleFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]; event.target.value = ''; if (!file) return
    try { assignImage(uploadTarget, await fileAsDataUrl(file)); setError('') } catch (reason) { setError((reason as Error).message) }
  }
  const handleDrop = async (target: FrameKey, event: DragEvent) => {
    event.preventDefault(); const file = event.dataTransfer.files?.[0]; if (!file) return
    try { assignImage(target, await fileAsDataUrl(file)); setError('') } catch (reason) { setError((reason as Error).message) }
  }
  const openGallery = async (target: FrameKey) => {
    setGalleryOpen(target); setGalleryLoading(true)
    try {
      const response = await apiFetch('/gallery/items?limit=60&filter=image')
      if (!response.ok) throw new Error()
      const data = await response.json() as { items?: GalleryImage[] }
      setGallery((data.items || []).filter(item=>item.mediaType!=='video'))
    } catch {
      setGallery([]); setGalleryOpen(null); setError('Не удалось открыть галерею. Повторите попытку или выберите файл.')
    } finally { setGalleryLoading(false) }
  }

  const canSubmit = Boolean(config && !recovery && !polzaRecovering && !polzaRepricing && authStatus === 'authed' && prompt.trim() && selectedModel && !submitting && !activeJob && (mode === 'text_to_video' || (mode === 'image_to_video' && firstFrame) || (mode === 'first_last_frame' && firstFrame && lastFrame) || (mode === 'reference_to_video' && references.length)) && (!selectedIsPolza || Boolean(polzaQuote && polzaState !== 'accepted')))
  const submit = async (replayOnly = false) => {
    if (replayOnly || selectedIsPolza) {
      if (!accountId || !polzaPurchases || !prompt.trim() || submitting
          || (replayOnly ? !polzaRecovering : !canSubmit)) return
      clip.clear();setSubmitting(true); setError('')
      try {
        const result = await polzaPurchases.submit(accountId,prompt,polzaQuote || undefined,replayOnly)
        const attempt = polzaPurchases.read(accountId)
        setPolzaAttempt(attempt ? { owner: accountId, state: attempt.state } : null)
        if (result.state === 'accepted') { await loadHistory(); return }
        if (result.state === 'restore_prompt') setError('Верните исходное описание, чтобы проверить тот же запрос.')
        else if (result.state === 'unknown') setError('Подтверждения пока нет. Проверьте тот же запрос, не запускайте новый.')
        else if (result.state === 'rejected' && result.reason === 'POLZA_VIDEO_QUOTE_CHANGED') {
          setPolzaPriceOwner(accountId); setPolzaOffer(null); setPolzaRefresh(n => n + 1)
          setError('Цена изменилась. Проверьте новую цену перед запуском.')
        } else if (result.state !== 'busy') setError('Запрос не принят. Проверьте цену, описание и баланс.')
      } catch {
        setError('Не удалось проверить сохранённый запрос. Новый запрос не запущен.')
      } finally { setSubmitting(false) }
      return
    }
    if (!requestBody || !canSubmit) return
    try {
      if (accountId && polzaPurchases?.read(accountId)?.state === 'pending') {
        setPolzaAttempt({ owner: accountId, state: 'pending' }); return
      }
    } catch { setError('Не удалось проверить сохранённые запросы. Новый запрос не запущен.'); return }
    const submittedAt = new Date().toISOString()
    const optimisticId = `local-video-${Date.now()}`
    const optimisticJob: VideoJob = {
      id: optimisticId,
      mode,
      status: 'submitting',
      progress: 4,
      prompt: prompt.trim(),
      createdAt: submittedAt,
      model: selectedModel?.id || modelId,
      duration,
      resolution,
      aspectRatio,
      generateAudio,
    }
    setSubmitting(true); setError(''); clip.clear();setPreviewCleared(false); setSelectedHistoryImage(null)
    setActiveJob(optimisticJob)
    setSelectedJob(optimisticJob)
    setHistory((items) => [optimisticJob, ...items.filter((item) => item.id !== optimisticId)])
    try {
      const response = await apiFetch('/video/generate', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(requestBody) })
      if (!response.ok) throw new Error(await responseError(response, 'Не удалось запустить видео.'))
      const data = await response.json() as VideoJob & { tokenBalance?: number }
      const job = { ...optimisticJob, ...data, mode, prompt: prompt.trim(), createdAt: submittedAt, model: selectedModel?.id || modelId, duration, resolution, aspectRatio, generateAudio }
      setActiveJob(job)
      setSelectedJob((current) => current?.id === optimisticId ? job : current)
      setHistory((items) => [job, ...items.filter((item) => item.id !== optimisticId && item.id !== job.id)])
      if (Number.isFinite(Number(data.tokenBalance))) onTokenBalanceChange?.(Number(data.tokenBalance))
      await loadHistory()
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : 'Не удалось запустить видео.'
      const failedJob = { ...optimisticJob, status: 'failed', progress: 0, error: message }
      setActiveJob((current) => current?.id === optimisticId ? null : current)
      setSelectedJob((current) => current?.id === optimisticId ? failedJob : current)
      setHistory((items) => items.filter((item) => item.id !== optimisticId))
      setError(message)
    } finally { setSubmitting(false) }
  }
  const deleteVideo = async (job: VideoJob) => {
    if (!job.galleryVideoId || !window.confirm('Удалить видео из галереи и хранилища? Файл будет удалён без восстановления.')) return
    const response = await apiFetch(`/gallery/videos/${encodeURIComponent(job.galleryVideoId)}`, { method: 'DELETE' })
    if (!response.ok) { setError(await responseError(response, 'Не удалось удалить видео.')); return }
    setHistory((items) => items.filter((item) => item.id !== job.id)); setSelectedJob(null); setPreviewCleared(true); setMenuOpen(false)
  }
  const clearPreview = () => { clip.clear(); setSelectedJob(null); setSelectedHistoryImage(null); setPreviewCleared(true); setMenuOpen(false) }
  const copyVideoLink = async (job: VideoJob) => {
    const url = new URL(job.videoUrl || '', window.location.origin).toString()
    await navigator.clipboard.writeText(url)
    setNotice('Ссылка на видео скопирована.')
    setShareOpen(false)
  }
  const shareVideo = async (job: VideoJob) => {
    const url = new URL(job.videoUrl || '', window.location.origin).toString()
    try {
      const response = await fetch(url, { credentials: 'include' })
      if (!response.ok) throw new Error('Не удалось подготовить видео для отправки.')
      const blob = await response.blob()
      const file = new File([blob], `izo-asa-${job.id}.mp4`, { type: blob.type || 'video/mp4' })
      if (navigator.share && (!navigator.canShare || navigator.canShare({ files: [file] }))) {
        await navigator.share({ title: 'Видео ИЗО АСА', text: job.prompt, files: [file] })
      } else if (navigator.share) {
        await navigator.share({ title: 'Видео ИЗО АСА', text: job.prompt, url })
      } else {
        await navigator.clipboard.writeText(url)
        setNotice('Ссылка на видео скопирована.')
      }
    } catch (reason) {
      if (reason instanceof DOMException && reason.name === 'AbortError') return
      setError(reason instanceof Error ? reason.message : 'Не удалось поделиться видео.')
    } finally {
      setShareOpen(false)
    }
  }
  const feedPublicationUrl = (publicationId: string) => `/feed?tab=new#work-${encodeURIComponent(publicationId)}`
  const waitForFeedPublication = async (publicationId: string) => {
    for (let attempt = 0; attempt < 120; attempt += 1) {
      const response = await apiFetch(`/feed/publications/${encodeURIComponent(publicationId)}/status`)
      if (!response.ok) throw new Error(await responseError(response, 'Не удалось проверить публикацию видео.'))
      const data = await response.json() as {
        publication?: { status?: VideoJob['publicationStatus']; feed_url?: string | null; media_error?: string | null }
      }
      const status = data.publication?.status
      if (status === 'published') return data.publication?.feed_url || feedPublicationUrl(publicationId)
      if (status === 'failed') throw new Error(data.publication?.media_error || 'Не удалось подготовить видео для ленты.')
      await new Promise((resolve) => window.setTimeout(resolve, 1500))
    }
    throw new Error('Подготовка видео заняла слишком много времени. Публикация продолжится в фоне.')
  }
  const openVideoPublish = (job: VideoJob) => {
    setShareOpen(false)
    if (job.published && job.publicationId) {
      window.location.href = feedPublicationUrl(job.publicationId)
      return
    }
    if (job.publicationStatus === 'preparing') {
      setNotice('Видео уже готовится к публикации.')
      return
    }
    if (!config?.feedPublicationEnabled || !job.galleryVideoId) {
      setNotice(job.galleryVideoId ? 'Публикация видео временно недоступна.' : 'Дождитесь сохранения видео в галерею.')
      return
    }
    setPublishTitle('')
    setPublishDescription('')
    setPublishVisibility('open')
    setPublishCategory('other')
    setPublishTags('')
    setPublishJob(job)
  }
  const submitVideoPublish = async () => {
    if (!publishJob?.galleryVideoId || publishBusy) return
    const title = publishTitle.trim()
    if (!title) { setNotice('Укажите название публикации.'); return }
    setPublishBusy(true); setError('')
    try {
      const response = await apiFetch('/feed/publications', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          videoId: publishJob.galleryVideoId,
          title,
          description: publishDescription.trim(),
          promptVisibility: publishVisibility,
          allowRecreate: false,
          category: publishCategory,
          tags: publishTags.split(',').map((item) => item.trim()).filter(Boolean).slice(0, 8),
        }),
      })
      if (!response.ok) throw new Error(await responseError(response, 'Не удалось опубликовать видео.'))
      const data = await response.json() as { publication?: { id?: string; status?: VideoJob['publicationStatus'] } }
      const publicationId = data.publication?.id || null
      const publicationStatus = data.publication?.status || 'preparing'
      const applyPublication = (item: VideoJob) => item.id === publishJob.id
        ? { ...item, publicationId, publicationStatus, published: publicationStatus === 'published' }
        : item
      setHistory((items) => items.map(applyPublication))
      setSelectedJob((item) => item ? applyPublication(item) : item)
      setPublishJob(null)
      setNotice(publicationStatus === 'published' ? 'Видео опубликовано в ленту.' : 'Видео готовится к публикации…')
      await loadHistory()
      if (!publicationId) throw new Error('Сервер не вернул идентификатор публикации.')
      const feedUrl = publicationStatus === 'published'
        ? feedPublicationUrl(publicationId)
        : await waitForFeedPublication(publicationId)
      window.location.href = feedUrl
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Не удалось опубликовать видео.')
    } finally {
      setPublishBusy(false)
    }
  }
  const applySettings = (job: VideoJob) => {
    setMode(job.mode); setPrompt(job.prompt || ''); setDuration(Number(job.duration || duration)); setResolution(job.resolution || resolution); setAspectRatio(job.aspectRatio || aspectRatio); setGenerateAudio(Boolean(job.generateAudio));
    clip.clear();setPreviewCleared(false)
    const candidates = catalogForMode(config, job.mode); syncModelDefaults(candidates.find((item) => item.id === job.model) || candidates[0])
    window.setTimeout(() => {
      if (window.matchMedia('(max-width: 820px)').matches) document.querySelector('.video-composer')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
      else promptTextareaRef.current?.focus()
    }, 0)
  }

  const historyImageSource = (item: GalleryImage) => item.url || item.viewerSrc || item.src || item.thumbnailUrl || ''
  const animateHistoryImage = (item: GalleryImage) => {
    const source = historyImageSource(item)
    if (!source) return
    setMode('image_to_video')
    setFirstFrame(apiUrl(source))
    setPrompt((current) => current.trim() ? current : VIDEO_SOURCE_DEFAULT_PROMPT)
    setSelectedHistoryImage(item)
    setSelectedJob(null)
    setAutoPlayJobId('')
    clip.clear();setPreviewCleared(false)
    window.setTimeout(() => {
      if (window.matchMedia('(max-width: 820px)').matches) {
        document.querySelector('.video-composer')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
      } else {
        promptTextareaRef.current?.focus()
      }
    }, 0)
  }

  const selectHistoryVideo = (job: VideoJob, tile?: HTMLButtonElement) => {
    if (historyClickSuppressedRef.current) return
    const replayCurrentSelection = selectedJob?.id === job.id
    setSelectedHistoryImage(null)
    setSelectedJob(job)
    clip.clear();setPreviewCleared(false)
    setAutoPlayJobId(job.videoUrl ? job.id : '')
    const tileVideo = tile?.querySelector('video')
    if (tileVideo && job.videoUrl) {
      tileVideo.currentTime = 0
      void tileVideo.play().catch(() => undefined)
    }
    if (replayCurrentSelection && job.videoUrl) {
      for (const player of [stageVideoRef.current, contextVideoRef.current]) {
        if (!player) continue
        player.currentTime = 0
        void player.play().catch(() => undefined)
      }
    }
  }

  const startHistoryDrag = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 || !historyStripRef.current) return
    historyPointerRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      scrollLeft: historyStripRef.current.scrollLeft,
      moved: false,
    }
  }

  const moveHistoryDrag = (event: ReactPointerEvent<HTMLDivElement>) => {
    const strip = historyStripRef.current
    const state = historyPointerRef.current
    if (!strip || state.pointerId !== event.pointerId) return
    const delta = event.clientX - state.startX
    if (Math.abs(delta) > 5 && !state.moved) {
      state.moved = true
      strip.setPointerCapture(event.pointerId)
      strip.classList.add('dragging')
    }
    if (state.moved) {
      event.preventDefault()
      strip.scrollLeft = state.scrollLeft - delta
    }
  }

  const finishHistoryDrag = (event: ReactPointerEvent<HTMLDivElement>) => {
    const strip = historyStripRef.current
    const state = historyPointerRef.current
    if (!strip || state.pointerId !== event.pointerId) return
    historyClickSuppressedRef.current = state.moved
    historyPointerRef.current.pointerId = -1
    strip.classList.remove('dragging')
    if (strip.hasPointerCapture(event.pointerId)) strip.releasePointerCapture(event.pointerId)
    window.setTimeout(() => { historyClickSuppressedRef.current = false }, 0)
  }

  const sourceCard = (target: FrameKey, value: string, title: string, note: string, index = -1) => (
    <div key={`${target}-${index}-${title}`} className={`video-source${value ? ' filled' : ' clickable'}`} role={!value ? 'button' : undefined} tabIndex={!value ? 0 : undefined} onClick={!value ? () => openUpload(target) : undefined} onKeyDown={!value ? (event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); openUpload(target) } } : undefined} onDragOver={(event) => event.preventDefault()} onDrop={(event) => void handleDrop(target, event)}>
      {value ? <img key={value.startsWith('data:')?'upload':value} src={value} alt={title} onError={()=>{
        if(target==='first'||target==='last')removeImage(target,index)
        else setReferences(current=>current.filter(source=>source!==value))
      }} /> : <ImagePlus aria-hidden="true" />}
      <div><strong>{title}</strong><span>{value ? 'Кадр добавлен' : note}</span></div>
      <div className="video-source-actions">
        <button type="button" onClick={(event) => { event.stopPropagation(); openUpload(target) }} title="Загрузить с устройства"><Upload /><span>Загрузить</span></button>
        <button type="button" onClick={(event) => { event.stopPropagation(); void openGallery(target) }} title="Выбрать из галереи"><Images /><span>Галерея</span></button>
        {value && <button type="button" onClick={(event) => { event.stopPropagation(); removeImage(target, index) }} title="Убрать"><X /></button>}
      </div>
    </div>
  )

  const sourceInputs = (placement: 'desktop' | 'mobile') => mode !== 'text_to_video' ? <section className={`video-inputs video-${placement}-inputs`}><h2>Исходные материалы</h2>
    {mode === 'image_to_video' && sourceCard('first', firstFrame, 'Исходный кадр', 'Фото, которое нужно оживить')}
    {mode === 'first_last_frame' && <div className="video-input-pair">{sourceCard('first', firstFrame, 'Начало', 'Первый кадр')}{sourceCard('last', lastFrame, 'Конец', 'Последний кадр')}</div>}
    {mode === 'reference_to_video' && <div className="video-reference-inputs">{references.map((value, index) => sourceCard('reference', value, `Референс ${index + 1}`, '', index))}{references.length < 4 && sourceCard('reference', '', 'Добавить референс', 'До четырёх изображений')}</div>}
  </section> : null

  const shownImage = clip.url || previewCleared ? null : selectedHistoryImage
  const shownJob = clip.url || previewCleared || shownImage ? null : selectedJob || activeJob
  const modeMeta = MODE_META.find((item) => item.id === mode) || MODE_META[0]
  const stageRatio = shownImage?.aspectRatio || (shownImage?.width && shownImage?.height ? `${shownImage.width}:${shownImage.height}` : null) || shownJob?.aspectRatio || aspectRatio
  const mediaHistory = useMemo(() => {
    const own = [
    ...history.map((item) => ({ kind: 'video' as const, createdAt: item.createdAt, item })),
    ...imageHistory.map((item) => ({ kind: 'image' as const, createdAt: item.createdAt || '', item })),
    ]
    const fallback = [
      ...feedHistory.videos.map((item) => ({ kind: 'video' as const, createdAt: item.createdAt, item })),
      ...feedHistory.images.map((item) => ({ kind: 'image' as const, createdAt: item.createdAt || '', item })),
    ]
    return (own.length ? own : fallback).sort((a, b) => String(b.createdAt).localeCompare(String(a.createdAt)))
  }, [feedHistory, history, imageHistory])
  const orderedAspectRatios = useMemo(() => {
    const ratios = selectedModel?.supportedAspectRatios || []
    return [...ratios].sort((a, b) => {
      const aIndex = PRIMARY_ASPECT_RATIOS.indexOf(a)
      const bIndex = PRIMARY_ASPECT_RATIOS.indexOf(b)
      return (aIndex < 0 ? 99 : aIndex) - (bIndex < 0 ? 99 : bIndex)
    })
  }, [selectedModel])
  const primaryAspectRatios = useMemo(() => {
    const first = orderedAspectRatios.slice(0, 4)
    if (first.includes(aspectRatio) || !orderedAspectRatios.includes(aspectRatio)) return first
    return [...first.slice(0, 3), aspectRatio]
  }, [aspectRatio, orderedAspectRatios])
  const visibleAspectRatios = formatExpanded ? orderedAspectRatios : primaryAspectRatios
  const visibleEstimate = estimateKey === estimateRequestKey ? estimate : null
  const visibleEstimateLoading = Boolean(estimateRequest && (estimateLoading || estimateKey !== estimateRequestKey))
  const currentRate = visibleEstimate && duration > 0 ? visibleEstimate.chargedTokens / duration : null
  const selectedTokenKind = videoTokenVisualKind(selectedModel)
  const shownElapsed = formatElapsed(shownJob?.createdAt, shownJob?.completedAt, clockNow)
  const viewingActiveJob = Boolean(activeJob && shownJob?.id === activeJob.id)
  const findJobModel = (job: VideoJob) => config?.modes[job.mode]?.find((item) => item.id === job.model)
  const jobModelLabel = (job: VideoJob) => publicModel(job.publicModelLabel, shortModelName(findJobModel(job)))
  const toastText = error ? studioMessage(error) : notice
  const toastKind = error ? 'error' : 'success'

  useEffect(() => {
    if (!autoPlayJobId || shownJob?.id !== autoPlayJobId) return
    for (const player of [stageVideoRef.current, contextVideoRef.current]) {
      if (!player) continue
      player.currentTime = 0
      void player.play().catch(() => undefined)
    }
  }, [autoPlayJobId, shownJob?.id, shownJob?.videoUrl])

  return <main className="video-studio">
    {toastText && <div className={`video-toast ${toastKind}`} role={toastKind === 'error' ? 'alert' : 'status'} aria-live={toastKind === 'error' ? 'assertive' : 'polite'}>
      {toastKind === 'error' ? <AlertTriangle aria-hidden="true" /> : <CheckCircle2 aria-hidden="true" />}
      <span><b>{toastKind === 'error' ? 'Нужно обратить внимание' : 'Готово'}</b><small>{toastText}</small></span>
      <button type="button" aria-label="Закрыть уведомление" onClick={() => toastKind === 'error' ? setError('') : setNotice('')}><X /></button>
    </div>}
    {publishJob && <div className="video-publish-overlay" role="dialog" aria-modal="true" aria-labelledby="video-publish-title" onClick={() => !publishBusy && setPublishJob(null)}><div className="video-publish-dialog" onClick={(event) => event.stopPropagation()}>
      <header><div><Sparkles /><div><span>Публичная карточка</span><h2 id="video-publish-title">Опубликовать видео в ленту</h2></div></div><button type="button" aria-label="Закрыть" disabled={publishBusy} onClick={() => setPublishJob(null)}><X /></button></header>
      {publishJob.videoUrl && <video src={publishJob.videoUrl} muted playsInline preload="metadata" />}
      <label><span>Название публикации</span><input value={publishTitle} maxLength={120} autoFocus onChange={(event) => setPublishTitle(event.target.value)} /></label>
      <label><span>Описание</span><textarea value={publishDescription} maxLength={700} rows={3} placeholder="Коротко расскажите о работе" onChange={(event) => setPublishDescription(event.target.value)} /></label>
      <div className="video-publish-grid">
        <label><span>Промпт</span><select value={publishVisibility} onChange={(event) => setPublishVisibility(event.target.value as 'open' | 'partial' | 'hidden')}><option value="open">Показывать полностью</option><option value="partial">Показывать частично</option><option value="hidden">Скрыть</option></select></label>
        <label><span>Категория</span><select value={publishCategory} onChange={(event) => setPublishCategory(event.target.value)}><option value="art">Искусство</option><option value="photo">Фото</option><option value="design">Дизайн</option><option value="character">Персонаж</option><option value="product">Продукт</option><option value="architecture">Архитектура</option><option value="other">Другое</option></select></label>
      </div>
      <label><span>Теги</span><input value={publishTags} maxLength={200} placeholder="кино, движение, неон" onChange={(event) => setPublishTags(event.target.value)} /></label>
      <p>Для ленты будет создана отдельная сжатая копия. Приватный оригинал в галерее не изменится.</p>
      <footer><button type="button" disabled={publishBusy} onClick={() => setPublishJob(null)}>Отмена</button><button className="primary" type="button" disabled={publishBusy || !publishTitle.trim()} onClick={() => void submitVideoPublish()}>{publishBusy ? <LoaderCircle className="spin" /> : <Sparkles />} Опубликовать</button></footer>
    </div></div>}
    <input ref={fileRef} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={(event) => void handleFile(event)} />
    <section className="video-shell">
      <aside className="video-composer" aria-label="Настройки видеогенерации">
        <div className="video-composer-scroll">
          <header className="video-composer-title">
            <h1><Film aria-hidden="true"/>Генерация видео</h1>
            {config?.videoStorage && <span title="Одновременно хранимые ролики в вашей галерее">{config.videoStorage.used} / {config.videoStorage.limit} в галерее</span>}
          </header>
          <div className="video-mode-tabs" role="tablist" aria-label="Способ создания">
            {MODE_META.map((item) => <button key={item.id} type="button" role="tab" aria-selected={mode === item.id} className={mode === item.id ? 'active' : ''} onClick={() => selectMode(item.id)}><strong>{item.label}</strong><small>{item.note}</small></button>)}
          </div>

          {sourceInputs('desktop')}
          {studioEligible && <PolzaStudio route={{
            host:studioHost,hasNative:!!models.length,nativeActive:!!activeJob||submitting||polzaRecovering,studio:showStudio,
            nativeLoading:loading, nativeFailed:!loading && (!config || !!config.providerCataloguePending),
            locked:lockedVideoLinks.length>0 || (!!config?.availability?.[mode]?.enabled && config?.availability?.[mode]?.tariff===0),
            retryNative:()=>{setLoading(true);retryConfig(v=>v+1)},
            choose:setStudio,current:clip.url}} refresh={onStudioRefresh} preview={clip.show} beginPreview={clip.begin} onVideo={(ready,loaded)=>setStudioMode(ready?mode:loaded?'empty-'+mode:'')} kind="video"  textVideo={mode==='text_to_video'} frame={firstFrame} account={accountId} />}
          {!!models.length&&recovery&&<p role="status">{recovery}</p>}
          {history.some(job=>job.reviewRequired&&job!==shownJob)&&<p role="status">Есть запрос на проверке. Не запускайте его повторно до сверки списания.</p>}
          {showStudio ? (!models.length && lockedVideoLinks.length ? <div className="video-model-list">{lockedVideoLinks}</div> : null) : loading ? <div role="status" className="video-loading"><LoaderCircle className="spin" /> Загружаем модели</div> : models.length ? <>
          <section className="video-prompt">
            <div className="video-prompt-heading">
              <b>Что происходит в кадре?</b>
              <div className="video-prompt-heading-controls">
                <div ref={durationMenuRef} className="video-duration-control" onKeyDown={handleDurationKeyDown}>
                  <button ref={durationTriggerRef} className="video-duration-trigger" type="button" aria-label={`Длительность видео: ${secondsLabel(duration)}`} aria-haspopup="listbox" aria-expanded={durationOpen} onClick={() => setDurationOpen((value) => !value)}>
                    <Clock3 aria-hidden="true" /><span>{secondsLabel(duration)}</span><ChevronDown className={durationOpen ? 'open' : ''} aria-hidden="true" />
                  </button>
                  {durationOpen && <div className="video-duration-menu" role="listbox" aria-label="Выберите длительность видео">
                    {durationOptions.map((value) => <button key={value} className="video-duration-option" type="button" role="option" data-value={value} aria-selected={duration === value} onClick={() => selectDuration(value)}><span>{secondsLabel(value)}</span>{duration === value && <i aria-hidden="true" />}</button>)}
                  </div>}
                </div>
                <button className="video-guide-button" type="button" aria-label="Инструкция по созданию видео" onClick={() => setGuideOpen(true)}><CircleHelp aria-hidden="true" /></button>
              </div>
            </div>
            <div className="video-prompt-field">
              <textarea ref={promptTextareaRef} value={prompt} maxLength={3000} placeholder="Опишите сцену, действия, движение камеры и атмосферу" onChange={(event) => { setPrompt(event.target.value); setLastImprovedPrompt('') }} />
              <small>{prompt.length} / 3000</small>
              {prompt && <button className="video-prompt-clear" type="button" title="Очистить промпт" aria-label="Очистить промпт" onClick={() => { setPrompt(''); setLastImprovedPrompt(''); promptTextareaRef.current?.focus() }}><X /></button>}
            </div>
          </section>
          <div className="video-prompt-actions">
            <button type="button" className={voiceRecording ? 'recording' : ''} disabled={voiceBusy} aria-pressed={voiceRecording} onClick={() => void toggleVoiceInput()}>{voiceRecording && <i aria-hidden="true" />}<Mic2 /> {voiceBusy ? 'Распознаю…' : voiceRecording ? 'Стоп' : 'Голос'}</button>
            <button type="button" disabled={!prompt.trim() || improveBusy || lastImprovedPrompt === prompt} onClick={() => void improvePrompt()}><WandSparkles /> {improveBusy ? 'Улучшаю…' : lastImprovedPrompt === prompt ? 'Улучшено' : 'Улучшить'}</button>
            <button type="button" title="Показать следующий пример сцены" onClick={useNextExample}><Sparkles /> Пример</button>
          </div>
          <section className={`video-audio-row${selectedModel?.generateAudio === false ? ' disabled' : ''}`} aria-label="Звук в ролике">
            <div className="video-audio-summary">
              {generateAudio && selectedModel?.generateAudio !== false ? <Volume2 /> : <VolumeX />}
              <span><b>Звук в ролике</b><small>{selectedModel?.generateAudio === false ? 'Эта модель не поддерживает звук' : `Создаёт ${shortModelName(selectedModel)} вместе с видео`}</small></span>
            </div>
              <label className="video-audio-switch">
                <input type="checkbox" checked={generateAudio && selectedModel?.generateAudio !== false} disabled={selectedModel?.generateAudio === false} onChange={(event) => setGenerateAudio(event.target.checked)} />
                <i />
                <span>{selectedModel?.generateAudio === false ? 'Недоступно' : generateAudio ? 'Включён' : 'Выключен'}</span>
              </label>
            <div className={`video-live-price ${tokenVisualClass(selectedTokenKind)}`} aria-live="polite" title={tokenVisualLabel(selectedTokenKind)}>
              <strong>{visibleEstimateLoading ? 'Считаем…' : visibleEstimate ? `${visibleEstimate.chargedTokens} ток. за ${secondsLabel(duration)}` : '—'}</strong>
              <small>{currentRate ? `≈ ${formatTokenRate(currentRate)} ток./с` : 'текущая цена'}</small>
            </div>
          </section>

          <section className="video-settings-section video-visual-settings">
            <div className="video-setting-label"><span>Формат</span></div>
            <div className="video-format-controls">
              <div className="video-format-tabs">{visibleAspectRatios.map((value) => <button key={value} type="button" className={aspectRatio === value ? 'active' : ''} onClick={() => setAspectRatio(value)} title={`Формат ${value} · качество ${resolution}`}><i style={{ aspectRatio: aspectStyle(value), width: aspectPreviewWidth(value) }} /><span>{value}</span></button>)}</div>
              {orderedAspectRatios.length > 4 && <button className="video-format-more" type="button" aria-label={formatExpanded ? 'Скрыть дополнительные форматы' : `Показать ещё ${orderedAspectRatios.length - 4} формата`} title={formatExpanded ? 'Скрыть дополнительные форматы' : `Показать ещё ${orderedAspectRatios.length - 4} формата`} aria-expanded={formatExpanded} onClick={() => setFormatExpanded((value) => !value)}><span>{orderedAspectRatios.length - 4}</span><ChevronDown className={formatExpanded ? 'open' : ''} /></button>}
            </div>
          </section>

          <section className="video-params">
            <div className="video-setting-label"><span>Качество</span></div>
            <div className="video-resolution-tabs">{resolutionOptions.map((option) => <button key={option.label} type="button" disabled={!option.supported} className={resolution.toLowerCase() === option.value.toLowerCase() ? 'active' : ''} onClick={() => option.supported && setResolution(option.value)} title={option.supported ? `Качество ${option.label} · формат ${aspectRatio}` : `${shortModelName(selectedModel)} не поддерживает ${option.label}`}>{option.label}</button>)}</div>
            <h2>Модель</h2>
            <div className="video-quality-tabs">{QUALITY_META.map((item) => {
              const presetModel = qualityChoices[item.id]
              const presetEstimate = qualityEstimates[item.id]
              const presetDuration = presetModel?.supportedDurations.includes(duration) ? duration : (presetModel?.supportedDurations[0] || duration)
              const presetRate = presetEstimate && presetDuration > 0 ? presetEstimate.chargedTokens / presetDuration : null
              const presetTokenKind = videoTokenVisualKind(presetModel)
              return <button type="button" key={item.id} className={quality === item.id && selectedModel?.id === presetModel?.id ? 'active' : ''} onClick={() => selectQuality(item.id)}>
                <span><strong>{item.label}</strong><b className={tokenVisualClass(presetTokenKind)} title={tokenVisualLabel(presetTokenKind)}>{presetRate ? `≈ ${formatTokenRate(presetRate)} ток./с` : 'Считаем…'}</b></span>
                <small>{shortModelName(presetModel)}</small>
                <em className={tokenVisualClass(presetTokenKind)}>{presetEstimate ? `${presetEstimate.chargedTokens} ток. за ${secondsLabel(presetDuration)}` : 'Цена уточняется'}</em>
              </button>
            })}</div>
            <button type="button" className="video-pro" onClick={() => setProOpen((value) => !value)}><Settings2 /><span><b>Выбрать модель</b><small>{shortModelName(selectedModel)}</small></span><ChevronDown className={proOpen ? 'open' : ''} /></button>
            {proOpen && <div className="video-model-list">{models.map((model) => <button key={model.id} type="button" className={selectedModel?.id === model.id ? 'active' : ''} onClick={() => syncModelDefaults(model)}><span><strong>{publicModel(model.name)}</strong></span><p>{publicVideoDescription(model)}</p><small>{publicVideoSpecs(model)}</small></button>)}{lockedVideoLinks}</div>}
          </section>
        </> : studioAvailable&&!lockedVideoLinks.length ? null : <div className="video-empty-models">{studioAvailable?'':(config?.availability?.[mode]?.tariff===0 && config?.availability?.[mode]?.enabled ? 'Для этого режима нужен другой тариф.' : '') || (!config ? 'Не удалось загрузить модели.' : 'Для этого режима пока нет доступных моделей.')}{lockedVideoLinks.length > 0 && <div className="video-model-list">{lockedVideoLinks}</div>}</div>}
        </div>
        {polzaRecovering && <div role="status"><p>У вас есть незавершённый запрос. Введите исходное описание.</p>{(loading || !models.length) && <div className="video-prompt-field"><textarea ref={promptTextareaRef} value={prompt} maxLength={3000} placeholder="Опишите сцену, действия, движение камеры и атмосферу" onChange={(event) => { setPrompt(event.target.value); setLastImprovedPrompt('') }} /></div>}<button type="button" disabled={submitting || !prompt.trim()} onClick={() => void submit(true)}>Проверить исходный запрос</button></div>}
        {!showStudio && selectedIsPolza && <div role="status">{polzaQuote && <p>1 с · 480p · {polzaQuote.priceRub} ₽ · {polzaQuote.credits} ток.</p>}</div>}
        {polzaState === 'accepted' && accountId && polzaPurchases && <div role="status"><button type="button" disabled={submitting || !!activeJob} onClick={() => void polzaPurchases.clearAccepted(accountId).then(cleared => { if (cleared) setPolzaAttempt(null) })}>Новый запуск</button></div>}
              {!loading && !showStudio && <button className={`video-generate${submitting || activeJob ? ' is-generating' : ''}`} type="button" disabled={!canSubmit} title={authStatus === 'anon' ? 'Войдите, чтобы создать видео' : undefined} onClick={() => void submit()}>{submitting || activeJob ? <LoaderCircle className="spin" /> : <Sparkles />}<span>{authStatus === 'anon' ? 'Войдите, чтобы создать' : submitting ? 'Запускаем видео' : activeJob ? 'Создаём видео' : 'Создать видео'}</span><b className={tokenVisualClass(selectedTokenKind)} title={tokenVisualLabel(selectedTokenKind)}>{authStatus === 'anon' ? 'После входа' : visibleEstimateLoading ? 'Считаем…' : visibleEstimate ? `${visibleEstimate.chargedTokens} ток.` : models.length ? '—' : 'Недоступно'}</b></button>}
      </aside>

      <section className="video-result">
        <section className="video-mobile-mode" aria-label="Способ создания видео">
          <button className="video-mobile-mode-trigger" type="button" aria-expanded={mobileModeOpen} onClick={() => setMobileModeOpen((value) => !value)}>
            <span><b>{modeMeta.label}</b><em>{modeMeta.note}</em></span>
            <ChevronDown className={mobileModeOpen ? 'open' : ''} />
          </button>
          {mobileModeOpen && <div className="video-mobile-mode-menu" role="listbox">{MODE_META.map((item) => <button key={item.id} type="button" role="option" aria-selected={mode === item.id} className={mode === item.id ? 'active' : ''} onClick={() => selectMode(item.id)}><strong>{item.label}</strong><small>{item.note}</small></button>)}</div>}
        </section>
          {sourceInputs('mobile')}
        <div className="video-stage-wrap"><div className="video-stage" style={{ aspectRatio: aspectStyle(stageRatio) }}>
          <div className="video-stage-overlay">
            {activeJob && !viewingActiveJob && <button className="video-active-return" type="button" onClick={() => { setSelectedHistoryImage(null); setSelectedJob(activeJob); clip.clear();setPreviewCleared(false) }}><LoaderCircle className="spin" /><span>{statusLabel(activeJob.status)} · {Math.max(4, activeJob.progress || 4)}%</span><b>Вернуться</b></button>}
            <div className="video-stage-actions">
              {clip.url&&<><a href={clip.url} download><Download/> Скачать</a><button type="button" onClick={clip.clear}>Закрыть ролик</button></>}
              {shownImage && <button type="button" onClick={() => animateHistoryImage(shownImage)}><Sparkles /> <span>Оживить изображение</span></button>}
              {shownJob?.videoUrl && <a href={shownJob.videoUrl} download title="Скачать"><Download /> <span>Скачать</span></a>}
              {shownJob?.videoUrl && <div className="video-share"><button type="button" aria-expanded={shareOpen} onClick={() => setShareOpen((value) => !value)}><Share2 /> <span>Поделиться</span></button>{shareOpen && <div className="video-share-menu">
                <button type="button" onClick={() => openVideoPublish(shownJob)}><Sparkles /> {shownJob.published ? 'Открыть в ленте' : shownJob.publicationStatus === 'preparing' ? 'Готовим публикацию' : 'В ленту'}</button>
                <button type="button" onClick={() => void shareVideo(shownJob)}><Share2 /> Поделиться через устройство</button>
                <button type="button" onClick={() => void copyVideoLink(shownJob)}><Copy /> Копировать ссылку</button>
              </div>}</div>}
              {shownJob && <div className="video-more"><button type="button" title="Другие действия" onClick={() => setMenuOpen((value) => !value)}><MoreVertical /></button>{menuOpen && <div><button type="button" onClick={clearPreview}><X /> Очистить предпросмотр</button>{shownJob.galleryVideoId && <button className="destructive" type="button" onClick={() => void deleteVideo(shownJob)}><Trash2 /> Удалить из галереи</button>}</div>}</div>}
            </div>
          </div>
          {clip.url?<video src={clip.url} key={clip.url} controls playsInline preload="metadata"/> : shownImage && historyImageSource(shownImage) ? <img className="video-stage-image" src={apiUrl(historyImageSource(shownImage))} alt={shownImage.promptOriginal || 'Изображение из истории'} />
            : shownJob?.status === 'completed' && shownJob.videoUrl ? <video ref={stageVideoRef} key={shownJob.videoUrl} src={shownJob.videoUrl} controls autoPlay={autoPlayJobId === shownJob.id} muted={autoPlayJobId === shownJob.id} playsInline preload="metadata" />
            : shownJob?.reviewRequired ? <div className="video-stage-message" role="status"><Film /><strong>Запрос на проверке</strong><p>{studioMessage(shownJob.error,'Не запускайте его повторно.')}</p></div>
            : shownJob && !['failed', 'cancelled', 'expired'].includes(shownJob.status) ? <div className="video-progress"><Film /><strong>{statusLabel(shownJob.status)}</strong><p>{shownElapsed || 'Только что'} · Можно продолжать работать — результат появится автоматически.</p><div><i style={{ width: `${Math.max(8, shownJob.progress || 10)}%` }} /></div><small>{shownJob.progress || 10}%</small></div>
            : shownJob?.error ? <div className="video-stage-message error"><RotateCcw /><strong>Видео не создано</strong><p>{studioMessage(shownJob.error,'Попробуйте ещё раз позже.')}</p><button type="button" onClick={() => setSelectedJob(null)}>Попробовать снова</button></div>
            : <>
              <img className="video-stage-placeholder-bg" src={mode==='image_to_video' && firstFrame ? firstFrame : previewPlaceholderUrl} alt="" aria-hidden="true" />
              <span className="video-stage-placeholder-vignette" aria-hidden="true" />
              <div className="video-stage-message"><Play /><strong>{mode === 'image_to_video' && firstFrame ? 'Кадр готов' : 'Видео появится здесь'}</strong><p>{mode === 'image_to_video' && firstFrame ? 'Опишите движение и нажмите «Создать видео».' : modeMeta.empty}</p></div>
            </>}
        </div></div>
      </section>

        <div className="video-result-shelf">
          <div className="sv-host" ref={setStudioHost}/>
          <section className="video-history" aria-label="История изображений и видео">
            {mediaHistory.length ? <div className="video-history-list" ref={historyStripRef} onPointerDown={startHistoryDrag} onPointerMove={moveHistoryDrag} onPointerUp={finishHistoryDrag} onPointerCancel={finishHistoryDrag}>{mediaHistory.map((entry) => {
              if (entry.kind === 'image') {
                const item = entry.item
                const source = historyImageSource(item)
                return <button key={`image-${item.id}`} type="button" data-media-kind="image" className={!previewCleared && selectedHistoryImage?.id === item.id ? 'active' : ''} onClick={() => { if (historyClickSuppressedRef.current) return; setSelectedHistoryImage(item); setSelectedJob(null); clip.clear();setPreviewCleared(false); setAutoPlayJobId('') }} style={{ aspectRatio: item.width && item.height ? `${item.width} / ${item.height}` : undefined }} title="Изображение из истории · нажмите, чтобы открыть" aria-label="Фото из истории">
                  {source ? <img src={apiUrl(item.thumbnailUrl || source)} alt={item.promptOriginal || 'Изображение из истории'} loading="lazy" draggable={false} /> : <span><Images /></span>}
                  <span className="video-history-kind">Фото</span>
                </button>
              }
              const job = entry.item
              const elapsed = formatElapsed(job.createdAt, job.completedAt)
              return <button key={job.id} type="button" data-media-kind="video" data-aspect-ratio={job.aspectRatio || '16:9'} className={`${!previewCleared && selectedJob?.id === job.id ? 'active' : ''}${activeJob?.id === job.id ? ' generating' : ''}`} onClick={(event) => selectHistoryVideo(job, event.currentTarget)} style={{ aspectRatio: aspectStyle(job.aspectRatio) }} title={`${jobModelLabel(job)} · ${secondsLabel(job.duration || 0)}${elapsed ? ` · готово за ${elapsed}` : ''}`} aria-label={`Видео ${job.aspectRatio || '16:9'}`}>{job.videoUrl ? <video src={job.videoUrl} autoPlay={autoPlayJobId === job.id} loop muted playsInline preload="metadata" draggable={false} /> : <span>{job.status === 'completed' ? <Play /> : <LoaderCircle className="spin" />}</span>}<span className="video-history-kind">{activeJob?.id === job.id ? `${Math.max(4, job.progress || 4)}%` : 'Видео'}</span></button>
            })}</div> : <p>Здесь появятся созданные изображения и видео.</p>}
          </section>
          <aside className="video-context">{clip.url ? <div className="sv-now"><Film/><b>Ролик в плеере</b><a href={clip.url} download><Download/>Скачать MP4</a></div> : shownImage ? <>
            <div className="video-context-prompt"><div><span>Изображение из истории</span></div><p>{shownImage.promptOriginal || 'Промпт изображения не сохранён.'}</p></div>
            <div className="video-context-details">
              <div className="video-context-tags"><span>{publicImageModelName(shownImage)}</span>{shownImage.width && shownImage.height && <span>{shownImage.width}×{shownImage.height}</span>}<span>Можно использовать как первый кадр</span></div>
              <div className="video-context-actions"><button className="feed" type="button" onClick={() => animateHistoryImage(shownImage)}><Sparkles /> <span>Оживить изображение</span></button></div>
            </div>
          </> : shownJob ? <>
            {shownJob.videoUrl && <video ref={contextVideoRef} className="video-context-player" src={shownJob.videoUrl} controls autoPlay={autoPlayJobId === shownJob.id} muted={autoPlayJobId === shownJob.id} playsInline preload="metadata" />}
            <div className="video-context-prompt"><div><span>Промпт</span><button type="button" title="Копировать промпт" aria-label="Копировать промпт" onClick={() => void navigator.clipboard.writeText(shownJob.prompt || '')}><Copy /></button></div><p>{shownJob.prompt || 'Промпт не сохранён'}</p>{Boolean(shownJob.sourceHistory?.length) && <div className="video-source-lineage" aria-label="Исходные кадры видео">{shownJob.sourceHistory?.map((source, index) => <figure key={source.id || index}>{source.thumbUrl && <img src={apiUrl(source.thumbUrl)} alt={source.roleLabel || `Исходник ${index + 1}`} loading="lazy" />}<figcaption>{source.roleLabel || `Исходник ${index + 1}`}</figcaption></figure>)}</div>}</div>
            <div className="video-context-details">
              <div className="video-context-tags"><span>{jobModelLabel(shownJob)}</span><span>{secondsLabel(shownJob.duration || 0)}</span><span>{shownJob.aspectRatio}</span><span>{shownJob.resolution}</span>{shownJob.generateAudio && <span><Volume2 /> Звук</span>}{shownElapsed && shownJob.completedAt && <span><Clock3 /> Готово за {shownElapsed}</span>}</div>
              <div className="video-context-actions">
                <button className="feed" type="button" disabled={!shownJob.galleryVideoId || shownJob.publicationStatus === 'preparing'} onClick={() => openVideoPublish(shownJob)}><Sparkles /> <span>{shownJob.published ? 'Открыть в ленте' : shownJob.publicationStatus === 'preparing' ? 'Готовим' : 'В ленту'}</span></button>
                <button className="icon" type="button" title="Повторить с этими настройками" aria-label="Повторить с этими настройками" onClick={() => applySettings(shownJob)}><RotateCcw /></button>
              </div>
            </div>
          </> : <p>Выберите изображение или видео, чтобы открыть предпросмотр и параметры.</p>}</aside>
        </div>
    </section>

    {guideOpen && <div className="video-guide-overlay" role="dialog" aria-modal="true" aria-labelledby="video-guide-title" onClick={() => setGuideOpen(false)}><div className="video-guide-dialog" onClick={(event) => event.stopPropagation()}><header><div><Film /><div><span>Краткая инструкция</span><h2 id="video-guide-title">Как создать первое видео</h2></div></div><button type="button" aria-label="Закрыть инструкцию" onClick={() => setGuideOpen(false)}><X /></button></header><ol><li><b>Выберите способ создания.</b><span>Сцену можно описать текстом, оживить изображение, связать первый и последний кадр или использовать несколько референсов.</span></li><li><b>Добавьте исходники, если они нужны.</b><span>Нажмите на всю область загрузки, выберите файл с устройства или изображение из галереи.</span></li><li><b>Опишите движение.</b><span>Укажите, что делает объект, как движется камера, какой нужен свет, темп и атмосфера. Не перечисляйте лишние изменения.</span></li><li><b>Настройте ролик.</b><span>Выберите длительность, звук, формат, качество и модель. Итоговая цена в токенах пересчитывается сервером.</span></li><li><b>Создайте видео.</b><span>Ход генерации появится в предосмотре. Готовый ролик автоматически сохранится в истории и галерее.</span></li></ol><footer><button type="button" onClick={() => setGuideOpen(false)}>Понятно</button></footer></div></div>}
    {galleryOpen && <div className="video-gallery-overlay" role="dialog" aria-modal="true" aria-label="Выбор изображения" onClick={() => setGalleryOpen(null)}><div className="video-gallery-dialog" onClick={(event) => event.stopPropagation()}><header><div><Images /><h2>Выберите изображение</h2></div><button type="button" aria-label="Закрыть" onClick={() => setGalleryOpen(null)}><X /></button></header>{galleryLoading ? <div className="video-loading"><LoaderCircle className="spin" /> Загружаем галерею</div> : gallery.length ? <div className="video-gallery-grid">{gallery.map((item) => { const source = item.url || item.viewerSrc || item.src || item.thumbnailUrl || ''; return <button key={item.id} type="button" disabled={!source} onClick={() => { assignImage(galleryOpen, source); setGalleryOpen(null) }}><img src={item.thumbnailUrl || item.src || source} alt={item.promptOriginal || 'Изображение из галереи'} loading="lazy" /><span>{item.width && item.height ? `${item.width}×${item.height}` : 'Из галереи'}</span></button> })}</div> : <p>В галерее пока нет изображений.</p>}</div></div>}
  </main>
}
