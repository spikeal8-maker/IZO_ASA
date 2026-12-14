import {useCallback,useState,useEffect,useRef} from 'react'

// Private Studio clips are served by a different owner-checked file route.
// Keep them out of the public feed and the legacy share/publish actions.
export function useStudioPreview(owner?:string|null){
  const [current,setCurrent]=useState<{owner:string;url:string;automatic:boolean}|null>(null)
  const choice=useRef(0)
  const show=useCallback((url:string,initial=false)=>{
    if(!initial)choice.current++
    if(owner)setCurrent(previous=>initial&&previous?.owner===owner&&!previous.automatic?previous:{owner,url,automatic:initial})
  },[owner])
  const preferNative=useCallback(()=>{
    if(owner)setCurrent(previous=>previous?.owner===owner&&!previous.automatic?previous:{owner,url:'',automatic:false})
  },[owner])
  const begin=useCallback(()=>{
    const generation=++choice.current
    return (url:string)=>{if(choice.current===generation)show(url)}
  },[show])
  // An explicit choice, including clearing the player, wins over late history.
  const clear=useCallback(()=>show(''),[show])
  return {url:current&&current.owner===owner?current.url:'',show,clear,begin,preferNative}
}

// Load native jobs independently from the models and gallery. Show prices
// immediately, but do not start a fresh purchase before recovery completes.
export function useNativeHistory(owner:string|null|undefined,read:(signal:AbortSignal)=>Promise<boolean>){
  const [state,setState]=useState<{owner?:string|null;ok:boolean}|null>(null)
  useEffect(()=>{
    const controller=new AbortController()
    const timeout=setTimeout(()=>{controller.abort();setState({owner,ok:false})},15000)
    void Promise.resolve().then(()=>read(controller.signal)).catch(()=>false).then(ok=>{
      if(!controller.signal.aborted)setState({owner,ok})
    }).finally(()=>clearTimeout(timeout))
    return ()=>{clearTimeout(timeout);controller.abort()}
  },[owner,read])
  if(!state||state.owner!==owner)return 'Проверяем предыдущие задания…'
  return state.ok?'':'Не удалось проверить предыдущие задания. Обновите страницу.'
}
