import { useEffect, useLayoutEffect, useRef, useState, type ReactElement } from 'react'
import PolzaStudio, { type StudioPicker } from '../PolzaStudio'
import type { GenerationContract } from '../runtimeContracts'
import { DEFAULT_POLZA_IMAGE, POLZA_IMAGE_MODELS, fetchPolzaQuote, forgetPolzaAttempt, isPolzaImageModel,
  readPolzaAttempt, reservePolzaAttempt, submitPolzaImage, type LockedPolzaOffer, type PolzaImageModel, type PolzaQuote } from './polzaImageOfferApi'

type Props = {
  picker: StudioPicker
  refresh?: () => void
  account: string
  prompt: string
  disabled: boolean
  onBusy: (busy: boolean) => void
  onAccepted: (job: GenerationContract) => void | Promise<void>
  tryAcquire?: () => boolean
  layout?: 'phone'
  ownerSignal?: AbortSignal
}

export default function PolzaImageOffer({ picker, refresh, account, prompt, disabled, onBusy, onAccepted, tryAcquire, layout, ownerSignal }: Props): ReactElement | null {
  const [offers, setOffers] = useState<Partial<Record<PolzaImageModel, PolzaQuote | LockedPolzaOffer>>>({})
  const switchTo = useRef(picker.switchTo)
  useLayoutEffect(() => { switchTo.current = picker.switchTo }, [picker.switchTo])
  const [pendingModel, setPendingModel] = useState<PolzaImageModel | null>(null)
  const modelIds = Object.keys(POLZA_IMAGE_MODELS) as PolzaImageModel[]
  const offered = modelIds.filter(id => 'quote' in (offers[id] ?? {}))
  const locked = modelIds.flatMap(id => {
    const offer = offers[id]
    return offer && 'requiredPlanLabels' in offer ? [{ id, offer }] : []
  })
  const model = pendingModel ?? (isPolzaImageModel(picker.external) ? picker.external : DEFAULT_POLZA_IMAGE)
  const offer = offers[model]
  const quote = offer && 'quote' in offer ? offer : null
  const pending = pendingModel !== null
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const sending = useRef(false)
  const [run, setRun] = useState(0)
  const scope = useRef<AbortController | null>(null)
  useLayoutEffect(() => {
    const controller = new AbortController()
    scope.current = controller
    const invalidate = () => controller.abort()
    if (ownerSignal?.aborted) invalidate()
    else ownerSignal?.addEventListener('abort', invalidate, { once: true })
    return () => { ownerSignal?.removeEventListener('abort', invalidate); invalidate() }
  }, [account, ownerSignal])

  useEffect(() => {
    const controller = new AbortController()
    void Promise.resolve().then(() => {
      if (!controller.signal.aborted && !ownerSignal?.aborted) {
        const previous = readPolzaAttempt(account)
        setPendingModel(previous ? previous.model ?? DEFAULT_POLZA_IMAGE : null)
        if (previous) switchTo.current(previous.model ?? DEFAULT_POLZA_IMAGE)
      }
    }).catch(() => undefined)
    const models = Object.keys(POLZA_IMAGE_MODELS) as PolzaImageModel[]
    for (const id of models) {
      const ownedSignals = ownerSignal ? [controller.signal, ownerSignal] : [controller.signal]
      const signal = AbortSignal.any([...ownedSignals, AbortSignal.timeout(24000)])
      void fetchPolzaQuote(signal, id).catch(() => null).then(value => {
        if (controller.signal.aborted || ownerSignal?.aborted) return
        setOffers(previous => ({ ...previous, [id]: value ?? undefined }))
      })
    }
    return () => controller.abort()
  }, [account, run, ownerSignal])

  async function submit() {
    const signal = scope.current?.signal
    if (!signal || signal.aborted || sending.current || disabled || !prompt.trim()) return
    const text = prompt.trim()
    if (text.length > 1200 || /[\r\n]/.test(text)) { setNotice('Опишите изображение одной строкой, до 1200 символов.'); return }
    if (tryAcquire && !tryAcquire()) return
    sending.current = true
    setBusy(true)
    onBusy(true)
    setNotice('')
    try {
      const attempt = await reservePolzaAttempt(account, text, quote, signal, model)
      if (signal.aborted) return
      if (!attempt) { setNotice('Верните исходное описание, чтобы проверить тот же запрос без новой оплаты.'); return }
      setPendingModel(model)
      const result = await submitPolzaImage(text, attempt)
      if (signal.aborted) return
      if (result.state === 'accepted' && result.job) {
        forgetPolzaAttempt(account, attempt)
        setPendingModel(null)
        await onAccepted(result.job)
      } else if (result.state === 'price' || result.state === 'balance' || result.state === 'invalid') {
        forgetPolzaAttempt(account, attempt)
        setPendingModel(null)
        if (result.state === 'price') {
          setOffers(previous => ({ ...previous, [model]: undefined }))
          setRun((value) => value + 1)
          setNotice('Цена изменилась. Для запуска подтвердите выбранную модель заново.')
        } else if (result.state === 'invalid') {
          setNotice('Исправьте описание: одна строка, до 1200 символов. За этот запрос ничего не списано.')
        } else setNotice('Недостаточно токенов на основном балансе.')
      } else setNotice('Не получено подтверждение. Проверьте этот же запрос, не запускайте новый.')
    } catch {
      if (!signal.aborted) setNotice('Не удалось подтвердить запрос. Проверьте его повторно с тем же описанием.')
    } finally {
      sending.current = false
      if (!signal.aborted) setBusy(false)
      onBusy(false)
    }
  }

  const lockedRows = locked.length ? <section className={layout === 'phone' ? 'phone-image-options' : 'form-section'} aria-label="Модели изображений на других тарифах">
    {locked.map(({ id, offer }) => <a key={id} className={layout === 'phone' ? 'phone-image-locked-model' : 'studio-model-row locked'} href="/profile/tariffs">
      <b>{POLZA_IMAGE_MODELS[id]}</b><small>Доступна на тарифе: {offer.requiredPlans.map((plan) => offer.requiredPlanLabels[plan]).join(', ')} · Выбрать тариф</small>
    </a>)}
  </section> : null
  const quoted = isPolzaImageModel(picker.external)
  return <PolzaStudio kind="image" account={account} refresh={refresh} picker={{
    ...picker, disabled: disabled || busy || pending, imagePrompt: prompt,
    refreshQuotes: () => { setOffers({}); setRun(value => value + 1) },
    quoteMissing: modelIds.every(id=>Object.hasOwn(offers,id)) && !offered.length && !locked.length,
    extra: <>{picker.extra}{lockedRows}</>,
    rows: [...picker.rows, ...offered.map(id => {
      const current = offers[id]
      return { id, name: POLZA_IMAGE_MODELS[id], tokens: current && 'quote' in current ? current.tokens : undefined,
        description: '1024 × 1024 · до 1200 символов', pick: () => { setNotice(''); picker.switchTo(id) } }
    })],
  }}>
    {quoted && !pending && !quote && Object.hasOwn(offers,model) &&
      <small role="status">Не удалось подтвердить цену выбранной модели. Обновите модели или выберите другую.</small>}
    {quoted && <div className="pzs-inline sq-action" aria-label={pending ? 'Проверка предыдущего запроса' : 'Генерация изображений'}>
      <small>{POLZA_IMAGE_MODELS[model]} · 1024 × 1024 · одна строка до 1200 символов</small>
      {pending && <p>Проверка повторно использует предыдущий запрос, без новой покупки.</p>}
      <button className="pzs-submit" type="button" disabled={disabled || busy || !prompt.trim() || (!quote && !pending)} onClick={() => void submit()}>
        {busy ? 'Проверяем…' : pending ? 'Проверить тот же запрос' : quote ? 'Создать изображение' : 'Обновите модели'}
      </button>
      {notice && <p role="status">{notice}</p>}
    </div>}
  </PolzaStudio>
}
