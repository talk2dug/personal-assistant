import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api'
import './mockups.css'

/**
 * Room mockups of his metal art (core/mockups.py) -- print-station's wall-art mockup tool, rebuilt.
 * Pick a piece and one of the rooms Jarvis has, split it into rows x columns of a real metal size,
 * then move / resize / rotate it, or drag a corner to match the wall's perspective. The piece is
 * drawn from its four corners (CSS matrix3d) and the server renders from the same four corners,
 * so the saved mockup is what's on screen. Every save teaches Jarvis how he places a piece.
 */

const PX_PER_IN = 10 // the flat piece's size in the page before it's mapped onto its corners

// --- geometry -------------------------------------------------------------------------------

function solve(A, b) {
  const n = b.length
  const M = A.map((row, i) => [...row, b[i]])
  for (let c = 0; c < n; c++) {
    let p = c
    for (let r = c + 1; r < n; r++) if (Math.abs(M[r][c]) > Math.abs(M[p][c])) p = r;
    [M[c], M[p]] = [M[p], M[c]]
    for (let r = 0; r < n; r++) {
      if (r === c) continue
      const f = M[r][c] / M[c][c]
      for (let k = c; k <= n; k++) M[r][k] -= f * M[c][k]
    }
  }
  return M.map((row, i) => row[n] / row[i])
}

// The CSS transform taking a w x h box (origin top-left) onto quad [TL, TR, BR, BL].
function matrix3d(w, h, quad) {
  const src = [[0, 0], [w, 0], [w, h], [0, h]]
  const A = []
  const b = []
  src.forEach(([x, y], i) => {
    const [u, v] = quad[i]
    A.push([x, y, 1, 0, 0, 0, -u * x, -u * y]); b.push(u)
    A.push([0, 0, 0, x, y, 1, -v * x, -v * y]); b.push(v)
  })
  const [a, bb, c, d, e, f, g, hh] = solve(A, b)
  return `matrix3d(${a},${d},0,${g},${bb},${e},0,${hh},0,0,1,0,${c},${f},0,1)`
}

// A square-on placement (centre, height, turn) as four corners.
function quadOf({ cx, cy, h, rot }, aspect) {
  const w = h * aspect
  const r = (rot * Math.PI) / 180
  const cos = Math.cos(r)
  const sin = Math.sin(r)
  return [[-w / 2, -h / 2], [w / 2, -h / 2], [w / 2, h / 2], [-w / 2, h / 2]]
    .map(([x, y]) => [cx + x * cos - y * sin, cy + x * sin + y * cos])
}

function squareOf(quad) {
  const cx = quad.reduce((s, p) => s + p[0], 0) / 4
  const cy = quad.reduce((s, p) => s + p[1], 0) / 4
  const dist = (p, q) => Math.hypot(p[0] - q[0], p[1] - q[1])
  const h = (dist(quad[0], quad[3]) + dist(quad[1], quad[2])) / 2
  const rot = (Math.atan2(quad[1][1] - quad[0][1], quad[1][0] - quad[0][0]) * 180) / Math.PI
  return { cx, cy, h, rot }
}

// --- the piece as it hangs ------------------------------------------------------------------

function Piece({ art, layout, quad, scale, onDragBody, onDragCorner, showHandles }) {
  const W = layout.width_in * PX_PER_IN
  const H = layout.height_in * PX_PER_IN
  const ar = art.width && art.height ? art.width / art.height : 1
  const s = Math.max(W / ar, H) // cover-fit the art over the whole outline
  const imgW = s * ar
  const imgH = s
  const ox = (imgW - W) / 2
  const oy = (imgH - H) / 2
  const shown = quad.map(([x, y]) => [x * scale, y * scale])
  return (
    <>
      <div className="mk-piece" style={{ width: W, height: H, transform: matrix3d(W, H, shown) }}
        onPointerDown={onDragBody}>
        {layout.tiles.map((t, i) => (
          <div key={i} className="mk-tile" style={{
            left: t.x * PX_PER_IN, top: t.y * PX_PER_IN, width: t.w * PX_PER_IN, height: t.h * PX_PER_IN,
          }}>
            <img alt="" draggable={false} src={`/api/mockups/art/${art.id}/image.jpg`} style={{
              width: imgW, height: imgH, left: -(ox + t.x * PX_PER_IN), top: -(oy + t.y * PX_PER_IN),
            }} />
            <div className="mk-sheen" />
          </div>
        ))}
      </div>
      {showHandles && shown.map(([x, y], i) => (
        <div key={i} className="mk-corner" style={{ left: x, top: y }} onPointerDown={(e) => onDragCorner(e, i)} />
      ))}
    </>
  )
}

// --- pickers ----------------------------------------------------------------------------------

function ArtPicker({ chosen, onPick }) {
  const [search, setSearch] = useState('')
  const [art, setArt] = useState([])
  useEffect(() => {
    const t = setTimeout(() => {
      api.mockupArt(search).then((r) => setArt(r.art)).catch(() => setArt([]))
    }, 250)
    return () => clearTimeout(t)
  }, [search])
  return (
    <div className="mk-pick">
      <input className="mk-search" placeholder="Search your art…" value={search} onChange={(e) => setSearch(e.target.value)} />
      <div className="mk-thumbs">
        {art.map((a) => (
          <button key={a.id} type="button" title={a.title} className={`mk-thumb ${chosen?.id === a.id ? 'on' : ''}`} onClick={() => onPick(a)}>
            <img alt={a.title} loading="lazy" src={`/api/mockups/art/${a.id}/image.jpg?thumb=1`} />
          </button>
        ))}
        {!art.length && <div className="mk-empty">No art matches.</div>}
      </div>
    </div>
  )
}

function RoomPicker({ chosen, onPick }) {
  const [rooms, setRooms] = useState([])
  const [types, setTypes] = useState({})
  const [type, setType] = useState('')
  useEffect(() => {
    api.mockupRooms().then((r) => { setRooms(r.rooms); setTypes(r.types) }).catch(() => {})
  }, [])
  const shown = type ? rooms.filter((r) => r.room_type === type) : rooms
  return (
    <div className="mk-pick">
      <div className="mk-chips">
        <button type="button" className={`mk-chip ${type ? '' : 'on'}`} onClick={() => setType('')}>All</button>
        {Object.entries(types).map(([t, n]) => (
          <button key={t} type="button" className={`mk-chip ${type === t ? 'on' : ''}`} onClick={() => setType(t)}>
            {t.replace(/-/g, ' ')} <span>{n}</span>
          </button>
        ))}
      </div>
      <div className="mk-thumbs rooms">
        {shown.map((r) => (
          <button key={r.id} type="button" title={r.name} className={`mk-thumb ${chosen?.id === r.id ? 'on' : ''}`} onClick={() => onPick(r)}>
            <img alt={r.name} loading="lazy" src={`/api/mockups/rooms/${r.id}/image.jpg?thumb=1`} />
          </button>
        ))}
      </div>
    </div>
  )
}

function Saved({ items, onVerdict, onDelete }) {
  if (!items.length) return null
  return (
    <div className="mk-saved">
      {items.map((m) => (
        <div key={m.id} className={`mk-saved-item ${m.verdict || ''}`}>
          <a href={`/api/mockups/${m.id}/image.jpg`} target="_blank" rel="noreferrer">
            <img alt={`mockup ${m.id}`} loading="lazy" src={`/api/mockups/${m.id}/image.jpg?thumb=1`} />
          </a>
          <div className="mk-saved-row">
            <span>{m.rows}×{m.cols} · {m.size}{m.source === 'jarvis' ? ' · Jarvis' : ''}</span>
            <button type="button" title="Good -- place like this again" className={m.verdict === 'good' ? 'on' : ''}
              onClick={() => onVerdict(m, m.verdict === 'good' ? null : 'good')}>👍</button>
            <button type="button" title="Bad -- don't learn from this" className={m.verdict === 'bad' ? 'on' : ''}
              onClick={() => onVerdict(m, m.verdict === 'bad' ? null : 'bad')}>👎</button>
            <button type="button" title="Delete" onClick={() => onDelete(m)}>✕</button>
          </div>
        </div>
      ))}
    </div>
  )
}

// --- the page ---------------------------------------------------------------------------------

export default function Mockups() {
  const [art, setArt] = useState(null)
  const [room, setRoom] = useState(null) // full room row (width, height, slot)
  const [sizes, setSizes] = useState([])
  const [spec, setSpec] = useState({ rows: 1, cols: 1, size: '24x36', gap_in: 1.5, landscape: false })
  const [layout, setLayout] = useState(null)
  const [quad, setQuad] = useState(null)
  const [perspective, setPerspective] = useState(false)
  const [scale, setScale] = useState(1)
  const [how, setHow] = useState('')
  const [status, setStatus] = useState('')
  const [saved, setSaved] = useState([])
  const [tab, setTab] = useState('art')
  const stageRef = useRef(null)
  const imgRef = useRef(null)

  useEffect(() => {
    api.mockupSizes().then((r) => setSizes(r.sizes)).catch(() => {})
    api.mockups().then((r) => setSaved(r.mockups)).catch(() => {})
  }, [])

  // the layout follows the controls
  useEffect(() => {
    api.mockupLayout(spec).then(setLayout).catch((e) => setStatus(e.message))
  }, [spec])

  const aspect = layout ? layout.width_in / layout.height_in : 1

  // a new piece shape keeps where it hangs and how tall it is
  useEffect(() => {
    if (!layout || !quad) return
    setQuad((q) => quadOf(squareOf(q), layout.width_in / layout.height_in))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [layout])

  const suggest = useCallback(async (r = room, s = spec) => {
    if (!r) return
    try {
      const res = await api.mockupSuggest(r.id, s)
      setLayout(res.layout)
      setQuad(res.quad)
      setHow(res.how)
      setPerspective(false)
    } catch (e) {
      setStatus(e.message)
    }
  }, [room, spec])

  const pickArt = (a) => {
    setArt(a)
    const land = (a.width || 1) > (a.height || 1)
    const next = spec.rows * spec.cols === 1 ? { ...spec, landscape: land } : spec
    setSpec(next)
    if (!room) setTab('room')
    else if (!quad) suggest(room, next)
  }

  const pickRoom = async (r) => {
    const full = await api.mockupRoom(r.id)
    setRoom(full)
    suggest(full, spec)
  }

  // the room photo's pixels -> the page's
  const measure = useCallback(() => {
    if (imgRef.current && room?.width) setScale(imgRef.current.clientWidth / room.width)
  }, [room])
  useEffect(() => {
    window.addEventListener('resize', measure)
    return () => window.removeEventListener('resize', measure)
  }, [measure])

  const drag = (e, move) => {
    e.preventDefault()
    e.stopPropagation()
    const start = [e.clientX, e.clientY]
    const from = quad
    const onMove = (ev) => move(from, [(ev.clientX - start[0]) / scale, (ev.clientY - start[1]) / scale])
    const onUp = () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
  }

  const dragBody = (e) => drag(e, (from, [dx, dy]) => setQuad(from.map(([x, y]) => [x + dx, y + dy])))

  const dragCorner = (e, i) => drag(e, (from, [dx, dy]) => {
    if (perspective) {
      setQuad(from.map((p, j) => (j === i ? [p[0] + dx, p[1] + dy] : p)))
      return
    }
    // square-on: the opposite corner stays put and the piece keeps its shape
    const sq = squareOf(from)
    const opp = from[(i + 2) % 4]
    const r = (sq.rot * Math.PI) / 180
    const moved = [from[i][0] + dx, from[i][1] + dy]
    const vx = moved[0] - opp[0]
    const vy = moved[1] - opp[1]
    const along = Math.abs(vx * Math.cos(r) + vy * Math.sin(r))
    const down = Math.abs(-vx * Math.sin(r) + vy * Math.cos(r))
    const h = Math.max(20, Math.max(down, along / aspect))
    const sign = [[-1, -1], [1, -1], [1, 1], [-1, 1]][i]
    const hw = (h * aspect) / 2
    const ccx = opp[0] + (sign[0] * hw * Math.cos(r) - sign[1] * (h / 2) * Math.sin(r))
    const ccy = opp[1] + (sign[0] * hw * Math.sin(r) + sign[1] * (h / 2) * Math.cos(r))
    setQuad(quadOf({ cx: ccx, cy: ccy, h, rot: sq.rot }, aspect))
  })

  const sq = quad ? squareOf(quad) : null
  const setSq = (patch) => setQuad(quadOf({ ...sq, ...patch }, aspect))

  const save = async () => {
    setStatus('Rendering…')
    try {
      const m = await api.saveMockup({ art_id: art.id, room_id: room.id, layout: spec, quad })
      setSaved((s) => [m, ...s])
      setStatus('Saved.')
    } catch (e) {
      setStatus(e.message)
    }
  }

  const verdict = async (m, v) => {
    const out = await api.mockupVerdict(m.id, v)
    setSaved((s) => s.map((x) => (x.id === m.id ? out : x)))
  }

  const remove = async (m) => {
    if (!window.confirm('Delete this mockup?')) return
    await api.deleteMockup(m.id)
    setSaved((s) => s.filter((x) => x.id !== m.id))
  }

  const sizeOptions = useMemo(() => sizes.map((s) => <option key={s} value={s}>{s.replace('x', ' × ')}</option>), [sizes])
  const n = (k, v, lo, hi) => setSpec((s) => ({ ...s, [k]: Math.min(hi, Math.max(lo, Number(v) || lo)) }))

  return (
    <div className="mk-page">
      <aside className="mk-rail">
        <div className="mk-tabs">
          <button type="button" className={tab === 'art' ? 'on' : ''} onClick={() => setTab('art')}>1 · Art{art ? ' ✓' : ''}</button>
          <button type="button" className={tab === 'room' ? 'on' : ''} onClick={() => setTab('room')}>2 · Room{room ? ' ✓' : ''}</button>
        </div>
        {tab === 'art' ? <ArtPicker chosen={art} onPick={pickArt} /> : <RoomPicker chosen={room} onPick={pickRoom} />}
      </aside>

      <main className="mk-main">
        <div className="mk-stage" ref={stageRef}>
          {room ? (
            <div className="mk-room">
              <img ref={imgRef} alt="room" src={`/api/mockups/rooms/${room.id}/image.jpg`} onLoad={measure} draggable={false} />
              {art && layout && quad && (
                <Piece art={art} layout={layout} quad={quad} scale={scale} showHandles
                  onDragBody={dragBody} onDragCorner={dragCorner} />
              )}
            </div>
          ) : (
            <div className="mk-placeholder">{art ? 'Now pick a room.' : 'Pick a piece of art, then a room.'}</div>
          )}
        </div>
        <Saved items={saved} onVerdict={verdict} onDelete={remove} />
      </main>

      <aside className="mk-controls">
        <div className="mk-group">
          <div className="mk-label">Layout</div>
          <label>Rows <input type="number" min="1" max="8" value={spec.rows} onChange={(e) => n('rows', e.target.value, 1, 8)} /></label>
          <label>Columns <input type="number" min="1" max="8" value={spec.cols} onChange={(e) => n('cols', e.target.value, 1, 8)} /></label>
          <label>Panel size
            <select value={spec.size} onChange={(e) => setSpec((s) => ({ ...s, size: e.target.value }))}>{sizeOptions}</select>
          </label>
          <label className="mk-check"><input type="checkbox" checked={spec.landscape}
            onChange={(e) => setSpec((s) => ({ ...s, landscape: e.target.checked }))} /> Landscape panels</label>
          <label>Gap (in) <input type="number" min="0" max="12" step="0.5" value={spec.gap_in}
            onChange={(e) => setSpec((s) => ({ ...s, gap_in: Math.max(0, Number(e.target.value) || 0) }))} /></label>
          {layout && <div className="mk-note">{layout.width_in}" × {layout.height_in}" overall · {layout.tiles.length} panel{layout.tiles.length > 1 ? 's' : ''}</div>}
        </div>

        {sq && (
          <div className="mk-group">
            <div className="mk-label">Placement</div>
            <label>Size <input type="range" min="20" max={room ? room.height : 1000} value={sq.h}
              onChange={(e) => setSq({ h: Number(e.target.value) })} disabled={perspective} /></label>
            <label>Turn <input type="range" min="-30" max="30" step="0.5" value={sq.rot}
              onChange={(e) => setSq({ rot: Number(e.target.value) })} disabled={perspective} /></label>
            <label className="mk-check"><input type="checkbox" checked={perspective}
              onChange={(e) => { setPerspective(e.target.checked); if (!e.target.checked) setQuad(quadOf(sq, aspect)) }} />
              Perspective (drag each corner)</label>
            <button type="button" className="mk-btn" onClick={() => suggest()}>Jarvis's placement</button>
            {how && <div className="mk-note">{how}</div>}
          </div>
        )}

        <button type="button" className="mk-btn primary" disabled={!art || !room || !quad} onClick={save}>Save mockup</button>
        {status && <div className="mk-note">{status}</div>}
        <div className="mk-note faint">Each mockup you keep teaches Jarvis how you place a piece. 👍 / 👎 the saved ones.</div>
      </aside>
    </div>
  )
}
