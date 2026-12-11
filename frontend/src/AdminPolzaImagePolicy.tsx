import { useEffect, useState, type FormEvent } from 'react'
import { adminFetch } from './adminApi'

const route = '/admin/polza/image-policy'
const tiers = [['mini', 'Мини'], ['plus', 'Плюс'], ['pro', 'Про'], ['business', 'Бизнес']] as const
const money = [['retailRub','Цена изображения, ₽'], ['creditRub','Цена одного кредита, ₽'],
  ['supplierCapRub','Максимальная цена поставщика, ₽']] as const
type Tier = typeof tiers[number][0]
type Money = typeof money[number][0]
type Policy = {enabled: boolean; plans: Tier[]} & Record<Money,string>
type State = {revision: string; policy: Policy; model: string; supplierRub?: string | null}
const errors: Record<string,string> = {
  POLZA_IMAGE_CONFIG_STALE: 'Настройки изменились в другой вкладке. Загрузите их снова.',
  POLZA_IMAGE_CONFIG_INVALID: 'Проверьте цены и выбранные тарифы.',
  POLZA_IMAGE_CATALOG_STALE: 'Сначала обновите каталог моделей Пользы ИИ.',
  POLZA_IMAGE_ABOVE_CONFIGURED_PRICE: 'Цена поставщика выше указанного предела или вашей цены.',
  POLZA_IMAGE_CAP_ABOVE_RETAIL: 'Предел цены поставщика не может быть выше вашей цены.',
  POLZA_IMAGE_UNVERIFIED_PRICE: 'Не удалось подтвердить цену поставщика. Публикация не изменена.',
}

export function AdminPolzaImagePolicy({disabled}: {disabled?: boolean}) {
  const [state,setState]=useState<State | null>(null)
  const [draft,setDraft]=useState<Policy | null>(null)
  const [busy,setBusy]=useState(false)
  const [feedback,setFeedback]=useState('')
  const [reload,setReload]=useState(0)

  useEffect(()=>{
    let current=true
    void adminFetch(route).then(async r=>{
      if(!r.ok) throw Error()
      const data:State=await r.json()
      if(current){setState(data);setDraft(data.policy);setFeedback('')}
    }).catch(()=>{if(current)setFeedback('Не удалось загрузить настройки изображений.')})
    return ()=>{current=false}
  },[reload])

  async function save(e: FormEvent) {
    e.preventDefault()
    if(!state || !draft || busy || disabled) return
    setBusy(true);setFeedback('')
    try {
      const r=await adminFetch(route,{method:'PUT',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({revision:state.revision,policy:draft})})
      const reply=await r.json()
      if(!r.ok) {setFeedback(errors[reply?.detail] || 'Настройки не сохранены.');return}
      setState(reply);setDraft(reply.policy)
      setFeedback(reply.policy.enabled ? 'Доступ сохранён. Модель появится при рабочем подключении и подтверждённой цене.' : 'Изображения для пользователей выключены.')
    } catch {setFeedback('Не удалось подтвердить сохранение. Загрузите настройки снова.')}
    finally {setBusy(false)}
  }

  return <article className="card">
    <h2>Изображения через Пользу ИИ</h2>
    <p>Seedream 4. Цена поставщика: {state?.supplierRub ? `${state.supplierRub} ₽ за изображение` : 'требует подтверждения по свежему каталогу'}.</p>
    {draft && <form onSubmit={save} className="polza-controls" aria-busy={busy}>
      <fieldset disabled={busy || disabled}>
        <legend>Доступ на сайте</legend>
        <label><input type="checkbox" checked={draft.enabled} onChange={e=>setDraft({...draft,enabled:e.target.checked})}/> Показать выбранным тарифам</label>
        {tiers.map(([key,label])=><label key={key}><input type="checkbox" checked={draft.plans.includes(key)}
          onChange={e=>setDraft({...draft,plans:e.target.checked ? [...draft.plans,key] : draft.plans.filter(p=>p!==key)})}/> {label}</label>)}
      </fieldset>
      {money.map(([key,label])=><label key={key}>{label}<input inputMode="decimal" pattern="[0-9]+([.,][0-9]{1,8})?"
        disabled={busy || disabled} required={draft.enabled} maxLength={15} value={draft[key]}
        onChange={e=>setDraft({...draft,[key]:e.target.value.replace(',','.')})}/></label>)}
      <button type="submit" disabled={busy || disabled}>{draft.enabled && !state?.policy.enabled ? 'Сохранить и включить' : 'Сохранить настройки'}</button>
    </form>}
    <button type="button" disabled={busy || disabled} onClick={()=>setReload(n=>n+1)}>Загрузить настройки снова</button>
    {feedback && <p role="status">{feedback}</p>}
  </article>
}
