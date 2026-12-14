import { useState, useEffect, type ReactNode } from 'react'
import { adminFetch } from './adminApi'
import type { Entry } from './useStudioPolicy'

const tiers = ['mini', 'plus', 'pro', 'business']
const endpoint = '/admin/polza/studio-policy'

export function StudioPolicyRow({entry,model,name,runtime,busy,reload,rates,selection,onDirty}: {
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
  const status = !price ? 'Нет свежей цены. Обновите каталог.' : !entry.enabled ? 'Показ выключен'
    : !entry.current ? 'Цена изменилась. Подтвердите заново.'
    : entry.blockedBy ? entry.blockedBy : runtime === 'disabled' ? 'Показ сохранён. Обработка выключена.'
    : runtime !== 'ready' ? 'Показ сохранён. Нет связи с обработчиком.' : 'Настроено для выбранных тарифов'
  return <tr>
    <td><b>{name}</b><small>{model}</small></td>
    <td className="api-enabled"><input aria-label={'На сайте: '+name} type="checkbox" checked={draft.enabled}
      disabled={busy || saving || (!price && !draft.enabled)} onChange={e=>setDraft({...draft,enabled:e.target.checked})}/></td>
    <td><div className="tier-checks">{tiers.map(plan=><label key={plan} title={plan}>
      <input type="checkbox" aria-label={'Тариф '+plan+': '+name} checked={draft.plans.includes(plan)} disabled={busy||saving}
        onChange={e=>setDraft({...draft,plans:e.target.checked?[...draft.plans,plan]:draft.plans.filter(t=>t!==plan)})}/>
    </label>)}</div></td>
    <td><button type="button" disabled={blocked||(!dirty && (!entry.enabled||entry.current))}
      aria-label={'Применить: '+name} onClick={()=>void save()}>Применить</button>
      {selection?.enabled && !dirty && <button type="button" disabled={busy||saving}
        onClick={()=>setDraft({...entry,enabled:true,plans:selection.plans})}>Взять выбор · {selection.plans.join(', ')}</button>}
      {draft.enabled && !draft.plans.length && <small>Выберите тариф</small>}
      {message && <button type="button" onClick={()=>reload(model)}>{message}</button>}</td>
    <td className="polza-cell-buy">{price ? (price.profile?.operation?'до ':'')+price.cost+' ₽' : '—'}{rates}</td>
    <td className="polza-cell-sell">{price ? <>{price.profile?.operation?'до ':''}{price.retail} ₽<small>{price.profile?.operation?'Резерв до ':''}{price.tokens} ток. за запрос · маржа {price.margin/100}%</small></> : '—'}</td>
    <td role="status">{status}</td>
  </tr>
}
