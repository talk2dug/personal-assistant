import { lazy, Suspense, useEffect, useState } from 'react'
import { api } from '../../api'
import PrintPanel from './PrintPanel'

// three.js only loads when he opens a model, not with the page.
const ModelPreview = lazy(() => import('./ModelPreview'))

/**
 * His 3D library as shelves: a category, then the groups on it. A group is one project folder,
 * so a multi-part print (a lamp's shade, base and socket) is one card with all its parts inside.
 * Names sort most groups onto a shelf and simrig's local model sorts the rest; if one's on the
 * wrong shelf he moves it here and it stays moved.
 */
function fmtMB(bytes) {
  const mb = (bytes || 0) / 1e6
  return mb >= 100 ? `${Math.round(mb)} MB` : `${mb.toFixed(1)} MB`
}

function GroupInspector({ groupId, shelves, onMoved }) {
  const [group, setGroup] = useState(null)
  const [error, setError] = useState(null)
  const [partId, setPartId] = useState(null)
  const [all, setAll] = useState(false)

  useEffect(() => {
    let alive = true
    api.modelGroup(groupId)
      .then((g) => { if (alive) { setGroup(g); setPartId(g.files[0]?.id || null) } })
      .catch((e) => { if (alive) setError(e.message) })
    return () => { alive = false }
  }, [groupId])

  if (error) return <div className="dl-inspector hud-panel"><div className="media-error">{error}</div></div>
  if (!group) return <div className="dl-inspector hud-panel"><div className="dl-inspector-empty">Loading…</div></div>

  const move = async (category) => {
    try {
      await api.moveModelGroup(group.id, category)
      setGroup({ ...group, category, sorted_by: 'jack' })
      onMoved(group.id, category)
    } catch (e) {
      setError(e.message)
    }
  }

  const multi = group.files.length > 1
  const printIds = all ? group.files.map((f) => f.id) : [partId]

  return (
    <div className="dl-inspector hud-panel">
      <div className="dl-inspector-top">
        <span className="dl-inspector-kind">{group.category}</span>
      </div>
      {partId && (
        <Suspense fallback={<div className="dl-model"><div className="dl-model-msg">Loading viewer…</div></div>}>
          <ModelPreview modelId={partId} />
        </Suspense>
      )}
      <h2 className="dl-inspector-title">{group.title}</h2>
      <div className="dl-inspector-meta">{group.parts} {group.parts === 1 ? 'file' : 'files'} · {fmtMB(group.bytes)}</div>
      <div className="dl-inspector-sub">
        {group.folder.startsWith('file:') ? group.root : `${group.root}\\${group.folder.replace(/\//g, '\\')}`}
      </div>

      {multi && (
        <div className="dl-parts">
          <span className="dl-inspector-label">Parts</span>
          <ul className="dl-parts-list">
            {group.files.map((f) => (
              <li key={f.id}>
                <button type="button" className={`dl-part ${f.id === partId ? 'is-on' : ''}`} onClick={() => setPartId(f.id)}>
                  <span className="dl-part-name">{f.part}</span>
                  <span className="dl-part-meta">{[f.variant, f.type.toUpperCase(), `${f.mb} MB`].filter(Boolean).join(' · ')}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

      <label className="dl-print-row dl-shelf-move">
        <span>Shelf</span>
        <select value={group.category} onChange={(e) => move(e.target.value)}>
          {shelves.map((s) => <option key={s.category} value={s.category}>{s.category}</option>)}
        </select>
      </label>
      {group.sorted_by === 'local model' && <div className="dl-inspector-hint">Shelved by the local model — move it if that's wrong.</div>}

      {multi && (
        <div className="dl-print-which">
          <label><input type="radio" checked={!all} onChange={() => setAll(false)} /> This part</label>
          <label><input type="radio" checked={all} onChange={() => setAll(true)} /> All {group.files.length} parts</label>
        </div>
      )}
      <PrintPanel key={`${group.id}:${all ? 'all' : partId}`} modelIds={printIds} />
    </div>
  )
}

export default function ModelShelf({ search }) {
  const [shelves, setShelves] = useState([])
  const [shelf, setShelf] = useState('')
  const [groups, setGroups] = useState([])
  const [total, setTotal] = useState(0)
  const [groupId, setGroupId] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)

  const loadShelves = () => api.modelShelves().then((r) => setShelves(r.shelves)).catch((e) => setError(e.message))
  useEffect(() => { loadShelves() }, [])

  useEffect(() => {
    let alive = true
    setLoading(true)
    setError(null)
    const t = setTimeout(() => {
      api.modelGroups({ category: shelf, search, limit: 600 })
        .then((r) => { if (alive) { setGroups(r.groups); setTotal(r.total) } })
        .catch((e) => { if (alive) setError(e.message) })
        .finally(() => { if (alive) setLoading(false) })
    }, search ? 250 : 0)
    return () => { alive = false; clearTimeout(t) }
  }, [shelf, search])

  const moved = (id, category) => {
    setGroups((prev) => (shelf ? prev.filter((g) => g.id !== id) : prev.map((g) => (g.id === id ? { ...g, category } : g))))
    loadShelves()
  }

  const allCount = shelves.reduce((n, s) => n + s.groups, 0)

  return (
    <>
      <div className="dl-main">
        <div className="dl-shelves">
          <button type="button" className={`chip ${shelf === '' ? 'is-on' : ''}`} onClick={() => setShelf('')}>
            Everything <span className="dl-rail-count">{allCount || ''}</span>
          </button>
          {shelves.filter((s) => s.groups > 0).map((s) => (
            <button key={s.category} type="button" className={`chip ${shelf === s.category ? 'is-on' : ''}`}
                    onClick={() => setShelf(s.category)}>
              {s.category} <span className="dl-rail-count">{s.groups}</span>
            </button>
          ))}
        </div>

        {error && <div className="media-error">{error}</div>}
        {loading && <div className="cc-empty">Loading…</div>}
        {!loading && groups.length === 0 && <div className="media-empty">Nothing on this shelf matches.</div>}
        {!loading && groups.length > 0 && (
          <>
            {total > groups.length && <div className="dl-inspector-hint">Showing {groups.length} of {total} — search to narrow it.</div>}
            <div className="dl-grid">
              {groups.map((g) => (
                <div key={g.id} className={`dl-card ${g.id === groupId ? 'is-selected' : ''}`}>
                  <button type="button" className="dl-card-thumb dl-card-thumb-btn" onClick={() => setGroupId(g.id)}>
                    <span className="dl-card-tag">{g.parts > 1 ? `${g.parts} PARTS` : 'STL'}</span>
                    {!shelf && <span className="dl-card-badge">{g.category}</span>}
                  </button>
                  <button type="button" className="dl-card-body" onClick={() => setGroupId(g.id)}>
                    <span className="dl-card-title" title={g.title}>{g.title}</span>
                    <span className="dl-card-meta">{g.parts} {g.parts === 1 ? 'file' : 'files'} · {fmtMB(g.bytes)}</span>
                  </button>
                </div>
              ))}
            </div>
          </>
        )}
      </div>

      {groupId
        ? <GroupInspector key={groupId} groupId={groupId} shelves={shelves} onMoved={moved} />
        : <div className="dl-inspector hud-panel"><div className="dl-inspector-empty">Pick a model to see its parts, turn it in 3D, and print it.</div></div>}
    </>
  )
}
