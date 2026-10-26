import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js'
import { reportClientError } from '../../clientLog'

/**
 * The web bench's 3D view: the studio's meshes on a 1:1 millimetre bench.
 *
 * The meshes are the same GLBs the headset loads (core/studio.py _write_mesh): metres, Y-up, already
 * in bench position -- so studio (x, y, z) mm is three (x, z, -y) / 1000 here. Imperative on purpose:
 * React owns the panels, this owns the canvas, and they talk through a handful of callbacks.
 *
 * Mouse: left-drag empty space orbits, right-drag pans, wheel zooms. Click a body to select it
 * (shift-click adds), and drag a selected body to slide it across the bench -- the move is sent as one
 * op when you let go, snapped to 1 mm (5 mm with alt held).
 */

const STYLE = {
  ghost: { color: 0x5fd4f0, opacity: 0.28 },
  hole: { color: 0xff6a5a, opacity: 0.35 },
}
const SELECT_EMISSIVE = 0x2a6fb0

export function studioToThree([x, y, z]) {
  return new THREE.Vector3(x / 1000, z / 1000, -y / 1000)
}

export default class StudioViewport {
  constructor(el, { onPick, onMove }) {
    this.el = el
    this.onPick = onPick
    this.onMove = onMove
    this.entries = new Map()     // mesh id -> { url, group, parts, role }
    this.selectedParts = new Set()
    this.loader = new GLTFLoader()
    this.cache = new Map()       // url -> Promise<geometry[]>
    this.bench = [600, 400]

    const r = (this.renderer = new THREE.WebGLRenderer({ antialias: true }))
    r.setPixelRatio(Math.min(window.devicePixelRatio, 2))
    r.setClearColor(0x070b10)
    el.appendChild(r.domElement)
    // The browser can take the GPU context away (driver reset, GPU memory pressure,
    // another tab's WebGL). Left alone that is a dead black canvas; preventDefault asks
    // for it back, three re-uploads everything on restore, and onContext lets the page
    // say what's happening and offer a rebuild if it never comes back.
    this._lost = (e) => {
      e.preventDefault()
      reportClientError('webgl', 'WebGL context lost', 'studio viewport')
      this.onContext?.(true)
    }
    this._restored = () => this.onContext?.(false)
    r.domElement.addEventListener('webglcontextlost', this._lost)
    r.domElement.addEventListener('webglcontextrestored', this._restored)

    this.scene = new THREE.Scene()
    this.camera = new THREE.PerspectiveCamera(35, 1, 0.002, 20)
    this.camera.position.set(0.32, 0.36, 0.5)
    this.controls = new OrbitControls(this.camera, r.domElement)
    this.controls.target.set(0, 0.02, 0)
    this.controls.enableDamping = true
    this.controls.dampingFactor = 0.12
    this.controls.screenSpacePanning = true

    this.scene.add(new THREE.HemisphereLight(0xdfefff, 0x1a2230, 1.6))
    const sun = new THREE.DirectionalLight(0xffffff, 1.6)
    sun.position.set(0.4, 0.9, 0.5)
    this.scene.add(sun)
    const fill = new THREE.DirectionalLight(0x9fc4ff, 0.6)
    fill.position.set(-0.6, 0.3, -0.4)
    this.scene.add(fill)

    this.benchGroup = new THREE.Group()
    this.scene.add(this.benchGroup)
    this.bodies = new THREE.Group()
    this.scene.add(this.bodies)
    this.drawBench()

    this.ray = new THREE.Raycaster()
    this.drag = null
    this._down = this._down.bind(this)
    this._moveEv = this._moveEv.bind(this)
    this._up = this._up.bind(this)
    r.domElement.addEventListener('pointerdown', this._down)
    window.addEventListener('pointermove', this._moveEv)
    window.addEventListener('pointerup', this._up)

    this.resizeObs = new ResizeObserver(() => this.resize())
    this.resizeObs.observe(el)
    this.resize()
    this.running = true
    const tick = () => {
      if (!this.running) return
      this.controls.update()
      r.render(this.scene, this.camera)
      this.raf = requestAnimationFrame(tick)
    }
    tick()
  }

  dispose() {
    this.running = false
    cancelAnimationFrame(this.raf)
    this.resizeObs.disconnect()
    window.removeEventListener('pointermove', this._moveEv)
    window.removeEventListener('pointerup', this._up)
    this.controls.dispose()
    this.renderer.domElement.removeEventListener('webglcontextlost', this._lost)
    this.renderer.domElement.removeEventListener('webglcontextrestored', this._restored)
    this.renderer.dispose()
    this.renderer.domElement.remove()
  }

  resize() {
    const w = this.el.clientWidth || 1
    const h = this.el.clientHeight || 1
    this.renderer.setSize(w, h)
    this.camera.aspect = w / h
    this.camera.updateProjectionMatrix()
  }

  // --- the bench -------------------------------------------------------------------------------

  drawBench() {
    this.benchGroup.clear()
    const [w, d] = this.bench.map((v) => v / 1000)
    const plane = new THREE.Mesh(
      new THREE.PlaneGeometry(w, d),
      new THREE.MeshStandardMaterial({ color: 0x0d1621, roughness: 0.95, metalness: 0 }),
    )
    plane.rotation.x = -Math.PI / 2
    plane.position.y = -0.0002
    plane.userData.bench = true
    this.benchGroup.add(plane)
    this.benchPlane = plane

    const lines = (step, color, opacity) => {
      const pts = []
      for (let x = -Math.floor(w / 2 / step) * step; x <= w / 2 + 1e-6; x += step) pts.push(x, 0, -d / 2, x, 0, d / 2)
      for (let z = -Math.floor(d / 2 / step) * step; z <= d / 2 + 1e-6; z += step) pts.push(-w / 2, 0, z, w / 2, 0, z)
      const g = new THREE.BufferGeometry()
      g.setAttribute('position', new THREE.Float32BufferAttribute(pts, 3))
      return new THREE.LineSegments(g, new THREE.LineBasicMaterial({ color, transparent: true, opacity }))
    }
    this.benchGroup.add(lines(0.01, 0x5980a6, 0.16))
    this.benchGroup.add(lines(0.05, 0x94bce3, 0.38))
    const edge = new THREE.LineSegments(
      new THREE.EdgesGeometry(new THREE.BoxGeometry(w, 0, d)),
      new THREE.LineBasicMaterial({ color: 0xb5d9fd, transparent: true, opacity: 0.7 }),
    )
    this.benchGroup.add(edge)
    // Axis hints at the front-left corner: red = +X (width), green = +Y (depth, away from you).
    const axis = (dir, color) => {
      const a = new THREE.ArrowHelper(dir, new THREE.Vector3(-w / 2, 0.0005, d / 2), 0.04, color, 0.008, 0.005)
      this.benchGroup.add(a)
    }
    axis(new THREE.Vector3(1, 0, 0), 0xff6b6b)
    axis(new THREE.Vector3(0, 0, -1), 0x6bdc7b)
    axis(new THREE.Vector3(0, 1, 0), 0x6ba8ff)
  }

  // --- the design ------------------------------------------------------------------------------

  async setState(st) {
    if (st.bench) {
      const b = [st.bench.w_mm, st.bench.d_mm]
      if (b[0] !== this.bench[0] || b[1] !== this.bench[1]) {
        this.bench = b
        this.drawBench()
      }
    }
    const seen = new Set()
    const jobs = (st.meshes || []).map(async (m) => {
      seen.add(m.id)
      const prev = this.entries.get(m.id)
      if (prev && prev.url === m.url) {
        prev.parts = m.parts
        return
      }
      const geoms = await this._load(m.url)
      if (this.entries.get(m.id) !== prev) return       // a newer state got here first
      if (prev) this.bodies.remove(prev.group)
      const group = this._build(m, geoms)
      this.bodies.add(group)
      this.entries.set(m.id, { url: m.url, group, parts: m.parts, role: m.role })
    })
    await Promise.all(jobs)
    for (const [id, e] of this.entries) {
      if (!seen.has(id)) {
        this.bodies.remove(e.group)
        this.entries.delete(id)
      }
    }
    this.setSelection(st.selection || [])
  }

  _load(url) {
    if (!this.cache.has(url)) {
      this.cache.set(url, new Promise((resolve, reject) => {
        this.loader.load(url, (gltf) => {
          const geoms = []
          gltf.scene.updateMatrixWorld(true)
          gltf.scene.traverse((o) => {
            if (o.isMesh) geoms.push(o.geometry.clone().applyMatrix4(o.matrixWorld))
          })
          resolve(geoms)
        }, undefined, reject)
      }).catch(() => []))
    }
    return this.cache.get(url)
  }

  _build(m, geoms) {
    const group = new THREE.Group()
    group.userData.meshId = m.id
    const style = STYLE[m.role]
    const color = style ? style.color : new THREE.Color(...(m.color || [0.7, 0.7, 0.75]))
    for (const g of geoms) {
      const mat = new THREE.MeshStandardMaterial({
        color, roughness: 0.55, metalness: 0.05, flatShading: true,
        transparent: !!style, opacity: style ? style.opacity : 1, depthWrite: !style,
        side: style ? THREE.DoubleSide : THREE.FrontSide,
      })
      const mesh = new THREE.Mesh(g, mat)
      mesh.userData.meshId = m.id
      group.add(mesh)
      const edges = new THREE.LineSegments(
        new THREE.EdgesGeometry(g, 28),
        new THREE.LineBasicMaterial({ color: style ? style.color : 0x0a0f14, transparent: true, opacity: style ? 0.6 : 0.45 }),
      )
      edges.raycast = () => {}
      group.add(edges)
    }
    return group
  }

  setSelection(partIds) {
    this.selectedParts = new Set(partIds)
    for (const e of this.entries.values()) {
      const on = e.parts.some((p) => this.selectedParts.has(p))
      e.selected = on
      e.group.traverse((o) => {
        if (o.isMesh) o.material.emissive?.setHex(on ? SELECT_EMISSIVE : 0x000000)
        if (o.isLineSegments) o.material.color.setHex(on ? 0x8fdcff : (STYLE[e.role]?.color ?? 0x0a0f14))
      })
    }
  }

  // --- camera ------------------------------------------------------------------------------------

  /** Frame the design (or the bench when it's empty) from a named view: iso, top, front, right. */
  view(name = 'iso') {
    const box = new THREE.Box3()
    for (const e of this.entries.values()) if (e.role !== 'hole') box.expandByObject(e.group)
    if (box.isEmpty()) box.setFromObject(this.benchPlane)
    const c = box.getCenter(new THREE.Vector3())
    const size = box.getSize(new THREE.Vector3()).length() || 0.2
    const dist = Math.max(size, 0.08) * 2.6
    const dirs = {
      iso: new THREE.Vector3(0.6, 0.65, 0.9), top: new THREE.Vector3(0, 1, 0.0001),
      front: new THREE.Vector3(0, 0.05, 1), right: new THREE.Vector3(1, 0.05, 0),
    }
    const dir = (dirs[name] || dirs.iso).clone().normalize()
    this.controls.target.copy(c)
    this.camera.position.copy(c).addScaledVector(dir, dist)
    this.camera.updateProjectionMatrix()
  }

  // --- picking and dragging ------------------------------------------------------------------------

  _ndc(ev) {
    const r = this.renderer.domElement.getBoundingClientRect()
    return new THREE.Vector2(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1)
  }

  _hit(ev) {
    this.ray.setFromCamera(this._ndc(ev), this.camera)
    const hits = this.ray.intersectObjects(this.bodies.children, true)
    // The nearest thing wins -- holes included, they're what he most often wants to grab -- except the
    // see-through reference parts (a servo, a phone), which give way to anything behind them.
    const real = hits.find((h) => this.entries.get(h.object.userData.meshId)?.role !== 'ghost')
    return real || hits[0] || null
  }

  _down(ev) {
    if (ev.button !== 0) return
    const hit = this._hit(ev)
    this.downAt = { x: ev.clientX, y: ev.clientY, hit, shift: ev.shiftKey }
    const entry = hit && this.entries.get(hit.object.userData.meshId)
    if (entry && entry.selected && !ev.shiftKey) {
      // Drag on the horizontal plane through the grab point.
      this.controls.enabled = false
      const plane = new THREE.Plane(new THREE.Vector3(0, 1, 0), -hit.point.y)
      const groups = [...this.entries.values()].filter((e) => e.selected).map((e) => e.group)
      this.drag = { plane, start: hit.point.clone(), groups, delta: new THREE.Vector3(), alt: ev.altKey }
    }
  }

  _moveEv(ev) {
    if (!this.drag) return
    this.ray.setFromCamera(this._ndc(ev), this.camera)
    const p = new THREE.Vector3()
    if (!this.ray.ray.intersectPlane(this.drag.plane, p)) return
    const step = (ev.altKey ? 5 : 1) / 1000
    const d = p.sub(this.drag.start)
    d.set(Math.round(d.x / step) * step, 0, Math.round(d.z / step) * step)
    this.drag.delta.copy(d)
    for (const g of this.drag.groups) g.position.copy(d)
    this.onDragging?.([d.x * 1000, -d.z * 1000])
  }

  _up(ev) {
    const down = this.downAt
    this.downAt = null
    if (this.drag) {
      const { delta, groups } = this.drag
      this.drag = null
      this.controls.enabled = true
      this.onDragging?.(null)
      if (delta.lengthSq() > 1e-12) {
        const by = [Math.round(delta.x * 1000 * 10) / 10, Math.round(-delta.z * 1000 * 10) / 10, 0]
        // Leave them where they were dropped until the new meshes arrive (positions are baked in).
        Promise.resolve(this.onMove(by)).finally(() => groups.forEach((g) => g.position.set(0, 0, 0)))
        return
      }
    }
    if (!down || ev.button !== 0) return
    if (Math.hypot(ev.clientX - down.x, ev.clientY - down.y) > 4) return     // that was an orbit
    const entry = down.hit && this.entries.get(down.hit.object.userData.meshId)
    this.onPick(entry ? entry.parts : null, down.shift)
  }
}
