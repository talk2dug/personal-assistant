import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import './printers.css'

/**
 * His print farm (core/printers.py, print_farm.py, print_watch.py): five Kobra 3s, home and
 * office. Each card: what it's doing, the farm job on it and its prep step, the filament loaded,
 * the camera once one is plugged in, the watcher's last look -- and "Bed clear", which is what
 * lets the farm put the next job on it. Below: the queue.
 */

const POLL_MS = 5000
const STATE_LABEL = {
  printing: 'Printing', paused: 'Paused', idle: 'Ready', finished: 'Finished',
  cancelled: 'Cancelled', error: 'Error', offline: 'Offline', starting: 'Starting',
}
const STEP_LABEL = { slicing: 'Slicing', uploading: 'Uploading', levelling: 'Heating & levelling', starting: 'Starting' }

function minutes(m) {
  if (m == null) return null
  const h = Math.floor(m / 60)
  return h ? `${h}h ${m % 60}m` : `${m}m`
}

function shortFile(f) {
  if (!f) return null
  return f.replace(/\.gcode$/i, '').replace(/_(kobra3[a-z0-9_]*|[0-9a-f]{12,16})/gi, '')
}

function Camera({ p, tick }) {
  if (!p.camera || !p.online) return null
  return (
    <a className="prn-cam" href={`/api/cameras/printer-${encodeURIComponent(p.name)}/stream`} target="_blank" rel="noreferrer">
      <img alt={`${p.name} camera`} src={`/api/printers/${encodeURIComponent(p.name)}/snapshot?t=${tick}`} />
    </a>
  )
}

function Watch({ w }) {
  if (!w) return null
  const acted = (w.action || '').split(';').filter(Boolean)
  return (
    <div className={`prn-watch ${acted.length ? 'acted' : ''}`}>
      <span className="prn-watch-label">Camera check</span> {w.summary || '—'}
      {acted.map((a) => <div key={a} className="prn-watch-act">{a.replace(/:/g, ' · ')}</div>)}
    </div>
  )
}

function PrinterCard({ p, tick, materials, onAction, onBedClear, onFilament }) {
  const active = p.state === 'printing' || p.state === 'paused'
  const busy = active || p.job
  return (
    <div className={`prn-card card ${p.online ? '' : 'offline'}`}>
      <div className="prn-head">
        <div>
          <div className="prn-name">{p.name}</div>
          <div className="prn-sub">{(p.location || '').toUpperCase()} · {p.model || 'Kobra 3'}</div>
        </div>
        <span className={`prn-state ${p.state}`}>{STATE_LABEL[p.state] || p.state}</span>
      </div>
      <Camera p={p} tick={tick} />
      {p.job && (
        <div className="prn-job">
          <strong>{p.job.name}</strong>
          {p.job.status === 'preparing' && <span> · {STEP_LABEL[p.job.step] || p.job.step}…</span>}
          {p.job.est_min != null && <span> · est {minutes(p.job.est_min)}</span>}
        </div>
      )}
      {!p.job && p.file && <div className="prn-file" title={p.file}>{shortFile(p.file)}</div>}
      {active && (
        <>
          <div className="prn-bar"><span style={{ width: `${p.progress || 0}%` }} /></div>
          <div className="prn-row">
            <span>{p.progress ?? 0}%</span>
            {p.layer != null && <span>layer {p.layer}{p.layers ? ` / ${p.layers}` : ''}</span>}
            {p.remaining_min != null && <span>{minutes(p.remaining_min)} left</span>}
          </div>
        </>
      )}
      {p.online && (
        <div className="prn-row prn-temps">
          <span>Nozzle {p.nozzle?.temp}°{p.nozzle?.target ? ` → ${p.nozzle.target}°` : ''}</span>
          <span>Bed {p.bed?.temp}°{p.bed?.target ? ` → ${p.bed.target}°` : ''}</span>
          {active && p.flow != null && p.flow !== 1 && <span>Flow {Math.round(p.flow * 100)}%</span>}
        </div>
      )}
      {active && <Watch w={p.watch} />}
      {!p.online && <div className="prn-note">Not reachable{p.last_seen ? ` · last seen ${new Date(p.last_seen).toLocaleString()}` : ''}</div>}
      <div className="prn-farm">
        <label>
          Filament
          <select value={p.filament || ''} onChange={(e) => onFilament(p, e.target.value)}>
            <option value="" disabled>not set</option>
            {materials.map((m) => <option key={m} value={m}>{m.replace('_', ' ')}</option>)}
          </select>
        </label>
        {p.bed_clear
          ? <span className="prn-clear">Bed clear — ready for a job</span>
          : !busy && p.online && <button type="button" className="prn-btn" onClick={() => onBedClear(p)}>Bed clear</button>}
      </div>
      {active && (
        <div className="prn-actions">
          {p.state === 'printing' && <button type="button" className="prn-btn" onClick={() => onAction(p, 'pause')}>Pause</button>}
          {p.state === 'paused' && <button type="button" className="prn-btn" onClick={() => onAction(p, 'resume')}>Resume</button>}
          <button type="button" className="prn-btn danger" onClick={() => onAction(p, 'cancel')}>Cancel</button>
        </div>
      )}
    </div>
  )
}

function Queue({ jobs, materials, onAdd, onDrop }) {
  const [model, setModel] = useState('')
  const [material, setMaterial] = useState('')
  const [quality, setQuality] = useState('standard')
  const [copies, setCopies] = useState(1)
  const [where, setWhere] = useState('any')
  const submit = (e) => {
    e.preventDefault()
    if (!model.trim()) return
    onAdd({ model, material: material || null, quality, copies: Number(copies) || 1, where }).then(() => setModel(''))
  }
  return (
    <section className="prn-queue card">
      <h3 className="prn-group">Queue · {jobs.filter((j) => j.status === 'queued').length} waiting</h3>
      <form className="prn-add" onSubmit={submit}>
        <input placeholder="Model name, library id (lib-175) or file path" value={model} onChange={(e) => setModel(e.target.value)} />
        <select value={material} onChange={(e) => setMaterial(e.target.value)}>
          <option value="">any filament</option>
          {materials.map((m) => <option key={m} value={m}>{m.replace('_', ' ')}</option>)}
        </select>
        <select value={quality} onChange={(e) => setQuality(e.target.value)}>
          {['draft', 'standard', 'fine'].map((q) => <option key={q} value={q}>{q}</option>)}
        </select>
        <input type="number" min="1" max="20" value={copies} onChange={(e) => setCopies(e.target.value)} title="copies" />
        <select value={where} onChange={(e) => setWhere(e.target.value)}>
          {['any', 'home', 'office'].map((w) => <option key={w} value={w}>{w}</option>)}
        </select>
        <button type="submit" className="prn-btn">Queue</button>
      </form>
      {jobs.length === 0 && <p className="prn-note">Nothing queued. Jobs start on their own on a free printer with the right filament once its bed is marked clear.</p>}
      <ul className="prn-jobs">
        {jobs.map((j) => (
          <li key={j.id} className={`prn-jobrow ${j.status}`}>
            <span className="prn-jobname">#{j.id} {j.name}</span>
            <span>{j.material || 'any'} · {j.quality}{j.copies > 1 ? ` · ×${j.copies}` : ''}{j.location !== 'any' ? ` · ${j.location}` : ''}</span>
            <span className="prn-jobstate">{j.status}{j.step ? ` · ${STEP_LABEL[j.step] || j.step}` : ''}{j.printer ? ` · ${j.printer}` : ''}</span>
            {j.error && <span className="prn-joberr">{j.error}</span>}
            {j.status === 'queued' && <button type="button" className="prn-btn small" onClick={() => onDrop(j)}>Remove</button>}
          </li>
        ))}
      </ul>
    </section>
  )
}

export default function Printers() {
  const [list, setList] = useState(null)
  const [materials, setMaterials] = useState([])
  const [jobs, setJobs] = useState([])
  const [error, setError] = useState(null)
  const [tick, setTick] = useState(0)

  const load = useCallback(() => {
    api.printers().then((r) => {
      setList(r.printers); setMaterials(r.materials || []); setError(null); setTick(Date.now())
    }).catch((e) => setError(e.message))
    api.printQueue().then((r) => setJobs(r.jobs)).catch(() => {})
  }, [])
  useEffect(() => {
    load()
    const t = setInterval(load, POLL_MS)
    return () => clearInterval(t)
  }, [load])

  const fail = (e) => setError(e.message)
  const onAction = (p, action) => {
    if (action === 'cancel' && !window.confirm(`Cancel the print on ${p.name}? It can't be resumed.`)) return
    api.printerAction(p.name, action).then(load).catch(fail)
  }
  const onBedClear = (p) => {
    if (!window.confirm(`Is ${p.name}'s bed empty? The next matching job can start on it right away.`)) return
    api.printerBedClear(p.name).then(load).catch(fail)
  }
  const onFilament = (p, m) => api.printerFilament(p.name, m).then(load).catch(fail)
  const onAdd = (job) => api.queuePrint(job).then(load).catch((e) => { fail(e); throw e })
  const onDrop = (j) => api.dropPrintJob(j.id).then(load).catch(fail)

  if (!list) return <p className="prn-intro">{error || 'Asking the printers…'}</p>
  const groups = list.reduce((acc, p) => { (acc[p.location || 'other'] ||= []).push(p); return acc }, {})
  return (
    <div className="prn-page">
      {error && <p className="prn-intro error">{error}</p>}
      {Object.entries(groups).map(([where, ps]) => (
        <section key={where}>
          <h3 className="prn-group">{where} · {ps.filter((p) => p.state === 'printing').length} printing</h3>
          <div className="prn-grid">
            {ps.map((p) => (
              <PrinterCard key={p.name} p={p} tick={tick} materials={materials}
                onAction={onAction} onBedClear={onBedClear} onFilament={onFilament} />
            ))}
          </div>
        </section>
      ))}
      <Queue jobs={jobs} materials={materials} onAdd={onAdd} onDrop={onDrop} />
    </div>
  )
}
