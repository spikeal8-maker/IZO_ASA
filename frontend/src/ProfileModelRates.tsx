import { useEffect, useState } from 'react'
import ProfileChatTextRates from './ProfileChatTextRates'
import { profileModelRate } from './tokenVisual'
import { fetchPolzaQuote, POLZA_IMAGE_MODELS, type PolzaImageModel } from './studio/polzaImageOfferApi'

type Offer = NonNullable<Awaited<ReturnType<typeof fetchPolzaQuote>>>
const models = Object.keys(POLZA_IMAGE_MODELS) as PolzaImageModel[]

export default function ProfileModelRates({ accountKey }: { accountKey: string }) {
  return <><ProfilePolzaImageRates key={accountKey} /><ProfileChatTextRates accountKey={accountKey} /></>
}

function ProfilePolzaImageRates() {
  const [offers, setOffers] = useState<Partial<Record<PolzaImageModel, Offer>>>({})

  useEffect(() => {
    const owner = new AbortController()
    for (const id of models) {
      const signal = AbortSignal.any([owner.signal, AbortSignal.timeout(5000)])
      void fetchPolzaQuote(signal, id).then(offer => {
        if (!signal.aborted && offer) setOffers(previous => ({ ...previous, [id]: offer }))
      }).catch(() => undefined)
    }
    return () => owner.abort()
  }, [])

  const rows = models.flatMap(id => {
    const offer = offers[id]
    return offer ? [{ id, offer }] : []
  })
  if (!rows.length) return null
  return (
    <article className="profile-card profile-polza-image-rates">
      <div className="profile-section-head"><h3>Тарифы изображений · Польза ИИ</h3><span>Токены ИЗО за изображение 1:1</span></div>
      <ul className="profile-chat-rate-list">
        {rows.map(({ id, offer }) => <li key={id} className="profile-polza-image-rate">
          <div className="profile-chat-rate-copy"><strong>{POLZA_IMAGE_MODELS[id]}</strong><small>Польза ИИ</small></div>
          <div className="profile-chat-rate-values">{'quote' in offer
            ? <b>{profileModelRate(offer.tokens)} / изображение</b>
            : <a href="/profile/tariffs">Тариф: {offer.requiredPlans.map(plan => offer.requiredPlanLabels[plan]).join(', ')}</a>}
          </div>
        </li>)}
      </ul>
      <small className="profile-chat-rate-note">Фактические списания и возвраты в истории использования.</small>
    </article>
  )
}
