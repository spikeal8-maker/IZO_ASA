import { useState, useEffect, type ReactNode } from 'react'
import { adminFetch } from './adminApi'
import type { Entry } from './useStudioPolicy'

const tiers = ['mini', 'plus', 'pro', 'business']
const endpoint = '/admin/polza/studio-policy'

export function StudioPolicyRow({entry,model,name,runtime,busy,reload,rates,selection,onDirty,picker}: {
  picker: ReactNode
  rates:ReactNode; selection?:{enabled:boolean;plans:string[]}; onDirty:(id:string,dirty:boolean)=>void
  entry:Entry; model:string; name:string; runtime:string; busy:boolean; reload:(model:string,entry?:Entry)=>void
}) {
  const [draft,setDraft] = useState(entry)
  const [message,setMessage] = useState('')
  const [saving,setSaving] = useState(false)
  const price = entry.quote
  const blocked = busy || saving || (draft.enabled && (!price || !draft.plans.length))
  const dirty = draft.enabled !== entry.enabled || draft.plans.join() !== entry.plans.join()
  useEffect(()=>{onDirty("polza:"+model,dirty)},[onDirty,model,dirty])
  async function save(){
    if (blocked) return
    setSaving(true)
    try {
      const response = await adminFetch(endpoint, {method:'PUT',headers:{'Content-Type':'application/json'},
        body: JSON.stringify({model,revision:entry.revision,enabled:draft.enabled,plans:draft.plans})})
      if(response.status === 409) {setMessage('Цена или настройки изменились. Обновите строку.');return}
      if(!response.ok) throw Error()
      reload(model,await response.json())
    } catch {setMessage('Не удалось сохранить. Обновите строку.')}
    finally {setSaving(false)}
  }
  const seconds=Number(price?.profile?.defaults?.duration)
  const status = !price ? 'Нет свежей цены. Обновите каталог.' : !entry.enabled
    ? entry.plans.length ? 'Тарифы сохранены. Включите показ на сайте.' : 'Показ выключен'
    : !entry.current ? 'Цена изменилась. Подтвердите заново.'
    : entry.blockedBy ? entry.blockedBy : runtime === 'disabled' ? 'Показ сохранён. Обработка выключена.'
    : runtime !== 'ready' ? 'Показ сохранён. Нет связи с обработчиком.' : 'Настроено для выбранных тарифов'
  return <tr>
    <td className="polza-cell-model">{picker}<b className="pz-label">{name}</b><small className="pz-label">{model}</small>
      {seconds>0&&<small className="pz-profile">{seconds} с {price?.profile?.defaults?.resolution&&'· '+price.profile.defaults.resolution} · ≈ {(Number(price?.retail)/seconds).toFixed(2)} ₽/с</small>}</td>
    <td className="api-enabled"><input aria-label={'На сайте: '+name} type="checkbox" checked={draft.enabled}
      disabled={busy || saving || (!price && !draft.enabled)} onChange={e=>setDraft({...draft,enabled:e.target.checked})}/></td>
    <td><div className="tier-checks">{tiers.map(plan=><label key={plan} title={plan}>
      <input type="checkbox" aria-label={'Тариф '+plan+': '+name} checked={draft.plans.includes(plan)} disabled={busy||saving}
        onChange={e=>setDraft({...draft,plans:e.target.checked?[...draft.plans,plan]:draft.plans.filter(t=>t!==plan)})}/><span className="pz-tier-name">{plan[0].toUpperCase()+plan.slice(1)}</span>
    </label>)}</div></td>
    <td><button type="button" className={!dirty&&entry.enabled&&entry.current?'pz-saved':undefined} disabled={blocked||(!dirty && (!entry.enabled||entry.current))}
      aria-label={'Применить: '+name} onClick={()=>void save()}>{saving?'Сохраняем…':!dirty&&entry.enabled&&entry.current?'Сохранено':'Применить'}</button>
      {selection?.enabled && !dirty && <button type="button" disabled={busy||saving}
        onClick={()=>setDraft({...entry,enabled:true,plans:selection.plans})}>Взять выбор · {selection.plans.join(', ')}</button>}
      {draft.enabled && !draft.plans.length && <small>Выберите тариф</small>}
      {message && <button type="button" onClick={()=>reload(model)}>{message}</button>}</td>
    <td className="polza-cell-buy"><small className="polza-phone-price-title">Покупаем</small>
      {price?<span title={price.cost+' ₽'}>{price.profile?.operation?'до ':''}{Number(price.cost).toLocaleString('ru-RU',{maximumFractionDigits:8,minimumFractionDigits:2})} ₽</span>:'—'}{rates}</td>
    <td className="polza-cell-sell"><small className="polza-phone-price-title">Продаём</small>{price ? <>{price.profile?.operation?'до ':''}{price.retail} ₽<small className="pz-label">{price.profile?.operation?'Резерв до ':''}{price.tokens} ток. за запрос · маржа {price.margin/100}%</small></> : '—'}</td>
    <td role="status" className={entry.enabled&&(entry.blockedBy||runtime!=='ready')?'pz-blocked':undefined}>{status}
      {!entry.enabled&&(entry.blockedBy||runtime!=='ready')&&<small className="pz-blocked">{entry.blockedBy||'Studio не подключена'}</small>}
      {entry.enabled&&entry.blockedBy&&runtime!=='ready'&&<small className="pz-blocked">Studio не подключена</small>}
      {entry.enabled&&(entry.blockedBy||runtime!=='ready')&&<button type="button" disabled={busy||saving||dirty}
        onClick={()=>reload(model)}>Обновить проверку</button>}</td>
  </tr>
}
