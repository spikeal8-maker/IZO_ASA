import { useEffect, useRef } from 'react'

// Layered ribbons illustrate the studio. The seek bar uses the actual media clock.
export default function AudioWave({ animate }: { animate: boolean }) {
  const ref = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    const canvas = ref.current!
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    const moving = animate && !matchMedia('(prefers-reduced-motion: reduce)').matches
    let frame = 0, last = -100, w = 0, h = 0
    function draw(t: number) {
      if (!ctx) return
      ctx.clearRect(0, 0, w, h)
      ctx.globalCompositeOperation = 'lighter'
      for (let layer = 0; layer < 2; layer++) {
        const color = ctx.createLinearGradient(0, 0, w, 0)
        const colors = layer ? ['#34401000','#a6ca2a','#d7fe45','#a3cc26','#5d771200']
          : ['#5741bd00','#7569de','#9352d0','#cd75ff','#6840ce00']
        colors.forEach((value,i) => color.addColorStop(i / 4, value))
        ctx.strokeStyle = color
        for (let i = 0; i < 54; i++) {
          const s = i / 53
          ctx.lineWidth = i % 9 ? .75 : 1.15
          ctx.globalAlpha = i % 9 ? .22 : .54
          ctx.beginPath()
          for (let j = 0; j <= 260; j++) {
            const x = j / 260, phase = x * Math.PI
            const k = layer ? 1 : -1
            const center = .21 * Math.sin(phase * 5 + t + k * 1.7)
            const spread = .57 * Math.sin(phase * 7 - s * 3.6 + k * 2 + t * .6)
              + .29 * Math.sin(phase * 11 + s * 3 - t * .8) + .36 * (s - .5)
            const y = .5 + .37 * Math.sin(phase) * (center + spread * k)
            ctx.lineTo(x * w, y * h)
          }
          ctx.stroke()
        }
      }
    }
    const resize = new ResizeObserver(() => {
      w = canvas.clientWidth
      h = canvas.clientHeight
      const ratio = Math.min(devicePixelRatio, 2)
      canvas.width = w * ratio
      canvas.height = h * ratio
      ctx.scale(ratio, ratio)
      draw(0)
    })
    resize.observe(canvas)
    function tick(time: number) {
      if (time - last > 50) { draw(time * .001); last = time }
      frame = requestAnimationFrame(tick)
    }
    if (moving) frame = requestAnimationFrame(tick)
    return () => { resize.disconnect(); cancelAnimationFrame(frame) }
  }, [animate])
  return <canvas aria-hidden="true" ref={ref} className="cr-wave"/>
}
