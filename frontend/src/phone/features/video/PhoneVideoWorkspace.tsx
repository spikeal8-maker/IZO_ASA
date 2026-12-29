import {useStudioPreview,useNativeHistory} from '../../../studio/videoCatalogLoad'
import { QualityPicker, type ModelPicker } from '../../../PolzaInputs'
import PolzaStudio from '../../../PolzaStudio'
import { readPhoneDraft, writePhoneDraft } from '../../core/accountDraft.ts'
import { publicModel, studioMessage, videoCatalogue, studioUpgradePlanLabel } from '../../../profileSupport'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Download, Film, ImagePlus, Play, Send, Share2, Sparkles, Volume2, VolumeX, X } from 'lucide-react'

import { phoneTokenClass } from '../../core/billing.ts'
import { waitForPhoneJob } from '../../core/jobs.ts'
import { estimatePhoneVideo, fileToPhoneVideoFrame, loadPhoneVideoConfig, loadPhoneVideoGalleryFrames, loadPhoneVideoHistory, publishPhoneVideo, startPhoneVideo, type PhoneVideoConfig, type PhoneVideoGalleryFrame, type PhoneVideoHistoryItem, type PhoneVideoMode, type PhoneVideoModel, type PhoneVideoRequest } from './api.ts'
import { browserVideoPurchases, fetchPolzaVideoOffer, postPolzaVideoPurchase, polzaVideoModel, MODEL as POLZA_VIDEO } from '../../../studio/polzaVideoPurchase.ts'
import './phoneVideo.css'
import { frameSource, useVideoDraft, useFlowDraft } from '../../../studio/flowState'

const modes: Array<{ id: PhoneVideoMode; label: string; note: string }> = [
  { id: 'text_to_video', label: 'Текст → видео', note: 'Сцена по описанию' },
  { id: 'image_to_video', label: 'Изображение → видео', note: 'Оживить кадр' },
  { id: 'first_last_frame', label: 'Начало и конец', note: 'Плавный переход' },
  { id: 'reference_to_video', label: 'По референсам', note: 'Собрать ролик' },
]
const aspectOptions = ['16:9', '9:16', '1:1', '4:3', '3:2']
const resolutionOptions = ['480p', '720p', '1080p', '4K']
const terminal = new Set(['completed', 'failed', 'cancelled', 'expired'])
const isSelectable = (item: PhoneVideoModel) => item.id !== POLZA_VIDEO && item.available !== false

function elapsedLabel(started: number, ended?: string | null) {
  const seconds = Math.max(0, Math.round(((ended ? Date.parse(ended) : Date.now()) - started) / 1000))
  const minutes = Math.floor(seconds / 60)
  return minutes ? `${minutes} мин. ${seconds % 60} сек.` : `${seconds} сек.`
}

function modelDescription(model: PhoneVideoModel | undefined) {
  if (!model) return 'Выберите доступную модель.'
  if (/[А-Яа-яЁё]/.test(model.description || '')) return studioMessage(model.description, 'Настройте длительность и формат видео.')
  const key = `${model.id} ${model.name}`.toLowerCase()
  if (key.includes('seedance')) return 'Быстро создаёт плавные ролики из текста и изображений.'
  if (key.includes('sora')) return 'Подходит для сложного движения и кинематографичных сцен.'
  if (key.includes('veo')) return 'Реалистичные сцены и звук, если он доступен в режиме.'
  if (key.includes('ltx') || key.includes('local')) return 'Для коротких черновых роликов.'
  return 'Создаёт видео по описанию и выбранным исходным кадрам.'
}

function SourcePicker({ label, value, onPick, onClear }: { label: string; value?: string; onPick: () => void; onClear: () => void }) {
  return <div className="phone-video-source">{value ? <><img key={value.startsWith('data:')?'upload':value} src={value} alt={label} onError={onClear} /><button type="button" onClick={onClear} aria-label={`Убрать: ${label}`}><X /></button></> : <button type="button" onClick={onPick}><ImagePlus /><b>{label}</b></button>}</div>
}

type VideoProps={offline:boolean;accountId:string;refresh?:()=>void}
export default function PhoneVideoWorkspace(props:VideoProps){
  return <AccountVideo key={props.accountId} {...props}/>
}
function AccountVideo({offline,accountId,refresh}:VideoProps){
  const saved = useFlowDraft('phone-video', accountId)
  const [studioHost,setStudioHost]=useState<HTMLDivElement|null>(null)
  const [studio,setStudio]=useState(saved.studio===true)
  const [handoff] = useState(()=>frameSource(readPhoneDraft('video.source', accountId)))
  useEffect(()=>{ if(handoff)writePhoneDraft('video.source',accountId,'') },[accountId,handoff])
  const [mode, setMode] = useState<PhoneVideoMode>(handoff ? 'image_to_video' : modes.find(item=>item.id===saved.mode)?.id || 'text_to_video')
  const clip=useStudioPreview(accountId)
  const [config, setConfig] = useState<PhoneVideoConfig | null>(null)
  const [configAttempt, retryConfig] = useState(0)
  const [configLoading, setConfigLoading] = useState(true)
  const [modelId, setModelId] = useState(saved.modelId || '')
  const [prompt, setPrompt] = useState(() => readPhoneDraft('video.prompt', accountId))
  const [duration, setDuration] = useState(saved.duration || 4)
  const [resolution, setResolution] = useState(saved.resolution || '480p')
  const [aspectRatio, setAspectRatio] = useState(saved.aspectRatio || '16:9')
  const [audio, setAudio] = useState(saved.generateAudio===true)
  const [firstFrame, setFirstFrame] = useState(()=>handoff || frameSource(saved.firstFrame))
  const [lastFrame, setLastFrame] = useState(()=>frameSource(saved.lastFrame))
  const [references, setReferences] = useState<string[]>(()=>Array.isArray(saved.references)?saved.references.map(frameSource).filter(Boolean).slice(0,4):[])
  useVideoDraft('phone-video',accountId,{mode,modelId,duration,resolution,aspectRatio,generateAudio:audio,firstFrame,lastFrame,references,studio})
  const [uploadTarget, setUploadTarget] = useState<'first' | 'last' | 'reference'>('first')
  const [estimate, setEstimate] = useState<{ key: string; tokens: number } | null>(null)
  const [history, setHistory] = useState<PhoneVideoHistoryItem[]>([])
  const [galleryFrames, setGalleryFrames] = useState<PhoneVideoGalleryFrame[]>([])
  const [selected, setSelected] = useState<PhoneVideoHistoryItem | null>(null)
  const [busy, setBusy] = useState(false)
  const [progress, setProgress] = useState(0)
  const [startedAt, setStartedAt] = useState(0)
  const [, tick] = useState(0)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const fileRef = useRef<HTMLInputElement>(null)

  const [polzaOffer, setPolzaOffer] = useState<{ owner: string; quote: NonNullable<Awaited<ReturnType<typeof fetchPolzaVideoOffer>>> } | null>(null)
  const [polzaAttempt, setPolzaAttempt] = useState<{ owner: string; state: 'pending' | 'accepted' } | null>(null)
  const purchases = useMemo(() => browserVideoPurchases(postPolzaVideoPurchase), [])
  const [polzaRefresh, setPolzaRefresh] = useState(0)
  const [polzaPriceOwner, setPolzaPriceOwner] = useState<string | null>(null)
  const polzaQuote = polzaOffer?.owner === accountId ? polzaOffer?.quote : null
  const polzaState = polzaAttempt?.owner === accountId ? polzaAttempt?.state : undefined
  const polzaRecovering = polzaState === 'pending'
  const polzaRepricing = polzaPriceOwner !== null && polzaPriceOwner === accountId
  useEffect(() => {
    if (!accountId || !purchases || offline) return
    const controller = new AbortController()
    const syncAttempt = () => {
      try { const attempt = purchases.read(accountId); setPolzaAttempt(attempt ? { owner: accountId, state: attempt.state } : null) } catch { /* An invalid local attempt cannot start a Polza purchase. */ }
    }
    syncAttempt()
    window.addEventListener('storage',syncAttempt)
    void fetchPolzaVideoOffer(AbortSignal.any([controller.signal, AbortSignal.timeout(24000)])).then(quote => {
      if (controller.signal.aborted) return
      setPolzaOffer(quote ? { owner: accountId, quote } : null)
      setPolzaPriceOwner(null)
    })
    return () => { controller.abort(); window.removeEventListener('storage',syncAttempt) }
  }, [accountId, purchases, offline, polzaRefresh])
  const models = useMemo<PhoneVideoModel[]>(() => {
    const regular = (config?.modes?.[mode] || []).filter(isSelectable)
    return config && mode === 'text_to_video' && accountId && purchases && polzaQuote
      ? [...regular, polzaVideoModel(polzaQuote)] : regular
  }, [config, mode, accountId, purchases, polzaQuote])
  const studioEligible = !offline && (mode==='image_to_video'||mode==='text_to_video')
  const showStudio=studioEligible && (!models.length || studio) && !polzaRecovering
  const model = models.find((item) => item.id === modelId) || models[0]
  const estimateKey = model && model.id !== POLZA_VIDEO
    ? JSON.stringify([mode, model.id, duration, resolution, aspectRatio, audio, references.length, Boolean(firstFrame), Boolean(lastFrame)])
    : ''
  const visibleEstimate = estimate && estimate.key === estimateKey ? estimate.tokens : undefined
  const buildRequest = (): PhoneVideoRequest | null => model && model.available !== false ? { mode, model: model.id, prompt: prompt.trim() || 'Короткая естественная сцена.', duration, resolution, aspectRatio, generateAudio: model.generateAudio !== false && audio,
    firstFrame: mode === 'image_to_video' || mode === 'first_last_frame' ? firstFrame || null : null,
    lastFrame: mode === 'first_last_frame' ? lastFrame || null : null,
    references: mode === 'reference_to_video' ? references : [],
  } : null

  const applyModel = (value: PhoneVideoModel | undefined) => {
    if (!value) return
    setModelId(value.id); setDuration(value.supportedDurations.includes(duration) ? duration : value.supportedDurations[0] || 4); setResolution(value.supportedResolutions.includes(resolution) ? resolution : value.supportedResolutions[0] || '480p'); setAspectRatio(value.supportedAspectRatios.includes(aspectRatio) ? aspectRatio : value.supportedAspectRatios[0] || '16:9'); if (value.generateAudio === false) setAudio(false)
  }

  const startWaiting=useCallback(async (jobId: string,signal?:AbortSignal) => {
    try {
      const job=await waitForPhoneJob(jobId,{signal,intervalMs:1800,onChange:value=>{if(!signal?.aborted)setProgress(value.progress)}})
      if(signal?.aborted)return
      const items=await loadPhoneVideoHistory(signal)
      if(signal?.aborted)return
      setHistory(items)
      setSelected(items.find(item=>item.id===job.id)||null)
      if (job.status !== 'completed') throw new Error(job.message || 'Видео не создано.')
    } catch (caught) { if(!signal?.aborted)setError(caught instanceof Error ? caught.message : 'Видео не создано.') }
    finally { if(!signal?.aborted)setBusy(false) }
  },[])
  const {preferNative}=clip
  const recover=useCallback(async (signal:AbortSignal)=>{
    const items=await loadPhoneVideoHistory(signal)
    if(signal.aborted)return false
    setHistory(items)
    setSelected(items.find(item=>item.status==='completed') || items.find(item=>item.reviewRequired) || null)
    const active=items.find(item=>!item.reviewRequired&&!terminal.has(item.status))
    if(active){preferNative();setBusy(true);setProgress(active.progress);setStartedAt(Date.parse(active.createdAt)||Date.now());void startWaiting(active.id,signal)}
    return true
  },[startWaiting,preferNative])
  const recovery=useNativeHistory(accountId,recover)

  useEffect(() => {
    const controller = new AbortController()
    const timeout=window.setTimeout(()=>{controller.abort();setConfig(null);setConfigLoading(false)},15000)
    void loadPhoneVideoConfig(controller.signal, value=>{
      if(!controller.signal.aborted)setConfig(videoCatalogue(value))
    }).then(value=>{
      const nextConfig=videoCatalogue(value)
      if(controller.signal.aborted)return
      setConfig((current) => nextConfig.providerCataloguePending && current && !current.providerCataloguePending ? current : nextConfig); const firstModels = (nextConfig.modes?.[mode] || []).filter(isSelectable); applyModel(firstModels.find(item=>item.id===saved.modelId)||firstModels[0])
    }).catch(()=>{if(!controller.signal.aborted)setConfig(null)})
      .finally(()=>{clearTimeout(timeout);if(!controller.signal.aborted)setConfigLoading(false)})
    void loadPhoneVideoGalleryFrames(controller.signal).then(items=>{if(!controller.signal.aborted)setGalleryFrames(items)}).catch(()=>{})
    return () => {clearTimeout(timeout);controller.abort()}
  // Refresh only on an explicit retry. Editing the form should not reload the catalogue.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [configAttempt])

  useEffect(() => { if (!busy || !startedAt) return; const timer = window.setInterval(() => tick((value) => value + 1), 1000); return () => window.clearInterval(timer) }, [busy, startedAt])
  useEffect(() => {
    const request = buildRequest()
    if (!request || !estimateKey) return
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      void estimatePhoneVideo(request, controller.signal).then((value) => {
        if (!controller.signal.aborted) setEstimate({ key: estimateKey, tokens: value.chargedTokens })
      }).catch(() => { if (!controller.signal.aborted) setEstimate(null) })
    }, 250)
    return () => { window.clearTimeout(timer); controller.abort() }
  // estimation follows only the public request inputs.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [estimateKey, prompt, firstFrame, lastFrame, references])

  const canPurchase = !!config && !recovery && !polzaRecovering && !polzaRepricing && (!polzaState || model?.id !== POLZA_VIDEO)
  const generate = async (replayOnly = false) => {
    if (replayOnly || model?.id === POLZA_VIDEO) {
      if (!accountId || !purchases || busy || offline || !prompt.trim()
          || (replayOnly ? !polzaRecovering : !canPurchase || !polzaQuote)) return
      clip.clear();setBusy(true); setError(''); setNotice(''); setStartedAt(Date.now())
      let waiting = false
      try {
        const result = await purchases.submit(accountId,prompt,polzaQuote || undefined,replayOnly)
        const attempt = purchases.read(accountId)
        setPolzaAttempt(attempt ? { owner: accountId, state: attempt.state } : null)
        if (result.state === 'accepted') { waiting = true; await startWaiting(result.jobId); return }
        if (result.state === 'restore_prompt') setError('Верните исходное описание, чтобы проверить тот же запрос.')
        else if (result.state === 'unknown') setError('Подтверждения пока нет. Проверьте тот же запрос, не запускайте новый.')
        else if (result.state === 'rejected' && result.reason === 'POLZA_VIDEO_QUOTE_CHANGED') {
          setPolzaPriceOwner(accountId); setPolzaOffer(null); setPolzaRefresh(n => n + 1); setError('Цена изменилась. Проверьте новую цену перед запуском.')
        } else if (result.state === 'rejected' && result.reason === 'POLZA_VIDEO_STORAGE_FULL') { setError('Освободите место в видеогалерее или дождитесь готовности ролика. Списания не было.')
        } else if (result.state !== 'busy') setError('Запрос не принят. Проверьте цену, описание и баланс.')
      } catch {
        setError('Не удалось проверить сохранённый запрос. Новый запрос не запущен.')
      } finally { if (!waiting) setBusy(false) }
      return
    }
    const request = buildRequest()
    if (!request || !canPurchase || busy || offline) return
    try {
      if (accountId && purchases?.read(accountId)?.state === 'pending') {
        setPolzaAttempt({ owner: accountId, state: 'pending' }); return
      }
    } catch { setError('Не удалось проверить сохранённые запросы. Новый запрос не запущен.'); return }
    if (!prompt.trim()) { setError('Опишите движение и сцену.'); return }
    if (mode === 'image_to_video' && !firstFrame) { setError('Добавьте исходное изображение.'); return }
    if (mode === 'first_last_frame' && (!firstFrame || !lastFrame)) { setError('Добавьте начальный и конечный кадры.'); return }
    if (mode === 'reference_to_video' && !references.length) { setError('Добавьте хотя бы один референс.'); return }
    try {
      clip.clear();setBusy(true); setError(''); setNotice(''); setProgress(5); setStartedAt(Date.now())
      const job = await startPhoneVideo(request, (value) => setProgress(value.progress))
      const items = await loadPhoneVideoHistory(); setHistory(items); setSelected(items.find((item) => item.id === job.id) || null)
      if (job.status !== 'completed') throw new Error(job.message || 'Видео не создано.')
    } catch (caught) { setError(caught instanceof Error ? caught.message : 'Видео временно недоступно.') }
    finally { setBusy(false) }
  }

  const openUpload = (target: 'first' | 'last' | 'reference') => { setUploadTarget(target); fileRef.current?.click() }
  const chooseGalleryFrame = (url: string) => { if (mode === 'image_to_video') setFirstFrame(url); else if (mode === 'first_last_frame') { if (!firstFrame) setFirstFrame(url); else setLastFrame(url) } else if (mode === 'reference_to_video') setReferences((items) => [...items, url].slice(0, 4)) }
  const videoUrl = selected?.videoUrl || (selected?.status === 'completed' ? `/api/video/media/${encodeURIComponent(selected.id)}` : '')
  const picker: ModelPicker = {id:'sv-model',value:model ? 'native:' + model.id : '', rows:models.map(item=>({
    id:'native:' + item.id,name:publicModel(item.name),description:modelDescription(item),
    tokens:item.id===POLZA_VIDEO ? polzaQuote?.credits : item.publicPricing?.fromTokens,
    price:'',
    pick:()=>applyModel(item),
  }))}
  return <section className="phone-video" data-phone-workspace="video"><div className="phone-video-scroll"><h1><Film/>Генерация видео</h1>
    <div className="phone-video-modes">{modes.map((item) => <button type="button" className={mode === item.id ? 'active' : ''} key={item.id} onClick={() => { setMode(item.id); const next = (config?.modes?.[item.id] || []).filter(isSelectable)[0]; if (next) applyModel(next); else setModelId('') }}><b>{item.label}</b><span>{item.note}</span></button>)}</div>
    <div className="phone-video-preview">{clip.url?<><video key={clip.url} src={clip.url} controls playsInline preload="metadata"/><button type="button" className="dismiss" aria-label="Закрыть ролик" onClick={clip.clear}><X/></button><div className="actions"><a href={clip.url} download aria-label="Скачать видео"><Download/></a></div></>:videoUrl ? <><video key={videoUrl} src={videoUrl} controls playsInline preload="metadata" /><button type="button" className="dismiss" aria-label="Освободить предпросмотр" onClick={() => setSelected(null)}><X /></button><div className="actions"><a href={videoUrl} download aria-label="Скачать видео"><Download /></a><button type="button" aria-label="Поделиться видео" onClick={() => { const url = new URL(videoUrl, location.origin).toString(); if (navigator.share) void navigator.share({ title: 'ИЗО АСА', url }); else void navigator.clipboard?.writeText(url) }}><Share2 /></button><button type="button" aria-label="В ленту" disabled={!selected?.galleryVideoId} onClick={() => { if (!selected?.galleryVideoId) return; void publishPhoneVideo(selected.galleryVideoId, selected.prompt).then(() => setNotice('Видео отправлено в ленту.')).catch((caught) => setError(caught instanceof Error ? caught.message : 'Не удалось опубликовать видео.')) }}><Send /></button></div></> : <><img src={mode==='image_to_video' && firstFrame ? firstFrame : '/phone-preview-placeholder.jpg'} alt="" /><div><Film /><b>{selected?.reviewRequired ? 'Запрос на проверке' : mode==='image_to_video' && firstFrame ? 'Кадр готов' : 'Создайте видео'}</b><span>{selected?.reviewRequired ? 'Не запускайте его повторно: списание ещё сверяется.' : mode==='image_to_video' ? (firstFrame ? 'Опишите движение в кадре' : 'Добавьте изображение из галереи или файла') : 'Результат появится здесь'}</span></div></>}{busy && <div className="phone-video-busy"><Play /><b>Создаём видео</b><span>Прошло {elapsedLabel(startedAt)}</span><i style={{ width: `${Math.max(5, progress)}%` }} /></div>}</div>
    {mode !== 'text_to_video' && <><div className="phone-video-sources"><input ref={fileRef} hidden type="file" accept="image/jpeg,image/png,image/webp" onChange={async (event) => { const file = event.target.files?.[0]; event.target.value = ''; if (!file) return; try { const value = await fileToPhoneVideoFrame(file); if (uploadTarget === 'first') setFirstFrame(value); else if (uploadTarget === 'last') setLastFrame(value); else setReferences((items) => [...items, value].slice(0, 4)) } catch (caught) { setError(caught instanceof Error ? caught.message : 'Не удалось добавить изображение.') } }} />{mode === 'image_to_video' && <SourcePicker label="Исходный кадр" value={firstFrame} onPick={() => openUpload('first')} onClear={() => setFirstFrame('')} />}{mode === 'first_last_frame' && <><SourcePicker label="Начальный кадр" value={firstFrame} onPick={() => openUpload('first')} onClear={() => setFirstFrame('')} /><SourcePicker label="Конечный кадр" value={lastFrame} onPick={() => openUpload('last')} onClear={() => setLastFrame('')} /></>}{mode === 'reference_to_video' && <>{references.map((value, index) => <SourcePicker key={`${value.slice(-16)}-${index}`} label={`Референс ${index + 1}`} value={value} onPick={() => undefined} onClear={() => setReferences((items) => items.filter((_, itemIndex) => itemIndex !== index))} />)}{references.length < 4 && <SourcePicker label="Добавить референс" onPick={() => openUpload('reference')} onClear={() => undefined} />}</>}</div>{galleryFrames.length > 0 && <section className="phone-video-gallery-frames"><h2>Из галереи</h2><div>{galleryFrames.map((item) => <button type="button" key={item.id} style={{ aspectRatio: item.width > 0 && item.height > 0 ? `${item.width}/${item.height}` : '1' }} onClick={() => chooseGalleryFrame(item.url)}><img src={item.thumbnailUrl} alt="Использовать изображение из галереи" /></button>)}</div></section>}</>}
    {!studioEligible && !!models.length && <QualityPicker {...picker} disabled={busy || offline}/>}
    {studioEligible && <PolzaStudio route={{host:studioHost,hasNative:!!models.length,nativeActive:busy||polzaRecovering,
      prompt,write:value=>{setPrompt(value);writePhoneDraft('video.prompt',accountId,value)},
      picker,
      nativeLoading:configLoading,nativeFailed:!configLoading && (!config || !!config.providerCataloguePending),
      locked:!!config?.modes?.[mode]?.some(entry=>entry.available===false && studioUpgradePlanLabel(entry.requiredPlans, entry.requiredPlanLabels)),
      retryNative:()=>{setConfigLoading(true);retryConfig(v=>v+1)},
      refreshOffer:()=>{if (polzaQuote && accountId) setPolzaPriceOwner(accountId); setPolzaRefresh(n => n + 1)},
      studio:showStudio,choose:setStudio,current:clip.url}} refresh={refresh} preview={clip.show} beginPreview={clip.begin} kind="video"  textVideo={mode==='text_to_video'} frame={firstFrame} account={accountId} />}
    {history.some(item=>item.reviewRequired&&(clip.url||item!==selected))&&<p role="status">Есть запрос на проверке. Не запускайте его повторно до сверки списания.</p>}
    {!!models.length&&recovery&&<p role="status">{recovery}</p>}
    {polzaRecovering && <div role="status"><p>У вас есть незавершённый запрос. Введите исходное описание.</p><button type="button" disabled={busy || offline || !prompt.trim()} onClick={() => void generate(true)}>Проверить исходный запрос</button></div>}
    {!showStudio && model?.id === POLZA_VIDEO && <div role="status">{polzaQuote && <p>1 с · 480p · Списание в профиле.</p>}</div>}
    {polzaState === 'accepted' && accountId && purchases && <div role="status"><button type="button" disabled={busy || offline} onClick={() => void purchases.clearAccepted(accountId).then(cleared => { if (cleared) setPolzaAttempt(null) })}>Новый запуск</button></div>}
    {!showStudio && !models.length && !polzaRecovering && !error && !offline && <div role="status" className="phone-video-message">
      {configLoading ? 'Загружаем модели…' : !config || config.providerCataloguePending ? 'Не удалось загрузить модели.' :
        <label className="phone-video-model">Модель<select value="" disabled><option value="">Нет доступных моделей</option></select></label>}
    </div>}
    {!showStudio&&<><div className="phone-video-prompt"><textarea value={prompt} maxLength={3000} placeholder="Опишите сцену и движение камеры…" onChange={(event) => { setPrompt(event.target.value); writePhoneDraft('video.prompt', accountId, event.target.value) }} /><button type="button" disabled={!canPurchase || busy || offline || !model || model.available === false || !prompt.trim()} onClick={() => void generate()}><Sparkles />{busy ? 'Создаём…' : 'Создать видео'}<em className={phoneTokenClass(model?.provider === 'local_ltx' || model?.id.startsWith('local/ltx-') ? 'daily' : 'main')}>{!model ? 'Недоступно' : visibleEstimate != null ? 'Расчёт готов' : '—'}</em></button></div>
    {model?.available === false && <div className="phone-video-message">{studioMessage(model.unavailableReason, 'Эта модель недоступна на вашем тарифе.')}</div>}
    </>}
    {error && <div className="phone-video-message error">{studioMessage(error)}<button type="button" onClick={() => setError('')} aria-label="Закрыть ошибку"><X /></button></div>}{notice && <div className="phone-video-message success">{notice}<button type="button" onClick={() => setNotice('')} aria-label="Закрыть уведомление"><X /></button></div>}
    {!showStudio&&!!models.length&&<section className="phone-video-settings"><h2>Формат</h2><div>{aspectOptions.map((value) => <button type="button" disabled={!model?.supportedAspectRatios.includes(value)} className={aspectRatio === value ? 'active' : ''} key={value} onClick={() => setAspectRatio(value)}>{value}</button>)}</div><h2>Разрешение</h2><div>{resolutionOptions.map((value) => <button type="button" disabled={!model?.supportedResolutions.includes(value)} className={resolution.toLowerCase() === value.toLowerCase() ? 'active' : ''} key={value} onClick={() => setResolution(model?.supportedResolutions.find((item) => item.toLowerCase() === value.toLowerCase()) || value)}>{value}</button>)}</div><h2>Длительность</h2><div>{(model?.supportedDurations || []).map((value) => <button type="button" className={duration === value ? 'active' : ''} key={value} onClick={() => setDuration(value)}>{value} сек.</button>)}</div><label className="phone-video-audio"><span>{audio ? <Volume2 /> : <VolumeX />}<b>Звук в ролике</b></span><input type="checkbox" disabled={model?.generateAudio !== true} checked={audio} onChange={(event) => setAudio(event.target.checked)} /></label></section>}
    {(config?.modes?.[mode] || []).filter((entry) => entry.available === false && studioUpgradePlanLabel(entry.requiredPlans, entry.requiredPlanLabels)).map((entry) => <a className="video-tariff-locked" key={entry.id} href="/profile/tariffs"><strong>{publicModel(entry.name)}</strong><small>{studioUpgradePlanLabel(entry.requiredPlans, entry.requiredPlanLabels)}</small></a>)}
    <div className="sv-host" ref={setStudioHost}/>
    {history.length > 0 && <section className="phone-video-history"><h2>История</h2><div>{history.map((item) => <button type="button" className={selected?.id === item.id ? 'active' : ''} key={item.id} onClick={() => {clip.clear();setSelected(item)}}><span style={{ aspectRatio: item.aspectRatio?.replace(':', '/') || '16/9' }}>{item.status === 'completed' ? <Play /> : <i>{Math.round(item.progress || 0)}%</i>}</span><b>{item.status === 'completed' ? 'Видео' : item.reviewRequired ? 'На проверке' : 'В работе'}</b><small>{item.completedAt ? elapsedLabel(Date.parse(item.createdAt), item.completedAt) : item.resolution || ''}</small></button>)}</div></section>}
  </div></section>
}
