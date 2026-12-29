import {useEffect,useRef,useState} from 'react'
import {applyOne,intent,PricingConflict,type Item,type Change,type Updates} from './polzaBatchActions'
import type {Entry} from './useStudioPolicy'
import type {RetailState} from './polzaRetailPolicy'
import './PolzaBatch.css'

type Props={
  visible:Item[]; selected:Set<string>; pick:(ids:Set<string>)=>void
  filter:string; setFilter:(value:string)=>void; order:string; setOrder:(value:string)=>void
  group:string; locked:boolean; busy:boolean; running:(v:boolean)=>void
  retail:RetailState|null; update:Updates; verify:(saved:Map<string,Entry>)=>Promise<number>
}
const tiers=['free','mini','plus','pro','business']
const money=(n:number|null)=>n===null?'—':n.toLocaleString('ru-RU',{maximumFractionDigits:4})+' ₽'
export function PolzaBatch(p:Props){
  const [action,setAction]=useState<Change>('add')
  const [plans,setPlans]=useState<string[]>([])
  const [progress,setProgress]=useState('')
  const [errors,setErrors]=useState<string[]>([])
  const [review,setReview]=useState('')
  const running=useRef(false)
  const controller=useRef<AbortController|null>(null)
  useEffect(()=>()=>controller.current?.abort(),[])
  const rows=p.visible.filter(r=>r.writable)
  const picked=rows.filter(r=>p.selected.has(r.id))
  const changes=picked.filter(r=>intent(r,action,plans).changed)
  const targets=changes.filter(r=>!intent(r,action,plans).enabled||r.canEnable)
  const skipped=changes.filter(r=>!targets.includes(r))
  const waiting=targets.filter(r=>intent(r,action,plans).enabled&&r.reason)
  const fingerprint=JSON.stringify([action,plans,targets.map(r=>[r.id,r.pricing,r.enabled,r.plans,r.sell,r.priceOut,r.costRaw,r.native?.policy.supplierCapRub,r.reason,r.studio?.revision,r.native?.revision,r.selection?.revision]),p.retail?.revision])
  const checking=review===fingerprint
  const allowed=targets.length>0&&(action==='disable'||plans.length>0)&&!p.locked&&!p.busy
  const selectAll=!!rows.length&&picked.length===rows.length
  async function apply(){
    if(!checking||!allowed||running.current)return
    running.current=true
    p.running(true)
    setReview('')
    setErrors([])
    const abort=new AbortController()
    controller.current=abort
    const failures:string[]=[]
    let retail=p.retail, saved=0, deferred=0
    const left=new Set(p.selected)
    const written=new Map<string,Entry>()
    const update:Updates={...p.update,studio:(id,entry)=>{written.set(id,entry)},
      native:(id,state)=>{
        p.update.native(id,state)
        if(state.policy.enabled&&state.runtimeState!=='ready')deferred++
      }}
    try{
      for(const row of targets){
        if(abort.signal.aborted)break
        setProgress('Сохраняем '+(saved+failures.length+1)+' из '+targets.length)
        const timer=window.setTimeout(()=>abort.abort(),20000)
        try{
          retail=await applyOne(row,action,plans,retail,update,abort.signal)
          saved++
          if(row.kind==='selection'&&intent(row,action,plans).enabled)deferred++
          left.delete(row.id)
        }catch(e){
          failures.push(row.name+' — '+(abort.signal.aborted?'Ответ не получен. Проверьте настройки':e instanceof Error?e.message:'Сбой сохранения'))
          if(e instanceof PricingConflict)break
        }finally{clearTimeout(timer)}
      }
    }finally{
      if(written.size){
        setProgress('Проверяем доступность сохранённых моделей…')
        deferred+=await p.verify(written)
      }
      p.pick(left)
      setErrors(failures)
      const unsent=targets.length-saved-failures.length
      setProgress('Сохранено '+saved+' из '+targets.length+' · с ограничениями или без подтверждения '+deferred+' · ошибок '+failures.length+
        (unsent?' · не отправлено '+unsent:''))
      running.current=false
      p.running(false)
    }
  }
  return <section className="pz-batch" aria-label="Групповая настройка тарифов">
    <div className="pz-tools">
      <label>Сортировка<select disabled={p.busy} value={p.order} onChange={e=>p.setOrder(e.target.value)}>
        <option value="">По умолчанию</option><option value="sale">Продажа ↑</option><option value="-sale">Продажа ↓</option>
        <option value="cost">Закупка ↑</option><option value="-cost">Закупка ↓</option>
        {p.group==='video'&&<option value="per">Продажа за секунду ↑</option>}
        {p.group==='text'&&<option value="outSale">Продажа за ответ ↑</option>}
        <option value="name">По названию</option>
      </select></label>
      <label>Состояние<select disabled={p.busy} value={p.filter} onChange={e=>p.setFilter(e.target.value)}>
        <option value="">Все модели</option><option value="on">Показ сохранён</option><option value="off">Показ выключен</option>
        <option value="priced">Есть цена и маршрут</option><option value="blocked">Есть ограничения</option><option value="picked">Мой выбор</option>
      </select></label>
      <label><input type="checkbox" checked={selectAll} ref={node=>{if(node)node.indeterminate=!!picked.length&&!selectAll}}
        disabled={!rows.length||p.busy} onChange={()=>{
          const next=new Set(p.selected)
          for(const row of rows){if(selectAll)next.delete(row.id);else next.add(row.id)}
          p.pick(next)
        }}/>Все видимые ({rows.length})</label>
      <span>Выбрано {picked.length}{p.selected.size>picked.length?' · вне фильтра '+(p.selected.size-picked.length):''}</span>
      {p.selected.size>0&&<button type="button" disabled={p.busy} onClick={()=>p.pick(new Set())}>Снять выбор</button>}
    </div>
    <small>{p.group==='video'?'Сравнивайте длительность и разрешение. За секунду указан ориентир.':
      p.group==='text'?'Чаты сравниваются по входу за 1 млн токенов. Для ответа выберите отдельную сортировку.':
      'Сравнение внутри категории. Учитывайте единицу цены.'} Без цены — в конце.</small>
    {picked.length>0&&<div className="pz-tools">
      <label>Действие<select disabled={p.busy} value={action} onChange={e=>setAction(e.target.value as Change)}>
        <option value="add">Включить и добавить тарифы</option><option value="remove">Убрать тарифы</option><option value="disable">Выключить показ</option>
      </select></label>
      {action!=='disable'&&tiers.map(t=><label key={t}><input type="checkbox" aria-label={'Для выбранных · '+t} disabled={p.busy}
        checked={plans.includes(t)} onChange={e=>setPlans(e.target.checked?[...plans,t]:plans.filter(v=>v!==t))}/>{t[0].toUpperCase()+t.slice(1)}</label>)}
      <button type="button" className="pz-primary" disabled={!allowed} onClick={()=>setReview(fingerprint)}>Проверить изменения ({targets.length})</button>
    </div>}
    {picked.length>0&&<small>{p.locked?'Завершите правки в строке и сохраните маржу. Проверьте актуальность каталога.':
      'Меняются только видимые выбранные строки. Остальные тарифы сохраняются. Без тарифов показ отключается. На Free также нужны основные токены.'}</small>}
    {picked.length>0&&skipped.length>0&&<p>Пропущены до проверки цены или подключения — {skipped.map(x=>x.name).join(', ')}</p>}
    {checking&&allowed&&<div className="pz-review">
      <strong>Подтвердите показ и тарифы · {targets.length}</strong>
      {!!waiting.length&&<p>У {waiting.length} моделей есть ограничения. Выбор сохранится, доступ появится только после подключения и проверки условий.</p>}
      <ul>{targets.map(r=>{
        const next=intent(r,action,plans)
        return <li key={r.id}>{r.name} · {next.enabled?'показ включён':'показ выключен'} · {next.plans.join(', ')||'без тарифов'} · {r.studio?.quote?.profile?.operation?'до ':''}{money(r.sale)}{r.seconds?' за '+r.seconds+' с':''}
          {r.native&&next.enabled&&' · предел закупки '+(r.native.policy.supplierCapRub||r.costRaw)+' ₽'}
          {r.group==='text'&&!r.studio?' / '+money(r.outSale)+' за 1 млн токенов':''} {r.reason&&' · '+r.reason}</li>
      })}</ul>
      <button type="button" className="pz-primary" onClick={()=>void apply()}>Применить к {targets.length}</button>
      <button type="button" onClick={()=>setReview('')}>Отмена</button>
    </div>}
    {progress&&<strong role="status">{progress}</strong>}
    {!!errors.length&&<div role="alert">{errors.map(msg=><p key={msg}>{msg}</p>)}</div>}
  </section>
}
