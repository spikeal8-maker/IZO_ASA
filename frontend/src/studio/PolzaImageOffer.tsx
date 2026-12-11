import { useEffect, useRef, useState, type ReactElement } from 'react'
import type { GenerationContract } from '../runtimeContracts'
import { fetchPolzaQuote, forgetPolzaAttempt, readPolzaAttempt, reservePolzaAttempt, submitPolzaImage, type PolzaQuote } from './polzaImageOfferApi'

type Props = {
  account: string
  prompt: string
  disabled: boolean
  onBusy: (busy: boolean) => void
  onAccepted: (job: GenerationContract) => void
}

const rub = new Intl.NumberFormat('ru-RU', { style: 'currency', currency: 'RUB', maximumFractionDigits: 8 })

export default function PolzaImageOffer({ account, prompt, disabled, onBusy, onAccepted }: Props): ReactElement | null {
  const [quote, setQuote] = useState<PolzaQuote | null>(null)
  const [pending, setPending] = useState(false)
  const [open, setOpen] = useState(false)
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const sending = useRef(false)
  const [run, setRun] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    void Promise.resolve().then(() => {
      if (!controller.signal.aborted) setPending(Boolean(readPolzaAttempt(account)))
    }).catch(() => undefined)
    void fetchPolzaQuote(controller.signal).then((value) => {
      if (!controller.signal.aborted) setQuote(value)
    }).catch(() => undefined)
    return () => controller.abort()
  }, [account, run])

  async function submit() {
    if (sending.current || disabled || !prompt.trim()) return
    const text = prompt.trim()
    sending.current = true
    setBusy(true)
    onBusy(true)
    setNotice('')
    try {
      const attempt = await reservePolzaAttempt(account, text, quote)
      if (!attempt) { setNotice('Верните исходное описание, чтобы проверить тот же запрос без новой оплаты.'); return }
      setPending(true)
      const result = await submitPolzaImage(text, attempt)
      if (result.state === 'accepted' && result.job) {
        forgetPolzaAttempt(account)
        setPending(false)
        onAccepted(result.job)
      } else if (result.state === 'price' || result.state === 'balance' || result.state === 'invalid') {
        forgetPolzaAttempt(account)
        setPending(false)
        if (result.state === 'price') {
          setQuote(null)
          setRun((value) => value + 1)
          setNotice('Цена изменилась. Проверьте новую цену перед запуском.')
        } else if (result.state === 'invalid') {
          setNotice('Исправьте описание: одна строка, до 1200 символов. За этот запрос ничего не списано.')
        } else setNotice('Недостаточно токенов на основном балансе.')
      } else setNotice('Не получено подтверждение. Проверьте этот же запрос, не запускайте новый.')
    } catch {
      setNotice('Не удалось подтвердить запрос. Проверьте его повторно с тем же описанием.')
    } finally {
      sending.current = false
      setBusy(false)
      onBusy(false)
    }
  }

  if (!quote && !pending && !notice) return null
  return (
    <section className="form-section" aria-label="Генерация изображений через Пользу ИИ">
      <button className="pro-button" type="button" aria-expanded={open} onClick={() => setOpen((value) => !value)}>
        Изображения · Польза ИИ
      </button>
      {open && <>
        {quote && <p>Одно квадратное изображение 1:1: {rub.format(Number(quote.priceRub))} · {quote.tokens} ток. с основного баланса.</p>}
        {pending && <p>Проверка повторно использует предыдущий запрос, без новой покупки.</p>}
        <button className="pro-button" type="button" disabled={disabled || busy || !prompt.trim() || (!quote && !pending)} onClick={() => void submit()}>
          {busy ? 'Проверяем…' : pending ? 'Проверить тот же запрос' : 'Создать через Пользу ИИ'}
        </button>
        {!prompt.trim() && <p>Введите описание изображения выше.</p>}
        {notice && <p role="status">{notice}</p>}
      </>}
    </section>
  )
}
