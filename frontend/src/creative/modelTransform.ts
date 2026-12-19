const GLB = 0x46546c67, JSON_CHUNK = 0x4e4f534a, BIN_CHUNK = 0x004e4942
const MAX_BYTES = 20 * 1024 * 1024
export type Transform = { scale: number; yaw: number }

function parseSelfContainedGlb(input: ArrayBuffer, forExport: boolean) {
  if (!(input instanceof ArrayBuffer)) throw Error('Invalid GLB')
  const view = new DataView(input), n = input.byteLength
  if (n < 32 || n > MAX_BYTES || view.getUint32(0, true) !== GLB || view.getUint32(4, true) !== 2
    || view.getUint32(8, true) !== n || view.getUint32(16, true) !== JSON_CHUNK) throw Error('Invalid GLB')
  const size = view.getUint32(12, true), tail = 20 + size
  if (size % 4 || tail + 8 > n || view.getUint32(tail + 4, true) !== BIN_CHUNK
    || view.getUint32(tail, true) % 4 || tail + 8 + view.getUint32(tail, true) !== n) throw Error('Invalid GLB chunks')
  const doc = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(new Uint8Array(input, 20, size)))
  const selected = doc.scenes?.[doc.scene ?? 0], roots = selected?.nodes, nodes = doc.nodes
  if (!Array.isArray(nodes) || nodes.length > 4096 || (forExport && nodes.length === 4096) || !Array.isArray(roots) || !roots.length
    || !roots.every(i => Number.isInteger(i) && i >= 0 && i < nodes.length)
    || new Set(roots).size !== roots.length || doc.buffers?.length !== 1 || !Array.isArray(doc.meshes) || !doc.meshes.length
    || [...doc.buffers, ...(doc.images || [])].some(item => 'uri' in item)) throw Error('Invalid GLB scene')
  const parents = new Int32Array(nodes.length).fill(-1)
  for (const [index, node] of nodes.entries()) {
    if (!node || typeof node !== 'object' || Array.isArray(node)
      || (node.children !== undefined && !Array.isArray(node.children))) throw Error('Invalid GLB scene node')
    for (const child of node.children ?? []) {
      if (!Number.isInteger(child) || child < 0 || child >= nodes.length || parents[child] !== -1)
        throw Error('Invalid GLB scene child')
      parents[child] = index
    }
  }
  const pending = nodes.map((_, i) => i).filter(i => parents[i] === -1).map(i => ({ i, depth: 1 }))
  let visited = 0
  while (pending.length) {
    visited++
    const { i, depth } = pending.pop()!
    if (depth > 128) throw Error('Invalid GLB scene depth')
    for (const child of nodes[i].children ?? []) pending.push({ i: child, depth: depth + 1 })
  }
  if (visited !== nodes.length) throw Error('Invalid GLB scene cycle')
  const rootSet = new Set(roots)
  if (!Array.isArray(doc.scenes) || !Number.isInteger(doc.scene ?? 0)) throw Error('Invalid GLB scene index')
  for (const scene of doc.scenes) {
    if (!scene || typeof scene !== 'object' || Array.isArray(scene)
      || (scene.nodes !== undefined && !Array.isArray(scene.nodes))) throw Error('Invalid GLB scene roots')
    for (const id of scene.nodes ?? []) {
      if (!Number.isInteger(id) || id < 0 || id >= nodes.length || parents[id] !== -1)
        throw Error('Invalid GLB scene root')
      if (forExport && scene !== selected && rootSet.has(id)) throw Error('Invalid GLB scene: selected root is shared')
    }
  }
  const sceneNodes = roots.map(i => ({ i, depth: 1 }))
  let hasSurface = false
  while (sceneNodes.length) {
    const { i, depth } = sceneNodes.pop()!
    if (forExport && depth >= 128) throw Error('Invalid GLB scene depth for copy')
    const node = nodes[i]
    if (node.mesh !== undefined) {
      const mesh = Number.isInteger(node.mesh) && node.mesh >= 0 ? doc.meshes[node.mesh] : undefined
      if (!Array.isArray(mesh?.primitives) || !mesh.primitives.length)
        throw Error('Invalid GLB selected mesh')
      hasSurface = true
    }
    for (const child of node.children ?? []) sceneNodes.push({ i: child, depth: depth + 1 })
  }
  if (!hasSurface) throw Error('GLB selected scene has no mesh')
  const binLength = view.getUint32(tail, true)
  const declared = doc.buffers[0].byteLength
  if (!Number.isSafeInteger(declared) || declared < 1 || declared > binLength || binLength - declared > 3)
    throw Error('Invalid GLB binary buffer')
  if (new Uint8Array(input, tail + 8 + declared, binLength - declared).some(value => value !== 0))
    throw Error('Invalid GLB binary padding')
  if (doc.bufferViews !== undefined && (!Array.isArray(doc.bufferViews) || doc.bufferViews.some((item: { buffer?: number; byteOffset?: number; byteLength?: number } | null) => {
    const start = item?.byteOffset ?? 0, length = item?.byteLength
    return item?.buffer !== 0 || !Number.isSafeInteger(start) || start < 0
      || typeof length !== 'number' || !Number.isSafeInteger(length) || length < 1 || length > declared - start
  }))) throw Error('Invalid GLB binary view')
  let accessorElements = 0
  if (doc.accessors !== undefined && (!Array.isArray(doc.accessors) || doc.accessors.some((item: { count?: number } | null) => {
    const count = item?.count
    return typeof count !== 'number' || !Number.isSafeInteger(count) || count < 1 || count > 6000000 || (accessorElements += count) > 12000000
  }))) throw Error('Invalid GLB accessor count')
  return { doc, selected, roots, nodes, n, tail }
}
export function validateGlbForViewer(input: ArrayBuffer): void {
  parseSelfContainedGlb(input, false)
}
export function transformGlb(input: ArrayBuffer, { scale, yaw }: Transform) {
  if (!Number.isFinite(scale) || scale < 0.1 || scale > 4
    || !Number.isFinite(yaw) || Math.abs(yaw) > 180) throw Error('Invalid model or transform')
  const { doc, selected, roots, nodes, n, tail } = parseSelfContainedGlb(input, true)
  const half = yaw * Math.PI / 360
  selected.nodes = [nodes.length]
  nodes.push({ name: 'IZO model transform', children: roots, scale: [scale, scale, scale],
    rotation: [0, Math.sin(half), 0, Math.cos(half)] })
  const json = new TextEncoder().encode(JSON.stringify(doc)), padded = Math.ceil(json.length / 4) * 4
  const length = 20 + padded + n - tail
  if (length > MAX_BYTES) throw Error('GLB exceeds 20 MiB')
  const out = new ArrayBuffer(length), header = new DataView(out), bytes = new Uint8Array(out)
  for (const [offset, value] of [[0, GLB], [4, 2], [8, length], [12, padded], [16, JSON_CHUNK]]) header.setUint32(offset, value, true)
  bytes.fill(0x20, 20, 20 + padded)
  bytes.set(json, 20)
  bytes.set(new Uint8Array(input, tail), 20 + padded)
  return out
}
