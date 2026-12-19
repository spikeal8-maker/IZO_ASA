import { useEffect, useRef, useState } from 'react'
import { Axis3D, Box, Grid3X3, Minus, Plus, RotateCcw } from 'lucide-react'
import type { Viewer } from './modelRenderer'

function ViewerPane({ url, owner }: { url: string; owner: string }) {
  const ref = useRef<HTMLCanvasElement>(null)
  const viewer = useRef<Viewer | null>(null)
  const [lines, setLines] = useState(false), [attempt, setAttempt] = useState(0)
  const [scale, setScale] = useState('100')
  const [yaw, setYaw] = useState('0')
  const [exportError, setExportError] = useState(false)
  const scaleValue = Number(scale), yawValue = Number(yaw)
  const valid = scale.trim() !== '' && yaw.trim() !== '' && Number.isFinite(scaleValue)
    && scaleValue >= 10 && scaleValue <= 400 && Number.isFinite(yawValue) && Math.abs(yawValue) <= 180
  const [message, setMessage] = useState('Открываем 3D…')
  useEffect(() => {
    const controller = new AbortController()
    async function open() {
      try {
        const { createViewer } = await import('./modelRenderer')
        if (controller.signal.aborted || !ref.current) return
        const instance = await createViewer(ref.current, url, owner, controller.signal)
        if (controller.signal.aborted) { instance.dispose(); return }
        viewer.current = instance
        setMessage('')
      } catch {
        if (!controller.signal.aborted) setMessage(url ? 'Не удалось открыть модель. Скачайте GLB для просмотра.' : 'Для 3D-просмотра нужен WebGL 2.')
      }
    }
    void open()
    return () => { controller.abort(); viewer.current?.dispose(); viewer.current = null }
  }, [url, owner, attempt])

  useEffect(() => {
    if (url && !message && valid) viewer.current?.transform({ scale: scaleValue / 100, yaw: yawValue })
  }, [url, message, valid, scaleValue, yawValue])
  function download() {
    if (!url || !viewer.current || !valid) return
    try {
      const file = viewer.current.exportModel({ scale: scaleValue / 100, yaw: yawValue })
      const href = URL.createObjectURL(new Blob([file], { type: 'model/gltf-binary' }))
      const link = document.createElement('a')
      link.href = href
      link.download = 'izo-model-edited.glb'
      link.click()
      window.setTimeout(() => URL.revokeObjectURL(href), 1000)
      setExportError(false)
    } catch { setExportError(true) }
  }

  return <>
    <canvas className="cr-canvas" ref={ref} aria-label="Трёхмерная модель" tabIndex={0} onKeyDown={e => {
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
        e.preventDefault()
        viewer.current?.rotate(e.key === 'ArrowLeft' ? -.2 : .2)
      }
    }}/>
    {message ? <div className="cr-loading"><span role="status"><Box/>{message}</span>{url && message!=='Открываем 3D…' &&
      <button type="button" onClick={()=>{setMessage('Открываем 3D…');setAttempt(x=>x+1)}}>Повторить загрузку</button>}</div> : <>
      <Axis3D className="cr-axis" aria-hidden="true"/>
      <div className="cr-tools">
        <button aria-label="Показать сетку" title="Показать сетку" aria-pressed={lines}
          onClick={() => { viewer.current?.wireframe(!lines); setLines(!lines) }}><Grid3X3/></button>
        <button aria-label="Приблизить" title="Приблизить" onClick={() => viewer.current?.zoom(.8)}><Plus/></button>
        <button aria-label="Отдалить" title="Отдалить" onClick={() => viewer.current?.zoom(1.25)}><Minus/></button>
        <button aria-label="Сбросить вид" title="Сбросить вид" onClick={() => viewer.current?.reset()}><RotateCcw/></button>
      </div>
      {url && <details className="cr-model-edit"><summary>Настроить модель</summary>
        <label>Масштаб, %<input type="number" min="10" max="400" value={scale}
          onChange={e => { setScale(e.target.value); setExportError(false) }}/></label>
        <label>Поворот, °<input type="number" min="-180" max="180" value={yaw}
          onChange={e => { setYaw(e.target.value); setExportError(false) }}/></label>
        <button type="button" disabled={!valid} onClick={download}>Скачать копию GLB</button>
        {!valid && <span role="status">Масштаб от 10 до 400%, поворот от −180 до 180°.</span>}
        {exportError && <span role="alert">Не удалось сохранить копию. Исходная модель не изменилась.</span>}
      </details>}
    </>}
  </>
}

export default function ModelStage({ url, owner }: { url: string; owner: string }) {
  return <ViewerPane key={owner + ':' + url} url={url} owner={owner}/>
}
