import { useState } from 'react'
import { adminFetch } from './adminApi'
import type { CatalogBusinessRow } from './polzaCatalogBusiness'
import type { Selection } from './useStudioPolicy'

const plans = ['free','mini','plus','pro','business']

export function CatalogSelection({row,saved,busy,onDirty,update}: {
  row:CatalogBusinessRow
  saved:Selection
  busy:boolean
  onDirty:(id:string,dirty:boolean)=>void
  update:(id:string,entry:Selection)=>void
}) {
  const [draft,setDraft]=useState(saved)
  const [waiting,setWaiting]=useState(false)
  const [message,setMessage]=useState('')
  const dirty=draft.enabled!==saved.enabled || draft.plans.join()!==saved.plans.join()
  const reason=row.archived?'Снята у поставщика. Последние известные цены.'
    :row.pricingConditional?'Нужен расчёт конкретного запроса'
    :row.group==='text'?'Нужен маршрут чата':'Нужен обработчик этого формата'
  function change(next:Selection){
    setDraft(next)
    setMessage('')
    onDirty('polza:'+row.upstreamId,next.enabled!==saved.enabled||next.plans.join()!==saved.plans.join())
  }
  async function save(){
    setWaiting(true)
    try{
      const response=await adminFetch('/admin/polza/catalog-access',{method:'PUT',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({model:row.upstreamId,revision:saved.revision,enabled:draft.enabled,plans:draft.plans})})
      if(response.status===409){setMessage('Каталог или выбор изменился. Обновите страницу.');return}
      if(!response.ok)throw Error()
      const entry=await response.json()
      if(!entry.revision)throw Error()
      onDirty('polza:'+row.upstreamId,false)
      update(row.upstreamId,entry)
    }catch{setMessage('Не удалось сохранить выбор')}
    finally{setWaiting(false)}
  }
  return <>
    <td className="api-enabled"><div className="polza-cell-active">
      <label className="polza-publish-toggle">
        <input type="checkbox" checked={draft.enabled} disabled={busy||waiting}
          aria-label={'Выбрать: '+row.name} onChange={event=>change({...draft,enabled:event.target.checked})}/>
      </label>
      <small>{saved.enabled?'Выбрана · показ приостановлен':'Показ выключен'}</small>
      <small style={{display:"block",lineHeight:1.4}}>{reason}</small></div>
    </td>
    <td><div className="tier-checks">{plans.map(plan=><label key={plan} title={plan}>
      <input type="checkbox" disabled={busy||waiting} aria-label={'Тариф '+plan+': '+row.name}
        checked={draft.plans.includes(plan)} onChange={e=>change({...draft,plans:e.target.checked?
          [...draft.plans,plan]:draft.plans.filter(item=>item!==plan)})}/>
      <span>{plan[0].toUpperCase()+plan.slice(1)}</span>
    </label>)}</div></td>
    <td><button type="button" aria-label={'Сохранить выбор: '+row.name}
      disabled={waiting||busy||(!dirty&&!saved.changed)||(draft.enabled&&!draft.plans.length)}
      onClick={()=>void save()}>{waiting?'Сохраняем…':'Сохранить выбор'}</button>
      {draft.enabled&&!draft.plans.length&&<small>Выберите тариф</small>}
      {saved.changed&&<small>Данные модели изменились</small>}
      {message&&<small role="alert">{message}</small>}
    </td>
  </>
}
