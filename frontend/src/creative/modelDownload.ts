// Limit decoded GLB bytes even when the response omits Content-Length.
export async function readModelBytes(response: Response, max = 20 * 1024 * 1024, format?: "glb"): Promise<ArrayBuffer> {
  const size = response.headers.get('content-length')
  const body = response.body
  if (!response.ok || !body || !Number.isSafeInteger(max) || max < 1
      || (size !== null && (!/^\d+$/.test(size) || Number(size) > max))) {
    if (body) void body.cancel().catch(() => {})
    throw new Error('Invalid model download')
  }
  const reader = body.getReader()
  const chunks: Uint8Array[] = []
  let length = 0
  const prefix = new Uint8Array(12)
  let glb: Uint8Array<ArrayBuffer> | undefined
  function fail(message: string): never {
    void reader.cancel().catch(() => {})
    throw new Error(message)
  }
  try {
    for (;;) {
      const {done,value} = await reader.read()
      if (done) break
      if (value.byteLength === 0) continue
      if (value.byteLength > max - length) fail('Model exceeds download limit')
      if (format==='glb') {
        if (!glb) {
          prefix.set(value.subarray(0,12-length), length)
          if (length+value.byteLength>=12) {
            const header=new DataView(prefix.buffer), declared=header.getUint32(8,true)
            if (header.getUint32(0,true)!==0x46546c67 || header.getUint32(4,true)!==2 || declared<32 || declared>max)
              fail('Invalid GLB header')
            if (size!==null && !response.headers.get('content-encoding') && Number(size)!==declared)
              fail('GLB length disagrees with HTTP length')
            if (value.byteLength>declared-length) fail('Model exceeds declared GLB length')
            glb=new Uint8Array(declared)
            glb.set(prefix)
          }
        }
        if (glb) {
          if (value.byteLength>glb.length-length) fail('Model exceeds declared GLB length')
          glb.set(value,length)
        }
      } else chunks.push(value)
      length += value.byteLength
    }
  } finally { reader.releaseLock() }
  if (format==="glb") {
    if (!glb || glb.length!==length) throw new Error("Incomplete GLB download")
    return glb.buffer
  }
  const result = new Uint8Array(length)
  let offset = 0
  for (const chunk of chunks) { result.set(chunk, offset); offset += chunk.byteLength }
  return result.buffer
}
