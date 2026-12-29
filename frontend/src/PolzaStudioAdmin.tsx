import { useState, useEffect, type ReactNode } from 'react'
import { adminFetch } from './adminApi'
import type { Entry } from './useStudioPolicy'

const tiers = ['free', 'mini', 'plus', 'pro', 'business']
const endpoint = '/admin/polza/studio-policy'

export function StudioPolicyRow({entry,model,name,runtime,busy,reload,rates,selection,onDirty,picker}: {
  picker: ReactNode
  rates:ReactNode; selection?:{enabled:boolean;plans:string[]}; onDirty:(id:string,dirty:boolean)=>void
  entry:Entry; model:string; name:string; runtime:string; busy:boolean; reload:(model:string,entry?:Entry)=>void | Promise<number>
}) {
  const [edit,setEdit] = useState<{base:Entry; draft:Entry} | null>(null)
  const draft = edit?.base===entry ? edit.draft : entry
  const setDraft = (next:Entry) => setEdit({base:entry,draft:next})
  const [message,setMessage] = useState('')
  const [saving,setSaving] = useState(false)
  const price = entry.quote
  const blocked = busy || saving || (draft.enabled && (!price || !draft.plans.length))
  const dirty = draft.enabled !== entry.enabled || draft.plans.join() !== entry.plans.join()
  useEffect(()=>{onDirty("polza:"+model,dirty)},[onDirty,model,dirty])
  function change(next:Entry){
    if (busy || saving) return
    if (entry.enabled && !next.plans.length) next={...next,enabled:false}
    setDraft(next)
    setMessage('')
    if (!entry.enabled && !next.enabled) return
    if (next.enabled && (!next.plans.length || !price || (entry.enabled && !entry.current))) return
    if (next.enabled!==entry.enabled || next.plans.join()!==entry.plans.join()) void save(next)
  }
  async function save(target=draft){
    if (busy || saving || (target.enabled && (!price || !target.plans.length))) return
    setSaving(true)
    try {
      const response = await adminFetch(endpoint, {method:'PUT',headers:{'Content-Type':'application/json'},
        body: JSON.stringify({model,revision:entry.revision,enabled:target.enabled,plans:target.plans})})
      if(response.status === 409) {setMessage('Цена или настройки изменились. Обновите строку.');return}
      if(!response.ok) throw Error()
      await reload(model,await response.json())
    } catch {setMessage('Не удалось сохранить. Обновите строку.')}
    finally {setSaving(false)}
  }
  const seconds=Number(price?.profile?.defaults?.duration)
  const status = !price ? 'Нет свежей цены. Обновите каталог.' : !entry.enabled
    ? entry.plans.length ? 'Тарифы сохранены. Включите показ на сайте.' : 'Показ выключен'
    : !entry.current ? 'Цена изменилась. Подтвердите заново.'
    : entry.blockedBy ? entry.blockedBy : runtime === 'disabled' ? 'Показ сохранён. Обработка выключена. Проверьте запуск Studio и подключение сокета.'
    : runtime !== 'ready' ? 'Показ сохранён. Нет связи с обработчиком.' : 'Настроено для выбранных тарифов'
  return <tr>
    <td className="polza-cell-model">{picker}<b className="pz-label">{name}</b><small className="pz-label">{model}</small>
      {seconds>0&&<small className="pz-profile">{seconds} с {price?.profile?.defaults?.resolution&&'· '+price.profile.defaults.resolution} · ≈ {(Number(price?.retail)/seconds).toFixed(2)} ₽/с</small>}</td>
    <td className="api-enabled"><input aria-label={'На сайте: '+name} type="checkbox" checked={draft.enabled}
      disabled={busy || saving || (!price && !draft.enabled)} onChange={e=>change({...draft,enabled:e.target.checked})}/></td>
    <td><div className="tier-checks">{tiers.map(plan=><label key={plan} title={plan}>
      <input type="checkbox" aria-label={'Тариф '+plan+': '+name} checked={draft.plans.includes(plan)} disabled={busy||saving}
        onChange={e=>change({...draft,plans:e.target.checked?[...draft.plans,plan]:draft.plans.filter(t=>t!==plan)})}/><span className="pz-tier-name">{plan[0].toUpperCase()+plan.slice(1)}</span>
    </label>)}</div></td>
    <td><button type="button" className={!dirty&&entry.enabled&&entry.current&&!entry.blockedBy&&runtime==='ready'?'pz-saved':undefined} disabled={blocked||(!dirty && (!entry.enabled||entry.current))}
      aria-label={'Применить: '+name} onClick={()=>void save()}>{saving?'Сохраняем…':!dirty&&entry.enabled&&entry.current?(entry.blockedBy||runtime!=='ready'?'Есть ограничение':'Сохранено'):'Применить'}</button>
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
    </td>
  </tr>
}
