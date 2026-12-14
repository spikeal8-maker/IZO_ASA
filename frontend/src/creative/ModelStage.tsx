import { useEffect, useRef, useState } from 'react'
import { Axis3D, Box, Grid3X3, Minus, Plus, RotateCcw } from 'lucide-react'
import type { Viewer } from './modelRenderer'

function ViewerPane({ url, owner }: { url: string; owner: string }) {
  const ref = useRef<HTMLCanvasElement>(null)
  const viewer = useRef<Viewer | null>(null)
  const [lines, setLines] = useState(false)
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
  }, [url, owner])

  return <>
    <canvas className="cr-canvas" ref={ref} aria-label="Трёхмерная модель" tabIndex={0} onKeyDown={e => {
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
        e.preventDefault()
        viewer.current?.rotate(e.key === 'ArrowLeft' ? -.2 : .2)
      }
    }}/>
    {message ? <span className="cr-loading" role="status"><Box/>{message}</span> : <>
      <Axis3D className="cr-axis" aria-hidden="true"/>
      <div className="cr-tools">
        <button aria-label="Показать сетку" title="Показать сетку" aria-pressed={lines}
          onClick={() => { viewer.current?.wireframe(!lines); setLines(!lines) }}><Grid3X3/></button>
        <button aria-label="Приблизить" title="Приблизить" onClick={() => viewer.current?.zoom(.8)}><Plus/></button>
        <button aria-label="Отдалить" title="Отдалить" onClick={() => viewer.current?.zoom(1.25)}><Minus/></button>
        <button aria-label="Сбросить вид" title="Сбросить вид" onClick={() => viewer.current?.reset()}><RotateCcw/></button>
      </div>
    </>}
  </>
}

export default function ModelStage({ url, owner }: { url: string; owner: string }) {
  return <ViewerPane key={url} url={url} owner={owner}/>
}
