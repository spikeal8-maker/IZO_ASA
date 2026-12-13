import { useEffect, useState } from 'react'
import { adminFetch } from './adminApi'
import { parseRubScaled, providerRubLabel } from './polzaCatalogBusiness.ts'
import { formatRubTwoDecimals, parseMarginPercent, proposedKopecks } from './polzaAdminQuote.ts'
const tiers = [['mini', 'Мини'], ['plus', 'Плюс'], ['pro', 'Про'], ['business', 'Бизнес']] as const
const money = [['retailRub','Цена изображения, ₽'], ['creditRub','Цена одного кредита, ₽'],
  ['supplierCapRub','Максимальная цена поставщика, ₽']] as const
type Tier = typeof tiers[number][0]
type Money = typeof money[number][0]
type Policy = {enabled: boolean; plans: Tier[]} & Record<Money,string>
type State = {revision: string; policy: Policy; model: string; supplierRub?: string | null; maximumKnownRub?: string | null}
const errors: Record<string,string> = {
  POLZA_IMAGE_CONFIG_STALE: 'Настройки изменились в другой вкладке. Загрузите их снова.',
  POLZA_IMAGE_CONFIG_INVALID: 'Проверьте цены и выбранные тарифы.',
  POLZA_IMAGE_CATALOG_STALE: 'Сначала обновите каталог моделей Пользы ИИ.',
  POLZA_IMAGE_ABOVE_CONFIGURED_PRICE: 'Цена поставщика выше указанного предела или вашей цены.',
  POLZA_IMAGE_CAP_ABOVE_RETAIL: 'Предел цены поставщика не может быть выше вашей цены.',
  POLZA_IMAGE_UNVERIFIED_PRICE: 'Не удалось подтвердить цену поставщика. Публикация не изменена.',
  VIDEO_POLICY_STALE: 'Настройки видео изменились в другой вкладке. Загрузите их снова.',
  VIDEO_POLICY_INVALID: 'Проверьте цены и выбранные тарифы для видео.',
  VIDEO_POLICY_UNCONFIRMED: 'Обновите каталог и проверьте предел цены поставщика.',
  VIDEO_PRICE_UNCONFIRMED: 'Не удалось подтвердить цену поставщика для видео.',
}

export function AdminPolzaImagePolicy({disabled, media='image', marginInput, onDirtyChange}: {disabled?: boolean; media?: 'image' | 'video'; marginInput: string; onDirtyChange: (dirty: boolean) => void}) {
  const video = media === 'video'
  const route = '/admin/polza/' + media + '-policy'
  const [state,setState]=useState<State | null>(null)
  const [draft,setDraft]=useState<Policy | null>(null)
  const [busy,setBusy]=useState(false)
  const [feedback,setFeedback]=useState('')
  const [reload,setReload]=useState(0)
  const dirty = !!state && !!draft && JSON.stringify(state.policy) !== JSON.stringify(draft)
  useEffect(() => onDirtyChange(dirty), [dirty, onDirtyChange])

  useEffect(()=>{
    let current=true
    void adminFetch(route).then(async r=>{
      if(!r.ok) throw Error()
      const data:State=await r.json()
      if(current){setState(data);setDraft(data.policy);setFeedback('')}
    }).catch(()=>{if(current)setFeedback(video ? 'Не удалось загрузить настройки видео.' : 'Не удалось загрузить настройки изображений.')})
    return ()=>{current=false}
  },[reload,route,video])

  async function save() {
    if(!state || !draft || busy || disabled) return
    setBusy(true);setFeedback('')
    try {
      const r=await adminFetch(route,{method:'PUT',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({revision:state.revision,policy:draft})})
      const reply=await r.json()
      if(!r.ok) {setFeedback(errors[reply?.detail] || 'Настройки не сохранены.');return}
      setState(reply);setDraft(reply.policy)
      setFeedback(reply.policy.enabled ? 'Доступ сохранён. Модель появится при рабочем подключении и подтверждённой цене.'
        : video ? 'Видео через Пользу ИИ для пользователей выключено.' : 'Изображения для пользователей выключены.')
    } catch {setFeedback('Не удалось подтвердить сохранение. Загрузите настройки снова.')}
    finally {setBusy(false)}
  }

  const supplier = video ? state?.maximumKnownRub : state?.supplierRub
  const clipUnit = video ? "за ролик" : "за изображение"
  const cost = typeof supplier === 'string' ? parseRubScaled(providerRubLabel(supplier)) : null
  const marginBps = parseMarginPercent(marginInput)
  const proposed = cost === null || marginBps === null ? null : proposedKopecks(cost, marginBps)
  // Plain decimal for the price field input; the visible label keeps two decimals.
  const recommended = proposed === null ? null
    : `${proposed / 100n}.${String(proposed % 100n).padStart(2, '0')}`

  return <article className="card polza-media-access" id="polza-media-access">
    <h2>{video ? 'Видео через Пользу ИИ' : 'Изображения через Пользу ИИ'}</h2>
    <p>{video ? 'Grok Imagine Video 1.5 · профиль 1 с, 480p' : 'Seedream 4'}</p>
    {draft && <form onSubmit={event => event.preventDefault()} aria-busy={busy}>
      <div className="polza-table polza-media-inline"><table>
        <thead><tr><th>Модель</th><th className="api-enabled">Показ</th><th>Тарифы</th><th>Покупаем</th><th>Продаём</th><th>Изменения</th></tr></thead>
        <tbody><tr>
          <td>{video ? 'Grok Imagine Video 1.5' : 'Flux2'}</td>
          <td className="api-enabled"><input type="checkbox" aria-label="Показать выбранным тарифам" checked={draft.enabled}
            disabled={busy || disabled} onChange={e=>setDraft({...draft,enabled:e.target.checked})}/><br />
            <small>{state?.policy.enabled ? 'Сохранено: показ включён' : 'Сохранено: показ выключен'}</small></td>
          <td><div className="tier-checks">
            {tiers.map(([key,label])=><label key={key}><input type="checkbox" checked={draft.plans.includes(key)} disabled={busy || disabled}
              onChange={e=>setDraft({...draft,plans:e.target.checked ? [...draft.plans,key] : draft.plans.filter(p=>p!==key)})}/><span>{label}</span></label>)}
          </div></td>
          <td title={typeof supplier === 'string' ? supplier + ' ₽' : undefined}>
            {cost === null ? '—' : <>{formatRubTwoDecimals(cost)} {clipUnit}</>}
            {video && cost !== null && <small className="polza-cell-sell-note">максимум по каталогу</small>}
          </td>
          <td><label className="polza-compact-price">{video ? 'Цена видео, ₽' : 'Цена изображения, ₽'}
            <input inputMode="decimal" pattern="[0-9]+([.,][0-9]{1,8})?" disabled={busy || disabled} required={draft.enabled} maxLength={15}
              value={draft.retailRub} onChange={e=>setDraft({...draft,retailRub:e.target.value.replace(',','.')})}/></label>
            {recommended && <div className="polza-media-recommendation">
              <small>При марже {marginInput}%: <strong>{recommended} ₽</strong> {clipUnit}</small>
              <button type="button" disabled={busy || disabled} onClick={() => setDraft({...draft, retailRub: recommended})}>Подставить расчёт</button>
            </div>}
          </td>
          <td>
            {dirty && <small className="polza-row-draft">Черновик · не применён</small>}
            <button type="button" disabled={busy || disabled || !dirty} onClick={event => {
              if (event.currentTarget.form?.reportValidity()) void save()
            }}> {video ? 'Сохранить настройки видео' : draft.enabled && !state?.policy.enabled ? 'Сохранить и включить' : 'Сохранить настройки'}</button>
            <details className="polza-media-terms"><summary>Условия</summary><div className="polza-controls">
              {money.filter(([key])=>key!=='retailRub').map(([key,label])=><label key={key}>{label}<input inputMode="decimal" pattern="[0-9]+([.,][0-9]{1,8})?"
                disabled={busy || disabled} maxLength={15} value={draft[key]}
                onChange={e=>setDraft({...draft,[key]:e.target.value.replace(',','.')})}/></label>)}
              <button type="button" disabled={busy || disabled} onClick={()=>setReload(n=>n+1)}>{video ? 'Загрузить настройки видео' : 'Загрузить настройки снова'}</button>
            </div></details>
          </td>
        </tr></tbody>
      </table></div>
    </form>}
    {!draft && <button type="button" disabled={busy || disabled} onClick={()=>setReload(n=>n+1)}>Загрузить настройки снова</button>}
    {feedback && <p role="status">{feedback}</p>}
  </article>
}
