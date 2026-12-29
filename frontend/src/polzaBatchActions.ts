import {adminFetch} from './adminApi'
import {parseRubScaled,providerRubLabel,type CatalogBusinessRow as Row} from './polzaCatalogBusiness'
import {proposedKopecks} from './polzaAdminQuote'
import {publicPolzaId,retailControl,saveRetailEntry,type RetailPlan,type RetailState} from './polzaRetailPolicy'
import type {Entry,Selection} from './useStudioPolicy'

export type Native = {
  revision:string; model:string; runtimeState?:string; routeReady?:boolean
  policy:{enabled:boolean;plans:string[];retailRub:string;supplierCapRub?:string}
  supplierRub?:string|null; maximumKnownRub?:string|null
}
type Source={catalogRevision:number;retail:RetailState|null; studio?:Entry; native?:Native; selection?:Selection; runtime?:string; margin:bigint|null}
export type Change='add'|'remove'|'disable'
const rub=(v?:string|null)=> v && parseRubScaled(v)!==null ? Number(v):null
const retailPrice=(v:string|undefined|null,margin:bigint|null)=>{
  const n=v?parseRubScaled(providerRubLabel(v)):null
  const cents=n!==null&&margin!==null?proposedKopecks(n,margin):null
  return cents===null?null:(cents/100n).toString()+'.'+String(cents%100n).padStart(2,'0')
}
export function describe(row:Row,s:Source){
  const key=publicPolzaId(row.upstreamId)
  const {native,retail,margin,selection}=s
  const studio=s.studio?.quote||s.studio?.enabled?s.studio:undefined
  const q=studio?.quote
  const rule=retail?.rows[key]
  const control=retailControl(row,retail)
  const state=native?.policy??studio??(control!=='none'?rule:selection)
  const kind=native?'media':studio?'studio':control!=='none'?'retail':selection?'selection':'unknown'
  const cost=native?(native.maximumKnownRub??native.supplierRub):q?.cost??row.inputPerMillionRub
  const priceIn=rule?.retailInRub??retailPrice(row.inputPerMillionRub,margin)
  const priceOut=rule?.retailOutRub??retailPrice(row.outputPerMillionRub,margin)
  const sell=native?(native.policy.retailRub||retailPrice(cost,margin)):q?.retail??priceIn
  const seconds=native&&row.group==='video'?1:Number(q?.profile?.defaults?.duration)
  const enabled=!!state?.enabled
  const writable=!row.archived&&(kind==='media'?!!native?.revision:
    kind==='studio'?!!studio?.revision:kind==='retail'?control==='full':kind==='selection'&&!!selection?.revision)
  const canEnable=kind==='media'?native?.routeReady!==false&&!!cost&&!!sell:
    kind==='studio'?!!q&&(!enabled||studio?.current):
    kind==='retail'?control==='full'&&!!priceIn&&!!priceOut:kind==='selection'
  const reason=kind==='selection'?'Только выбор, нет маршрута':native?(
    native.routeReady===false?'Маршрут отключён':native.runtimeState!=='ready'?'Подключение не подтверждено':''):
    studio?studio.blockedBy||(!q?'Нет цены':enabled&&!studio.current?'Нужно обновить цену':s.runtime!=='ready'?'Studio не подключена':''):
    control!=='full'?'Маршрут недоступен':''
  const sale=rub(sell)
  return {id:row.upstreamId,key,name:row.name,kind,enabled,plans:state?.plans??[],reason,writable,canEnable,
    cost:rub(cost),sale,per:seconds>0&&sale!==null?sale/seconds:null,seconds:seconds>0?seconds:null,
    out:rub(row.outputPerMillionRub),outSale:rub(priceOut),priceIn,priceOut,sell,costRaw:cost,
    native,studio,selection,rule,group:row.group,pricing:s.catalogRevision+':'+String(margin)}
}
export type Item=ReturnType<typeof describe>
export function intent(item:Item,action:Change,plans:string[]){
  const next=action==='add'?[...new Set([...item.plans,...plans])]:
    action==='remove'?item.plans.filter(t=>!plans.includes(t)):item.plans
  const enabled=action==='add'||(action==='remove'&&item.enabled&&next.length>0)
  return {plans:next,enabled,changed:enabled!==item.enabled||next.join()!==item.plans.join()}
}
export type Updates={
  native:(id:string,n:Native)=>void
  studio:(id:string,e:Entry)=>void
  selection:(id:string,e:Selection)=>void
  retail:(next:RetailState)=>void
}
export class PricingConflict extends Error {}
function samePrice(a?:string|null,b?:string|null){
  return parseRubScaled(a)===parseRubScaled(b)&&parseRubScaled(a)!==null
}
export async function applyOne(item:Item,action:Change,plans:string[],retail:RetailState|null,update:Updates,signal:AbortSignal){
  const {id,key,native,studio,selection}=item
  const {enabled,plans:next}=intent(item,action,plans)
  if(!item.writable||(enabled&&!item.canEnable))throw Error('Проверьте цену и маршрут')
  if(item.kind==='retail'&&retail){
    // A previous PUT returns a new catalogue-wide revision. Never rebase a
    // pending row over another operator's concurrent policy or routing change.
    if(!retail.routed.has(key)||JSON.stringify(retail.rows[key])!==JSON.stringify(item.rule))
      throw Error('Условия изменились. Обновите каталог и проверьте тарифы')
    if(item.priceIn===null||item.priceOut===null)throw Error('Цена не подтверждена')
    const result=await saveRetailEntry((p,o)=>{
      const headers=new Headers(o?.headers)
      headers.set('X-IZO-Polza-Pricing',item.pricing)
      return adminFetch(p,{...o,headers,signal})
    },retail.revision,key,{
      enabled,plans:next as RetailPlan[],retailInRub:item.priceIn,retailOutRub:item.priceOut})
    if(result.status==='conflict')throw new PricingConflict('Условия изменились. Обновите каталог и проверьте цены')
    if(result.status!=='saved')throw Error(result.message)
    const confirmed=result.retail.rows[key]
    if(!samePrice(confirmed.retailInRub,item.priceIn)||!samePrice(confirmed.retailOutRub,item.priceOut))
      throw new PricingConflict('Цена не подтверждена. Проверьте сохранённые настройки')
    if(confirmed.enabled!==enabled||confirmed.plans.length!==next.length||!next.every(t=>confirmed.plans.includes(t as RetailPlan)))
      throw Error('Тарифы не подтверждены. Обновите страницу')
    update.retail(result.retail)
    return result.retail
  }
  const route=native?item.group+'-policy'+(item.group==='image'&&id!=='bytedance/seedream-4'?'?model='+encodeURIComponent(key):''):
    studio?'studio-policy':'catalog-access'
  const payload=native?{revision:native.revision,policy:{enabled,plans:next,retailRub:item.sell??'',
    ...(enabled&&!native.policy.supplierCapRub&&item.costRaw?{previewQuoteRub:providerRubLabel(item.costRaw)}:{})}}:
    {model:id,revision:studio?.revision??selection?.revision,enabled,plans:next}
  const response=await adminFetch('/admin/polza/'+route,{method:'PUT',signal,
    headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})
  if(response.status===409)throw Error('Данные изменились. Обновите каталог')
  if(!response.ok)throw Error('Сохранение отклонено ('+response.status+')')
  const result=await response.json()
  const confirmed=native?result.policy:result
  if(!result.revision||(native&&result.model!==key)||confirmed?.enabled!==enabled||
      !Array.isArray(confirmed.plans)||confirmed.plans.length!==next.length||!next.every(t=>confirmed.plans.includes(t)))
    throw Error('Изменения не подтверждены')
  if(native&&enabled&&(!samePrice(confirmed.retailRub,item.sell)||
    !samePrice(confirmed.supplierCapRub,native.policy.supplierCapRub||item.costRaw)))
    throw Error('Цена или предел закупки не подтверждены. Проверьте настройки')
  if(studio&&enabled&&(!samePrice(result.quote?.retail,studio.quote?.retail)||!samePrice(result.quote?.cost,studio.quote?.cost)))
    throw Error('Стоимость изменилась. Проверьте настройки')
  if(native){
    if(enabled && !result.runtimeState){
      // Image PUT only confirms persistence. A failed runtime probe must not replay the write.
      try {
        const check=await adminFetch('/admin/polza/'+route,{signal,cache:'no-store'})
        const current=check.ok?await check.json():null
        if(current?.model===key && current.revision===result.revision)result.runtimeState=current.runtimeState
      }catch{ /* Keep the saved receipt unconfirmed. */ }
    }
    update.native(id,result)
  }
  else if(studio)update.studio(id,result)
  else update.selection(id,result)
  return retail
}
