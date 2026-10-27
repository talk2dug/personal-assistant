import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api'
import { useJarvis } from '../context/JarvisContext'
import StudioViewport from './studio/viewport'
import './studio.css'

/**
 * The Design Studio's web bench (routes/studio.py): the SAME design document the headset bench edits,
 * so he can keep building at a desk and pick it up in the headset later, or the other way round.
 *
 * Left, the 3D bench (studio/viewport.js). Right, what's selected (sizes, position, a code part's
 * variables), the design project the specialist is running, his designs, and the second look. Along
 * the bottom, one line to type into: an instant edit ("make it 10 mm wider", "undo") happens on the
 * spot, anything else goes to Jarvis, who edits the same design with his studio tools -- the poll
 * below brings his changes in within a second, exactly as it does in the headset.
 */

const POLL_MS = 700
const TABS = [['part', 'Selected'], ['project', 'Project'], ['designs', 'Designs'], ['review', 'Second look']]

function fmt(n) {
  if (n == null || Number.isNaN(n)) return '—'
  return Math.abs(n - Math.round(n)) < 0.05 ? String(Math.round(n)) : n.toFixed(1)
}

function unionBox(parts) {
  const boxes = parts.map((p) => p.bbox).filter(Boolean)
  if (!boxes.length) return null
  const lo = [0, 1, 2].map((i) => Math.min(...boxes.map((b) => b[0][i])))
  const hi = [0, 1, 2].map((i) => Math.max(...boxes.map((b) => b[1][i])))
  return [lo, hi]
}

/** One print setting in the print plan: a label over a dropdown. */
function PrintOpt({ label, value, options, onChange }) {
  return (
    <label className="std-popt">
      <span>{label}</span>
      <select className="std-num" value={value} onChange={(e) => onChange(e.target.value)}>
        {options.map(([v, text]) => <option key={v} value={v}>{text}</option>)}
      </select>
    </label>
  )
}

/** A number field that commits on Enter or blur, and shows the live value otherwise. */
function NumField({ value, onCommit, step = 1, title }) {
  const [draft, setDraft] = useState(null)
  const commit = () => {
    if (draft == null) return
    const v = parseFloat(draft)
    setDraft(null)
    if (!Number.isNaN(v) && Math.abs(v - value) > 1e-6) onCommit(v)
  }
  return (
    <input
      className="std-num"
      type="number"
      step={step}
      title={title}
      value={draft ?? fmt(value)}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === 'Enter') e.currentTarget.blur()
        if (e.key === 'Escape') { setDraft(null); e.currentTarget.blur() }
      }}
    />
  )
}

function SelectedPanel({ st, selParts, ops }) {
  if (!st) return null
  if (!selParts.length) {
    return (
      <div className="std-empty">
        Click a part on the bench to select it. Shift-click adds to the selection, and you can drag a
        selected part to slide it around.
        <div className="std-hint">
          Keys: arrows nudge 1 mm (shift = 10), PgUp / PgDn lift, Del deletes, Ctrl+Z / Ctrl+Y undo and redo,
          D duplicates, G groups, H toggles hole.
        </div>
      </div>
    )
  }
  const ids = selParts.map((p) => p.id)
  const box = unionBox(selParts)
  const single = selParts.length === 1 ? selParts[0] : null
  const size = box ? [0, 1, 2].map((i) => box[1][i] - box[0][i]) : null
  const centre = box ? [(box[0][0] + box[1][0]) / 2, (box[0][1] + box[1][1]) / 2, box[0][2]] : null
  const vars = single?.kind === 'code' ? single.params?.vars || {} : null
  const libPart = single?.params?.part
  const moveTo = (axis, v) => {
    const to = [...centre]
    to[axis] = v
    ops([{ op: 'move', ids, to }])
  }

  return (
    <div className="std-sel">
      <div className="std-sel-head">
        {single ? (
          <input
            key={single.id + single.name}
            className="std-name"
            defaultValue={single.name}
            onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()}
            onBlur={(e) => e.target.value.trim() && e.target.value !== single.name && ops([{ op: 'set', id: single.id, name: e.target.value.trim() }])}
          />
        ) : (
          <div className="std-name-static">{selParts.length} parts</div>
        )}
        <div className="std-sub">
          {single ? `${single.kind} · ${single.role}${single.group ? ` · in ${st.groups?.[single.group]?.name || single.group}` : ''}` : ids.join(', ')}
        </div>
      </div>

      <div className="std-label">Size (mm){single ? '' : ' — whole selection'}</div>
      <div className="std-grid3">
        {['W', 'D', 'H'].map((n, i) => (
          <label key={n} className="std-axis">
            <span>{n}</span>
            {single ? (
              <NumField value={single.size[i]} onCommit={(v) => ops([{ op: 'resize', id: single.id, axis: 'xyz'[i], to: v }])} title={`${n} in mm`} />
            ) : (
              <span className="std-ro">{fmt(size?.[i])}</span>
            )}
          </label>
        ))}
      </div>
      {single && (
        <div className="std-steps">
          {['x', 'y', 'z'].map((a, i) => (
            <div key={a} className="std-steprow">
              <span>{['W', 'D', 'H'][i]}</span>
              {[-10, -1, 1, 10].map((s) => (
                <button key={s} type="button" className="std-mini" onClick={() => ops([{ op: 'resize', id: single.id, axis: a, by: s }])}>
                  {s > 0 ? `+${s}` : `−${-s}`}
                </button>
              ))}
            </div>
          ))}
        </div>
      )}

      <div className="std-label">Position (mm) — centre X / Y, bottom Z</div>
      <div className="std-grid3">
        {['X', 'Y', 'Z'].map((n, i) => (
          <label key={n} className="std-axis">
            <span>{n}</span>
            <NumField value={centre?.[i]} onCommit={(v) => moveTo(i, v)} title={`${n} in mm`} />
          </label>
        ))}
      </div>

      <div className="std-label">Rotate</div>
      <div className="std-row">
        {['x', 'y', 'z'].map((a) => (
          <button key={a} type="button" className="std-btn" onClick={() => ops([{ op: 'rotate', ids, axis: a, deg: 90 }])}>
            {a.toUpperCase()} 90°
          </button>
        ))}
      </div>

      {selParts.length > 1 && (
        <>
          <div className="std-label">Align</div>
          <div className="std-row">
            {['x', 'y', 'z'].map((a) => (
              <span key={a} className="std-align">
                <b>{a.toUpperCase()}</b>
                {['min', 'center', 'max'].map((m) => (
                  <button key={m} type="button" className="std-mini" onClick={() => ops([{ op: 'align', ids, axis: a, mode: m }])}>
                    {m === 'center' ? 'mid' : m}
                  </button>
                ))}
              </span>
            ))}
          </div>
        </>
      )}

      {vars && Object.keys(vars).length > 0 && (
        <>
          <div className="std-label">Variables (it rebuilds from its code)</div>
          <div className="std-vars">
            {Object.entries(vars).map(([k, v]) => (
              <label key={k} className="std-var">
                <span>{k}</span>
                {typeof v === 'number' ? (
                  <NumField value={v} step={0.5} onCommit={(nv) => ops([{ op: 'vars', id: single.id, set: { [k]: nv } }])} />
                ) : (
                  <span className="std-ro">{String(v)}</span>
                )}
              </label>
            ))}
          </div>
        </>
      )}
      {libPart && <div className="std-note">Real part from the library: <b>{libPart}</b> (see-through = it must fit around it).</div>}
    </div>
  )
}

function ProjectPanel({ project, onOpen }) {
  const [part, setPart] = useState(null)
  if (!project) return <div className="std-empty">Loading…</div>
  const a = project.active
  return (
    <div className="std-proj">
      {a && a.id ? (
        <>
          <div className="std-proj-title">{a.title}</div>
          <div className="std-sub">{a.scope === 'machine' ? 'Machine' : 'Single piece'} · {a.status}</div>
          {a.brief?.goal && <p className="std-goal">{a.brief.goal}</p>}
          {a.open_questions?.length > 0 && (
            <>
              <div className="std-label">Jarvis is waiting on</div>
              <ul className="std-list std-q">{a.open_questions.map((q) => <li key={q}>{q}</li>)}</ul>
            </>
          )}
          {['requirements', 'constraints', 'decisions'].map((k) => (a.brief?.[k]?.length ? (
            <div key={k}>
              <div className="std-label">{k}</div>
              <ul className="std-list">{a.brief[k].map((x, i) => <li key={i}>{typeof x === 'string' ? x : JSON.stringify(x)}</li>)}</ul>
            </div>
          ) : null))}
          {a.brief?.concept && (<><div className="std-label">Concept</div><p className="std-goal">{a.brief.concept}</p></>)}
          <div className="std-label">Parts</div>
          {a.parts?.length ? (
            <ul className="std-parts">
              {a.parts.map((p) => (
                <li key={p.id}>
                  <button type="button" className="std-partbtn" onClick={() => api.studioPart(p.id).then(setPart).catch(() => setPart(null))}>
                    <span className={`std-dot ${p.status}`} />
                    <span className="std-pname">{p.name || p.id}</span>
                    <span className="std-pstat">{p.status}{p.dims ? ` · ${p.dims.map(fmt).join('×')} mm` : ''}</span>
                  </button>
                  {p.role && <div className="std-prole">{p.role}</div>}
                </li>
              ))}
            </ul>
          ) : <div className="std-empty small">No parts researched yet.</div>}
          {part && (
            <div className="std-partspec">
              <div className="std-proj-title small">{part.name}</div>
              {part.spec?.summary && <p>{part.spec.summary}</p>}
              {part.spec?.mount_holes?.length > 0 && <div className="std-sub">{part.spec.mount_holes.length} mounting hole(s)</div>}
              {(part.spec?.sources || []).slice(0, 3).map((s) => (
                <a key={s.url || s} href={s.url || s} target="_blank" rel="noreferrer" className="std-src">{s.title || s.url || s}</a>
              ))}
              <button type="button" className="std-mini" onClick={() => setPart(null)}>close</button>
            </div>
          )}
          {a.recent?.length > 0 && (
            <>
              <div className="std-label">Lately</div>
              <ul className="std-list std-log">{a.recent.slice().reverse().map((x, i) => <li key={i}>{x}</li>)}</ul>
            </>
          )}
        </>
      ) : (
        <div className="std-empty">
          No design project open. Tell Jarvis what you want to make below. For example, “let's design a phone
          mount for the 2020 rail on my desk”. He'll ask a few questions, look up the real parts, and build it here.
        </div>
      )}
      {project.projects?.length > 0 && (
        <>
          <div className="std-label">All projects</div>
          <ul className="std-designs">
            {project.projects.map((p) => (
              <li key={p.id}>
                <button type="button" className={`std-design ${p.active ? 'on' : ''}`} onClick={() => onOpen(p.id)}>
                  <span>{p.title}</span><span className="std-sub">{p.scope} · {(p.updated_at || '').slice(0, 10)}</span>
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  )
}

function DesignsPanel({ st, onChanged }) {
  const [list, setList] = useState(null)
  const [name, setName] = useState('')
  useEffect(() => { api.studioDesigns().then((r) => setList(r.designs)).catch(() => setList([])) }, [st?.design?.id])
  return (
    <div>
      <form className="std-row" onSubmit={(e) => {
        e.preventDefault()
        api.studioNew(name.trim() || 'Untitled design').then((s) => { setName(''); onChanged(s) })
      }}>
        <input className="std-text" placeholder="New design name" value={name} onChange={(e) => setName(e.target.value)} />
        <button type="submit" className="std-btn">New</button>
      </form>
      <ul className="std-designs">
        {(list || []).map((d) => (
          <li key={d.id}>
            <button type="button" className={`std-design ${d.id === st?.design?.id ? 'on' : ''}`}
              onClick={() => api.studioOpen(d.id).then(onChanged)}>
              <span>{d.name}</span>
              <span className="std-sub">{(d.updated || '').slice(0, 16).replace('T', ' ')}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}

function ReviewPanel() {
  const [q, setQ] = useState('')
  const [busy, setBusy] = useState(false)
  const [res, setRes] = useState(null)
  const [err, setErr] = useState(null)
  const run = () => {
    setBusy(true)
    setErr(null)
    api.studioReview(q).then(setRes).catch((e) => setErr(e.body?.detail || e.message)).finally(() => setBusy(false))
  }
  return (
    <div className="std-review">
      <p className="std-sub">
        Jarvis draws the design from four sides and a senior-designer reviewer checks it against the brief:
        fit, clearance, walls that are too thin, overhangs, weak spots. It takes a minute or two.
      </p>
      <textarea className="std-text" rows={2} placeholder="Anything in particular to check? (optional)" value={q} onChange={(e) => setQ(e.target.value)} />
      <button type="button" className="std-btn primary" disabled={busy} onClick={run}>{busy ? 'Looking…' : 'Take a second look'}</button>
      {err && <div className="std-err">{err}</div>}
      {res && (
        <>
          <a href={res.picture} target="_blank" rel="noreferrer"><img className="std-reviewpic" src={res.picture} alt="The design from four sides" /></a>
          <div className="std-critique">{res.critique}</div>
        </>
      )}
    </div>
  )
}

export default function Studio() {
  const { messages, sending, sendToJarvis } = useJarvis()
  const mountRef = useRef(null)
  const vpRef = useRef(null)
  const versionRef = useRef(null)
  const [st, setSt] = useState(null)
  const [tab, setTab] = useState('part')
  const [project, setProject] = useState(null)
  const [catalog, setCatalog] = useState(null)
  const [cmd, setCmd] = useState('')
  const [toast, setToast] = useState(null)
  const [glLost, setGlLost] = useState(false)  // the GPU took the 3D view's context away
  const [vpGen, setVpGen] = useState(0)        // bumped to rebuild the 3D view from scratch
  const [dragging, setDragging] = useState(null)
  const [plan, setPlan] = useState(null)
  const [error, setError] = useState(null)
  const [asked, setAsked] = useState(0)        // how many log messages existed when he last asked Jarvis

  const apply = useCallback(async (s) => {
    if (!s || s.unchanged) return
    versionRef.current = s.design?.version
    setSt(s)
    await vpRef.current?.setState(s)
  }, [])

  const toastTimer = useRef(null)
  const say = useCallback((text) => {
    setToast(text)
    clearTimeout(toastTimer.current)
    toastTimer.current = setTimeout(() => setToast(null), 3500)
  }, [])

  const ops = useCallback(async (list) => {
    try {
      const s = await api.studioOps(list)
      await apply(s)
      const warn = (s.results || []).find((r) => r && r.warning)?.warning
      if (warn) say(warn)
    } catch (e) {
      say(e.body?.detail || e.message)
    }
  }, [apply, say])

  // The 3D view, made once.
  useEffect(() => {
    const vp = new StudioViewport(mountRef.current, {
      onPick: (parts, add) => {
        const cur = new Set(vp.selectedParts)
        let next
        if (!parts) next = add ? [...cur] : []
        else if (add) {
          const allIn = parts.every((p) => cur.has(p))
          parts.forEach((p) => (allIn ? cur.delete(p) : cur.add(p)))
          next = [...cur]
        } else next = parts.every((p) => cur.has(p)) && cur.size === parts.length ? [] : parts
        vp.setSelection(next)
        setSt((s) => (s ? { ...s, selection: next } : s))
        api.studioSelect(next).catch(() => {})
      },
      onMove: async (by) => {
        const ids = [...vp.selectedParts]
        if (ids.length) await ops([{ op: 'move', ids, by }])
      },
    })
    vp.onDragging = setDragging
    vp.onContext = setGlLost
    setGlLost(false)
    vpRef.current = vp
    let framed = false
    api.studioState().then(async (s) => {
      await apply(s)
      if (!framed) { vp.view('iso'); framed = true }
    }).catch((e) => setError(e.body?.detail || e.message))
    api.studioCatalog().then(setCatalog).catch(() => {})
    return () => vp.dispose()
  }, [apply, ops, vpGen])

  // Poll: his voice edits and Jarvis's tool edits land here within a second.
  useEffect(() => {
    let alive = true
    const tick = async () => {
      try {
        const s = await api.studioState(versionRef.current)
        if (alive) await apply(s)
        if (alive) setError(null)
      } catch (e) {
        if (alive) setError(e.body?.detail || e.message)
      }
    }
    const id = setInterval(tick, POLL_MS)
    return () => { alive = false; clearInterval(id) }
  }, [apply])

  const loadProject = useCallback(() => api.studioProject().then(setProject).catch(() => {}), [])
  useEffect(() => {
    loadProject()
    const id = setInterval(loadProject, 8000)    // parts research finishes in the background
    return () => clearInterval(id)
  }, [loadProject])

  // The background designer (core/designer.py) -- a banner while it works, its report when it's done.
  const [designer, setDesigner] = useState(null)
  useEffect(() => {
    let alive = true
    const load = () => api.studioDesigner().then((d) => alive && setDesigner(d)).catch(() => {})
    load()
    const id = setInterval(load, 10000)
    return () => { alive = false; clearInterval(id) }
  }, [])

  // Design files he downloaded himself (MakerWorld / Printables / Thingiverse need his login).
  const fileRef = useRef(null)
  const [importing, setImporting] = useState(false)
  const importFiles = useCallback(async (files) => {
    if (!files?.length) return
    setImporting(true)
    try {
      const r = await api.studioImport([...files])
      await apply(r)
      vpRef.current?.view('iso')
      say(`Imported ${r.placed?.length || 0} piece${r.placed?.length === 1 ? '' : 's'} (${(r.size_mm || []).join(' × ')} mm)`
          + (r.skipped ? ` -- skipped: ${r.skipped.join('; ')}` : ''))
    } catch (e) {
      say(e.body?.detail || e.message)
    } finally {
      setImporting(false)
      if (fileRef.current) fileRef.current.value = ''
    }
  }, [apply, say])

  const selParts = useMemo(() => {
    if (!st) return []
    const sel = new Set(st.selection || [])
    return st.parts.filter((p) => sel.has(p.id))
  }, [st])
  const selIds = selParts.map((p) => p.id)

  const onSel = useCallback((op, extra = {}) => {
    if (!selIds.length) { say('Select a part first'); return }
    ops([{ op, ids: selIds, ...extra }])
  }, [selIds, ops, say])

  const toggleHole = () => {
    if (!selIds.length) { say('Select a part first'); return }
    const allHoles = selParts.every((p) => p.role === 'hole')
    ops([{ op: 'hole', ids: selIds, on: !allHoles }])
  }

  const undo = useCallback((redo) => api.studioUndo(redo).then(apply).catch((e) => say(e.body?.detail || e.message)), [apply, say])

  // Keyboard, while the studio is open and he isn't typing.
  useEffect(() => {
    const onKey = (e) => {
      const t = e.target
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return
      const k = e.key
      if ((e.ctrlKey || e.metaKey) && (k === 'z' || k === 'Z')) { e.preventDefault(); undo(e.shiftKey); return }
      if ((e.ctrlKey || e.metaKey) && (k === 'y' || k === 'Y')) { e.preventDefault(); undo(true); return }
      if (e.ctrlKey || e.metaKey || e.altKey) return
      if (!selIds.length) return
      const s = e.shiftKey ? 10 : 1
      const nudge = { ArrowLeft: [-s, 0, 0], ArrowRight: [s, 0, 0], ArrowUp: [0, s, 0], ArrowDown: [0, -s, 0], PageUp: [0, 0, s], PageDown: [0, 0, -s] }[k]
      if (nudge) { e.preventDefault(); ops([{ op: 'move', ids: selIds, by: nudge }]); return }
      if (k === 'Delete' || k === 'Backspace') { e.preventDefault(); ops([{ op: 'delete', ids: selIds }]); return }
      if (k === 'd' || k === 'D') ops([{ op: 'duplicate', ids: selIds }])
      if (k === 'g' || k === 'G') ops([{ op: 'group', ids: selIds }])
      if (k === 'h' || k === 'H') toggleHole()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  const submit = async (e) => {
    e.preventDefault()
    const text = cmd.trim()
    if (!text) return
    setCmd('')
    try {
      const r = await api.studioSay(text)
      if (r.said) {
        say(r.said)
        await apply(r)
        return
      }
    } catch {
      // not an instant edit -- fall through to Jarvis
    }
    setAsked(messages.length)
    sendToJarvis(text, { addToLog: true })
  }

  // How the parts print (print_farm settings): blank = his saved default for that filament.
  const [popts, setPopts] = useState({ material: '', quality: 'standard', orient: 'auto', adhesion: '', supports: '', infill: '', walls: '', first_layer: '', printer: '', only: '' })
  const [fleet, setFleet] = useState([])      // his printers, for "print it on that one"
  const planBody = (o) => {
    const settings = {}
    for (const k of ['orient', 'adhesion', 'supports', 'first_layer']) if (o[k]) settings[k] = o[k]
    if (o.infill !== '') settings.infill = Number(o.infill)
    if (o.walls !== '') settings.walls = Number(o.walls)
    if (o.adhesion === 'brim' && o.brim_mm) settings.brim_mm = Number(o.brim_mm)
    return { material: o.material || undefined, quality: o.quality, settings, printer: o.printer || undefined,
      parts: o.only === 'selected' && selIds.length ? selIds : undefined }
  }
  const printPlan = async (o = popts) => {
    setPlan((p) => ({ ...(p || {}), busy: true, error: null }))
    if (!fleet.length) api.printers().then((r) => setFleet(r.printers || [])).catch(() => {})
    try { setPlan(await api.studioPrint(planBody(o))) } catch (e) { setPlan({ error: e.body?.detail || e.message }) }
  }
  const setOpt = (k, v) => {
    const next = { ...popts, [k]: v }
    setPopts(next)
    printPlan(next)
  }
  const saveDefaults = async () => {
    const { settings } = planBody(popts)
    try {
      await api.printDefaultsSet(popts.material || 'petg', settings)
      say(`Saved as your default for ${popts.material || 'PETG'}`)
    } catch (e) { say(e.body?.detail || e.message) }
  }
  const printConfirm = async () => {
    const token = plan.token
    setPlan({ busy: true })
    try { const r = await api.studioPrint({ confirm: token }); setPlan({ done: r.message || r.said || JSON.stringify(r) }) } catch (e) { setPlan({ error: e.body?.detail || e.message }) }
  }

  const convo = messages.slice(Math.max(asked, messages.length - 4))
  const shapes = catalog?.shapes || [{ kind: 'box', name: 'Box' }, { kind: 'cylinder', name: 'Cylinder' }]

  return (
    <div className="std">
      <div className="std-main">
        <div className="std-toolbar">
          <span className="std-design-name" title={st?.design?.id}>{st?.design?.name || '…'}</span>
          <span className="std-sep" />
          {shapes.map((s) => (
            <button key={s.kind} type="button" className="std-btn" onClick={() => ops([{ op: 'add', kind: s.kind }])}>+ {s.name}</button>
          ))}
          <span className="std-sep" />
          <button type="button" className="std-btn" onClick={toggleHole} title="H">Hole ⇄ Solid</button>
          <button type="button" className="std-btn" onClick={() => onSel('group')} title="G">Group</button>
          <button type="button" className="std-btn" onClick={() => onSel('ungroup')}>Ungroup</button>
          <button type="button" className="std-btn" onClick={() => onSel('duplicate')} title="D">Duplicate</button>
          <button type="button" className="std-btn danger" onClick={() => onSel('delete')} title="Del">Delete</button>
          <span className="std-sep" />
          <button type="button" className="std-btn" onClick={() => undo(false)} title="Ctrl+Z">Undo</button>
          <button type="button" className="std-btn" onClick={() => undo(true)} title="Ctrl+Y">Redo</button>
          <span className="std-sep" />
          <button type="button" className="std-btn" onClick={() => fileRef.current?.click()} disabled={importing}
            title="STL, 3MF, STEP or a zip of them">{importing ? 'Importing…' : 'Import file…'}</button>
          <input ref={fileRef} type="file" multiple accept=".stl,.3mf,.step,.stp,.zip" hidden
            onChange={(e) => importFiles(e.target.files)} />
          <button type="button" className="std-btn primary" title={selIds.length ? 'Prints the selected parts' : 'Prints everything on the bench'}
            onClick={() => { const o = { ...popts, only: selIds.length ? 'selected' : '' }; setPopts(o); printPlan(o) }}>Print…</button>
        </div>
        {designer?.job?.status === 'running' && (
          <div className="std-designer">
            <span className="std-dot researching" />
            Designer at work · {designer.job.minutes_running ?? 0} min
            {designer.bench && ` · ${designer.bench.parts} parts on the bench`}
            {designer.project?.latest_decisions?.length > 0 && (
              <span className="std-sub"> — {designer.project.latest_decisions[designer.project.latest_decisions.length - 1]}</span>
            )}
          </div>
        )}

        <div className="std-viewwrap">
          <div className="std-view" ref={mountRef} />
          <div className="std-views">
            {['iso', 'top', 'front', 'right'].map((v) => (
              <button key={v} type="button" className="std-mini" onClick={() => vpRef.current?.view(v)}>{v === 'iso' ? '3/4' : v}</button>
            ))}
          </div>
          {selParts.length > 0 && (() => {
            const b = unionBox(selParts)
            return b ? (
              <div className="std-dims">
                {fmt(b[1][0] - b[0][0])} × {fmt(b[1][1] - b[0][1])} × {fmt(b[1][2] - b[0][2])} mm
                {dragging && <span className="std-drag"> · moving {fmt(dragging[0])}, {fmt(dragging[1])}</span>}
              </div>
            ) : null
          })()}
          {st?.warnings?.length > 0 && (
            <div className="std-warn">
              {st.warnings.slice(0, 4).map((w) => <div key={w}>⚠ {w}</div>)}
              {st.warnings.length > 4 && <div>+{st.warnings.length - 4} more</div>}
            </div>
          )}
          {toast && <div className="std-toast">{toast}</div>}
          {glLost && (
            <div className="std-plan" style={{ left: '50%', top: '40%', bottom: 'auto', right: 'auto', transform: 'translate(-50%, -50%)' }}>
              <div>The graphics card dropped the 3D view. Your design is saved -- waiting for it to come back…</div>
              <button type="button" className="std-btn primary" onClick={() => setVpGen((g) => g + 1)}>Rebuild 3D view</button>
            </div>
          )}
          {error && <div className="std-err std-err-float">Studio: {error}</div>}
          {plan && (
            <div className="std-plan">
              <div className="std-proj-title small">Print plan</div>
              {plan.busy && <div className="std-sub">Working…</div>}
              {plan.error && <div className="std-err">{plan.error}</div>}
              {!plan.done && (
                <div className="std-popts">
                  <PrintOpt label="Parts" value={popts.only} onChange={(v) => setOpt('only', v)}
                    options={[['', 'Everything on the bench'], ...(selIds.length ? [['selected', `Selected (${selIds.length})`]] : [])]} />
                  <PrintOpt label="Printer" value={popts.printer} onChange={(v) => setOpt('printer', v)}
                    options={[['', 'Any that fits'], ...fleet.map((p) => [p.name, `${p.name}${p.location ? ` · ${p.location}` : ''}${p.filament ? ` · ${p.filament}` : ''}`])]} />
                  <PrintOpt label="Filament" value={popts.material} onChange={(v) => setOpt('material', v)}
                    options={[['', popts.printer ? 'What’s loaded' : 'Design’s (PETG)'], ['petg', 'PETG'], ['rapid_petg', 'Rapid PETG'], ['pla', 'PLA'], ['pla_plus', 'PLA+'], ['rapid_pla', 'Rapid PLA'], ['pla_silk', 'Silk PLA'], ['abs', 'ABS'], ['tpu', 'TPU']]} />
                  <PrintOpt label="Quality" value={popts.quality} onChange={(v) => setOpt('quality', v)}
                    options={[['draft', 'Draft'], ['standard', 'Standard'], ['fine', 'Fine']]} />
                  <PrintOpt label="Which way up" value={popts.orient} onChange={(v) => setOpt('orient', v)}
                    options={[['auto', 'Best flat face'], ['as_is', 'As designed']]} />
                  <PrintOpt label="Bed adhesion" value={popts.adhesion} onChange={(v) => setOpt('adhesion', v)}
                    options={[['', 'My default'], ['auto', 'Auto (brim when needed)'], ['brim', 'Brim'], ['raft', 'Raft'], ['skirt', 'Skirt'], ['none', 'None']]} />
                  {popts.adhesion === 'brim' && (
                    <PrintOpt label="Brim width" value={popts.brim_mm || '5'} onChange={(v) => setOpt('brim_mm', v)}
                      options={[['3', '3 mm'], ['5', '5 mm'], ['8', '8 mm'], ['12', '12 mm']]} />
                  )}
                  <PrintOpt label="Supports" value={popts.supports} onChange={(v) => setOpt('supports', v)}
                    options={[['', 'My default'], ['auto', 'Auto'], ['off', 'Off'], ['plate', 'From the bed only'], ['everywhere', 'Everywhere']]} />
                  <PrintOpt label="Infill" value={popts.infill} onChange={(v) => setOpt('infill', v)}
                    options={[['', 'Profile’s'], ['10', '10 %'], ['15', '15 %'], ['20', '20 %'], ['30', '30 %'], ['40', '40 %'], ['60', '60 %'], ['100', 'Solid']]} />
                  <PrintOpt label="Walls" value={popts.walls} onChange={(v) => setOpt('walls', v)}
                    options={[['', 'Profile’s'], ['2', '2'], ['3', '3'], ['4', '4'], ['5', '5'], ['6', '6']]} />
                  <PrintOpt label="First layer" value={popts.first_layer} onChange={(v) => setOpt('first_layer', v)}
                    options={[['', 'My default'], ['gentle', 'Gentle (slow, warmer bed)'], ['normal', 'Normal']]} />
                  <button type="button" className="std-mini" onClick={saveDefaults}>Save as my default for this filament</button>
                </div>
              )}
              {plan.plan && <pre className="std-plantext">{plan.plan}</pre>}
              {plan.done && <div className="std-goal">{plan.done}</div>}
              <div className="std-row">
                {plan.token && <button type="button" className="std-btn primary" onClick={printConfirm}>Confirm print</button>}
                <button type="button" className="std-btn" onClick={() => setPlan(null)}>{plan.done ? 'Close' : 'Cancel'}</button>
              </div>
            </div>
          )}
        </div>

        <div className="std-convo">
          {convo.map((m, i) => (
            <div key={i} className={`std-msg ${m.role}`}>{m.content}</div>
          ))}
          {sending && <div className="std-msg assistant thinking">Jarvis is working on it…</div>}
        </div>
        <form className="std-cmd" onSubmit={submit}>
          <input
            className="std-cmdinput"
            placeholder="Tell Jarvis what to change — “make it 10 mm wider”, “add an M3 hole through the middle”, “let's design a phone mount for my desk rail”"
            value={cmd}
            onChange={(e) => setCmd(e.target.value)}
          />
          <button type="submit" className="std-btn primary" disabled={!cmd.trim()}>Send</button>
        </form>
      </div>

      <aside className="std-side">
        <div className="std-tabs">
          {TABS.map(([k, label]) => (
            <button key={k} type="button" className={`std-tab ${tab === k ? 'on' : ''}`} onClick={() => setTab(k)}>{label}</button>
          ))}
        </div>
        <div className="std-sidebody">
          {tab === 'part' && <SelectedPanel st={st} selParts={selParts} ops={ops} />}
          {tab === 'project' && <ProjectPanel project={project} onOpen={(id) => api.studioProjectOpen(id).then((p) => { setProject(p); api.studioState().then(apply) })} />}
          {tab === 'designs' && <DesignsPanel st={st} onChanged={(s) => { apply(s); setTimeout(() => vpRef.current?.view('iso'), 300); loadProject() }} />}
          {tab === 'review' && <ReviewPanel />}
        </div>
      </aside>
    </div>
  )
}
