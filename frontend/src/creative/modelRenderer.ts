import {
  AmbientLight, Box3, BufferGeometry, Color, DirectionalLight, Group, LoadingManager, Mesh, MeshStandardMaterial,
  PerspectiveCamera, Scene, Texture, TorusKnotGeometry, Vector3, WebGLRenderer, type Material, type Object3D,
} from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js'
import { transformGlb, validateGlbForViewer, type Transform } from './modelTransform'
import { readModelBytes } from './modelDownload'

function example() {
  const geometry = new TorusKnotGeometry(1, .41, 640, 64, 2, 3)
  const { position, normal, uv } = geometry.attributes
  const p = new Vector3(), n = new Vector3()
  for (let i = 0; i < position.count; i++) {
    const angle = 2 * Math.PI * (uv.getX(i) * 80 + uv.getY(i) * 3)
    p.fromBufferAttribute(position, i).addScaledVector(n.fromBufferAttribute(normal, i), .012 * Math.cos(angle))
    position.setXYZ(i, p.x, p.y, p.z)
  }
  geometry.computeVertexNormals()
  const mesh = new Mesh(geometry, new MeshStandardMaterial({ color: 0xc3eb42, roughness: .34, metalness: .34 }))
  mesh.rotation.set(.28, -.45, -.7)
  return mesh
}

// Only the app's self-contained binary GLB format. No sidecar files or remote textures.
async function load(url: string, owner: string, signal: AbortSignal) {
  const response = await fetch(url, { signal: AbortSignal.any([signal, AbortSignal.timeout(12000)]), headers: { 'X-IZO-Studio-Owner': owner }, cache: 'no-store', mode: 'same-origin', redirect: 'error' })
  const max = 20 * 1024 * 1024
  const data = await readModelBytes(response, max, "glb")
  validateGlbForViewer(data)
  const manager = new LoadingManager()
  manager.setURLModifier(path => {
    if (!path.startsWith('blob:')) throw Error()
    return path
  })
  const gltf = await new GLTFLoader(manager).parseAsync(data, '')
  return { model: gltf.scene, source: data }
}

function release(root: Object3D) {
  const materials = new Set<Material>()
  const geometries = new Set<BufferGeometry>()
  root.traverse(node => {
    if (!(node instanceof Mesh)) return
    geometries.add(node.geometry)
    for (const material of [node.material].flat()) materials.add(material)
  })
  geometries.forEach(geometry => geometry.dispose())
  materials.forEach(material => {
    for (const value of Object.values(material)) {
      if (value instanceof Texture) { value.dispose(); value.source.data?.close?.() }
    }
    material.dispose()
  })
}

export async function createViewer(canvas: HTMLCanvasElement, url: string, owner: string, signal: AbortSignal) {
  const loaded = url ? await load(url, owner, signal) : null
  const model = loaded?.model ?? example()
  let renderer: WebGLRenderer | undefined
  let controls: OrbitControls | undefined
  let observer: ResizeObserver | undefined
  const dispose = () => {
    observer?.disconnect()
    controls?.dispose()
    release(model)
    renderer?.dispose()
    renderer?.forceContextLoss()
  }
  try {
    signal.throwIfAborted()
    const scene = new Scene()
    const bounds = new Box3().setFromObject(model)
    const size = bounds.getSize(new Vector3()).length()
    if (!Number.isFinite(size) || size <= 0) throw Error()
    const pivot = new Group(), centered = new Group(), adjustable = new Group()
    pivot.add(centered)
    centered.add(adjustable)
    adjustable.add(model)
    centered.position.copy(bounds.getCenter(new Vector3())).negate()
    pivot.scale.setScalar((url ? 3.1 : 4.65) / size)
    scene.add(pivot, new AmbientLight(0xe5edff, url ? 1.65 : .55))
    function light(color: number, power: number, x: number, y: number, z: number) {
      const lamp = new DirectionalLight(new Color(color), power)
      lamp.position.set(x, y, z)
      scene.add(lamp)
    }
    light(0xfffdec, 3.2, 3, 5, 3)
    light(0xe6ffac, 3, -4, 2, -2)
    light(0xb490ff, url ? 1 : 6, 1, -3, -1)

    const camera = new PerspectiveCamera(38, 1, .01, 100)
    camera.position.z = 4.65
    renderer = new WebGLRenderer({ canvas, antialias: true, alpha: true })
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
    const orbit = controls = new OrbitControls(camera, canvas)
    orbit.minDistance = 1.7
    orbit.maxDistance = 12
    orbit.enablePan = false
    const render = () => renderer?.render(scene, camera)
    orbit.addEventListener('change', render)
    const resize = () => {
      const w = canvas.clientWidth, h = canvas.clientHeight
      if (!w || !h) return
      camera.aspect = w / h
      camera.fov = 2 * Math.atan(Math.tan(Math.PI * 19 / 180) / Math.min(camera.aspect, 1)) * 180 / Math.PI
      camera.updateProjectionMatrix()
      renderer?.setSize(w, h, false)
      render()
    }
    observer = new ResizeObserver(resize)
    observer.observe(canvas)
    resize()
    return {
      dispose,
      transform(value: Transform) {
        if (!loaded) return
        adjustable.scale.setScalar(value.scale)
        adjustable.rotation.y = value.yaw * Math.PI / 180
        centered.position.set(0, 0, 0)
        // Fit the center independently of the object transform stored in the exported GLB.
        adjustable.updateMatrix()
        centered.position.copy(bounds.getCenter(new Vector3()).applyMatrix4(adjustable.matrix)).negate()
        render()
      },
      exportModel(value: Transform) {
        if (!loaded) throw Error()
        return transformGlb(loaded.source, value)
      },
      zoom(factor: number) { camera.position.multiplyScalar(factor); orbit.update() },
      rotate(angle: number) { camera.position.applyAxisAngle(camera.up, angle); orbit.update() },
      reset() { orbit.reset(); orbit.update(); render() },
      wireframe(value: boolean) {
        model.traverse(node => {
          if (node instanceof Mesh) for (const mat of [node.material].flat()) mat.wireframe = value
        })
        render()
      },
    }
  } catch (error) { dispose(); throw error }
}

export type Viewer = Awaited<ReturnType<typeof createViewer>>
