import { useEffect, useRef, useState } from 'react'
import * as THREE from 'three'
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'

/**
 * A library file in 3D, from the same preview GLB the headset viewer loads
 * (/api/headset/models/lib-N/glb -- made on first view, simplified when the model is huge).
 * Drag to turn it, scroll to zoom. The GLB is metres Y-up, so the camera just frames its box.
 */
export default function ModelPreview({ modelId }) {
  const el = useRef(null)
  const [state, setState] = useState({ loading: true, error: null, note: null })

  useEffect(() => {
    const host = el.current
    if (!host) return undefined
    setState({ loading: true, error: null, note: null })
    const renderer = new THREE.WebGLRenderer({ antialias: true })
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2))
    renderer.setClearColor(0x070b10)
    host.appendChild(renderer.domElement)

    const scene = new THREE.Scene()
    scene.add(new THREE.HemisphereLight(0xdfefff, 0x1a2230, 1.6))
    const sun = new THREE.DirectionalLight(0xffffff, 1.6)
    sun.position.set(0.4, 0.9, 0.5)
    scene.add(sun)
    const camera = new THREE.PerspectiveCamera(35, 1, 0.0005, 50)
    const controls = new OrbitControls(camera, renderer.domElement)
    controls.enableDamping = true
    controls.dampingFactor = 0.12

    const resize = () => {
      const w = host.clientWidth || 1
      const h = host.clientHeight || 1
      renderer.setSize(w, h)
      camera.aspect = w / h
      camera.updateProjectionMatrix()
    }
    const obs = new ResizeObserver(resize)
    obs.observe(host)
    resize()

    let raf = 0
    let alive = true
    const tick = () => {
      if (!alive) return
      controls.update()
      renderer.render(scene, camera)
      raf = requestAnimationFrame(tick)
    }
    tick()

    let root = null
    const url = `/api/headset/models/${encodeURIComponent(modelId)}/glb`
    fetch(url, { credentials: 'same-origin' })
      .then(async (res) => {
        if (!res.ok) {
          const body = await res.json().catch(() => ({}))
          throw new Error(body.detail || `couldn't load the preview (${res.status})`)
        }
        const note = res.headers.get('X-Model-Note')
        const buf = await res.arrayBuffer()
        return new Promise((resolve, reject) => {
          new GLTFLoader().parse(buf, '', (gltf) => resolve({ gltf, note }), reject)
        })
      })
      .then(({ gltf, note }) => {
        if (!alive) return
        root = gltf.scene
        scene.add(root)
        const box = new THREE.Box3().setFromObject(root)
        const size = box.getSize(new THREE.Vector3())
        const centre = box.getCenter(new THREE.Vector3())
        const r = Math.max(size.x, size.y, size.z) || 0.05
        controls.target.copy(centre)
        camera.position.set(centre.x + r * 1.3, centre.y + r * 1.0, centre.z + r * 1.6)
        camera.near = r / 200
        camera.far = r * 50
        camera.updateProjectionMatrix()
        setState({ loading: false, error: null, note })
      })
      .catch((e) => { if (alive) setState({ loading: false, error: e.message, note: null }) })

    return () => {
      alive = false
      cancelAnimationFrame(raf)
      obs.disconnect()
      controls.dispose()
      root?.traverse((o) => { o.geometry?.dispose(); o.material?.dispose?.() })
      renderer.dispose()
      host.removeChild(renderer.domElement)
    }
  }, [modelId])

  return (
    <div className="dl-model">
      <div className="dl-model-view" ref={el} />
      {state.loading && <div className="dl-model-msg">Loading preview…</div>}
      {state.error && <div className="dl-model-msg is-error">{state.error}</div>}
      {state.note && <div className="dl-inspector-hint">{state.note}</div>}
    </div>
  )
}
