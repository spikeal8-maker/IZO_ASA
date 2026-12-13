import { useEffect, useLayoutEffect, useRef, useState, type ReactElement } from 'react'
import type { GenerationContract } from '../runtimeContracts'
import { DEFAULT_POLZA_IMAGE, POLZA_IMAGE_MODELS, fetchPolzaQuote, forgetPolzaAttempt, isPolzaImageModel,
  readPolzaAttempt, reservePolzaAttempt, submitPolzaImage, type LockedPolzaOffer, type PolzaImageModel, type PolzaQuote } from './polzaImageOfferApi'

type Props = {
  account: string
  prompt: string
  disabled: boolean
  onBusy: (busy: boolean) => void
  onAccepted: (job: GenerationContract) => void | Promise<void>
  tryAcquire?: () => boolean
  layout?: 'phone'
  ownerSignal?: AbortSignal
}

const rub = new Intl.NumberFormat('ru-RU', { style: 'currency', currency: 'RUB', maximumFractionDigits: 8 })

export default function PolzaImageOffer({ account, prompt, disabled, onBusy, onAccepted, tryAcquire, layout, ownerSignal }: Props): ReactElement | null {
  const [offers, setOffers] = useState<Partial<Record<PolzaImageModel, PolzaQuote | LockedPolzaOffer>>>({})
  const [chosen, setChosen] = useState<PolzaImageModel | null>(null)
  const [pendingModel, setPendingModel] = useState<PolzaImageModel | null>(null)
  const offered = (Object.keys(POLZA_IMAGE_MODELS) as PolzaImageModel[]).filter(model => offers[model])
  const model = pendingModel ?? chosen ?? offered[0] ?? DEFAULT_POLZA_IMAGE
  const offer = offers[model]
  const quote = offer && 'quote' in offer ? offer : null
  const locked = offer && 'requiredPlanLabels' in offer ? offer : null
  const pending = pendingModel !== null
  const [open, setOpen] = useState(false)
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
      }
    }).catch(() => undefined)
    const models = Object.keys(POLZA_IMAGE_MODELS) as PolzaImageModel[]
    for (const id of models) {
      const ownedSignals = ownerSignal ? [controller.signal, ownerSignal] : [controller.signal]
      const signal = AbortSignal.any([...ownedSignals, AbortSignal.timeout(6000)])
      void fetchPolzaQuote(signal, id).catch(() => null).then(value => {
        if (controller.signal.aborted || ownerSignal?.aborted) return
        setOffers(previous => ({ ...previous, [id]: value ?? undefined }))
        if (value) setChosen(previous => previous ?? id)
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
          setNotice('Цена изменилась. Проверьте новую цену перед запуском.')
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

  const lockedRow = locked ? <section className={layout === 'phone' ? 'phone-image-options' : 'form-section'} aria-label="Изображения через Пользу ИИ: другой тариф">
    <a className={layout === 'phone' ? 'phone-image-locked-model' : 'studio-model-row locked'} href="/profile/tariffs">
      <b>{POLZA_IMAGE_MODELS[model]} · Польза ИИ</b><small>Доступна на тарифе: {locked.requiredPlans.map((plan) => locked.requiredPlanLabels[plan]).join(', ')} · Выбрать тариф</small>
    </a>
  </section> : null
  if (locked && offered.length === 1 && !pending && !notice) return lockedRow
  if (!offer && !offered.length && !pending && !notice) return null
  return (<>
    {lockedRow}
    <section className={layout === 'phone' ? 'phone-image-prompt phone-image-paid' : 'form-section'} aria-label={locked ? "Проверка предыдущего запроса через Пользу ИИ" : "Генерация изображений через Пользу ИИ"}>
      <button className="pro-button" type="button" aria-expanded={open} onClick={() => setOpen((value) => !value)}>
        Изображения · Польза ИИ
      </button>
      {open && <>
        {(offered.length > 1 || (offered.length > 0 && !offer)) && <label>Модель изображения
          <select aria-label="Модель изображения" value={offer ? model : ""} disabled={disabled || busy || pending}
            onChange={(event) => { if (isPolzaImageModel(event.target.value)) setChosen(event.target.value) }}>
            {!offer && <option value="" disabled>Выберите доступную модель</option>}
            {offered.map(id => <option key={id} value={id}>{POLZA_IMAGE_MODELS[id]}{'requiredPlans' in offers[id]! ? ' · другой тариф' : ''}</option>)}
          </select>
        </label>}
        {quote && <p>{POLZA_IMAGE_MODELS[model]} · Одно изображение 1:1: {rub.format(Number(quote.priceRub))} · {quote.tokens} ток. с основного баланса.</p>}
        {pending && <p>Проверка повторно использует предыдущий запрос, без новой покупки.</p>}
        <button className="pro-button" type="button" disabled={disabled || busy || !prompt.trim() || (!quote && !pending)} onClick={() => void submit()}>
          {busy ? 'Проверяем…' : pending ? 'Проверить тот же запрос' : 'Создать через Пользу ИИ'}
        </button>
        {!prompt.trim() && <p>Введите описание изображения выше.</p>}
        {notice && <p role="status">{notice}</p>}
      </>}
    </section>
  </>)
}
