import type { GenerationContract } from '../runtimeContracts'

export function exactStudioResult<T extends { id?: string; resultImageId?: string }>(
  items: readonly T[], resultId: string | undefined,
): T | undefined {
  return resultId ? items.find(item => item.id === resultId || item.resultImageId === resultId) : undefined
}

/** One in-flight status request, stopped on replacement/unmount or a terminal result. */
export function pollStudioImageJob(
  jobId: string,
  read: (signal: AbortSignal) => Promise<GenerationContract | null>,
  apply: (next: GenerationContract, signal: AbortSignal) => Promise<boolean>,
  intervalMs = 900,
): () => void {
  const controller = new AbortController()
  let timer: ReturnType<typeof setTimeout>
  async function tick() {
    let keep = true
    try {
      const current = await read(controller.signal)
      if (!controller.signal.aborted && current?.id === jobId) keep = await apply(current, controller.signal)
    } catch { /* an interrupted read cannot send a new generation */ }
    if (keep && !controller.signal.aborted) timer = setTimeout(tick, intervalMs)
  }
  timer = setTimeout(tick, intervalMs)
  return () => { controller.abort(); clearTimeout(timer) }
}

export function studioJobPollError(status: number): string | undefined {
  if (status === 404 || status === 410) return 'Задача не найдена. Проверьте историю перед новым запуском.'
  if (status === 401 || status === 403) return 'Доступ к задаче потерян. Войдите снова и проверьте историю.'
}

export function boundedStudioRead<T>(parent: AbortSignal, read: (signal: AbortSignal) => Promise<T>,
                                     fallback: T, ms = 3500): Promise<T> {
  if (parent.aborted) return Promise.resolve(fallback)
  return new Promise(resolve => {
    const controller = new AbortController()
    const stop = () => { controller.abort(); finish(fallback) }
    const timer = setTimeout(stop, ms)
    function finish(value: T) {
      clearTimeout(timer)
      parent.removeEventListener('abort', stop)
      resolve(value)
    }
    parent.addEventListener('abort', stop, { once: true })
    void Promise.resolve().then(() => controller.signal.aborted ? fallback : read(controller.signal)).then(finish, stop)
  })
}
