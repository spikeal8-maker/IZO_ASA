import { useEffect, useState } from 'react'
import { loadChatModels, type PhoneChatModel } from './phone/features/chat/api.ts'
import { textModelRateRows, type TextModelRate, type TextModelRow } from './profileChatRates.ts'
import { profileModelRate } from './tokenVisual.ts'
import './profileChatRates.css'

// IZO-PROFILE-TEXT-RATES-001: read-only per-million product-token rates for
// titled chat models in Profile / Models. The catalog request is already
// scoped to the trusted session server-side; the mount is keyed by the
// authenticated internal_user_id in ProfilePage, so rates never cross
// accounts and the request aborts on unmount. Only the existing display
// formatter renders rates; supplier RUB/USD prices and priceGuidance are
// never displayed here.

type ProfileChatTextRatesProps = { accountKey: string }

function rateLabel(rate: TextModelRate): string {
  return rate.free ? 'бесплатно' : profileModelRate(rate.value)
}

const tokenKindLabels: Record<PhoneChatModel['tokenKind'], string> = {
  free: 'Бесплатная модель',
  daily: 'Дневные токены',
  main: 'Основные токены',
}

export default function ProfileChatTextRates({ accountKey }: ProfileChatTextRatesProps) {
  const [rows, setRows] = useState<TextModelRow[] | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    // The mount is keyed by accountKey, so this effect only ever serves one
    // authenticated session and always aborts its request on unmount.
    const controller = new AbortController()
    const publish = (catalog: Awaited<ReturnType<typeof loadChatModels>>) => {
      if (controller.signal.aborted) return
      setRows(textModelRateRows(catalog.models))
      setError('')
    }
    void loadChatModels(controller.signal, publish)
      .then(publish)
      .catch(() => {
        if (controller.signal.aborted) return
        setRows(null)
        setError('Тарифы текстовых моделей сейчас недоступны.')
      })
    return () => controller.abort()
  }, [accountKey])

  return (
    <article className="profile-card profile-chat-rates">
      <div className="profile-section-head"><h3>Тарифы текстовых моделей</h3><span>Токены ИЗО на 1 млн входных и выходных токенов модели</span></div>
      {error && <p className="profile-save-err">{error}</p>}
      {!rows && !error && <p className="profile-model-loading">Загружаем тарифы текстовых моделей...</p>}
      {rows && (rows.length ? (
        <ul className="profile-chat-rate-list">
          {rows.map((row) => (
            <li key={row.id}>
              <div className="profile-chat-rate-copy"><strong>{row.name}</strong><small>{tokenKindLabels[row.tokenKind] || 'Тип токенов не подтверждён'}</small></div>
              <div className="profile-chat-rate-values">
                <span>Вход <b>{rateLabel(row.input)}</b></span>
                <span>Выход <b>{rateLabel(row.output)}</b></span>
              </div>
            </li>
          ))}
        </ul>
      ) : <p className="profile-model-empty">Доступных текстовых моделей сейчас нет.</p>)}
      {rows && rows.length > 0 && <small className="profile-chat-rate-note">Цены могут меняться; фактическое списание за сообщение зависит от объёма ответа.</small>}
    </article>
  )
}
