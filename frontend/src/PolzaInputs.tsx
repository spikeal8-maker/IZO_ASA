import { useRef, useEffect } from 'react'

const labels:Record<string,string>={videos:'Видео движения · MP4 до 10 с',images:'Исходный кадр',front_image_url:'Спереди',left_image_url:'Слева',back_image_url:'Сзади',recording:'Запись',audio1:'Первая дорожка',audio2:'Вторая дорожка'}

export default function PolzaInputs({fields,disabled,onChange}:{fields:string[];disabled:boolean;onChange:(name:string,value:string,error?:string)=>void}){
  const readers=useRef(new Map<string,FileReader>())
  useEffect(()=>{
    const active=readers.current
    return ()=>{active.forEach(reader=>reader.abort());active.clear()}
  },[])
  return <>{fields.map(field=>{
    const audio=['audio1','audio2','recording'].includes(field)
    return <label key={field}>{labels[field]||'Исходное изображение'}{audio?' · WAV 16 бит, моно, до минуты':''}
      <input type="file" disabled={disabled} accept={audio?'.wav':field==='videos'?'video/mp4':'image/png,image/jpeg,image/webp'} onChange={event=>{
        readers.current.get(field)?.abort()
        const file=event.target.files?.[0]
        onChange(field,'')
        if(!file)return
        if(file.size>3150000)return onChange(field,'','Один файл может занимать до 3 МБ.')
        const reader=new FileReader()
        readers.current.set(field,reader)
        reader.onload=()=>onChange(field,String(reader.result))
        reader.onerror=()=>onChange(field,'','Не удалось прочитать файл.')
        reader.readAsDataURL(file)
      }}/>
    </label>
  })}</>
}
