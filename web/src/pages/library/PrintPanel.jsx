import { useEffect, useState } from 'react'
import { api } from '../../api'

/**
 * Print a library file on the farm (print_farm.add_job through /api/printers/queue). Filament is
 * left to the farm: a pinned job uses what that printer has loaded, an unpinned one goes to any
 * free printer. Nothing starts until he says the bed is clear -- so when the printer he picked
 * isn't marked clear, the button to say so is right here. Several models (every part of a
 * multi-part print) queue as one job each, all with the same settings.
 */
const QUALITIES = ['draft', 'standard', 'fine']
const ADHESION = [['', 'my default'], ['auto', 'auto'], ['brim', 'brim'], ['skirt', 'skirt'], ['none', 'none']]
const SUPPORTS = [['', 'my default'], ['auto', 'auto'], ['off', 'off'], ['plate', 'from the plate'], ['everywhere', 'everywhere']]

export default function PrintPanel({ modelIds }) {
  const [fleet, setFleet] = useState([])
  const [printer, setPrinter] = useState('')
  const [copies, setCopies] = useState(1)
  const [quality, setQuality] = useState('standard')
  const [adhesion, setAdhesion] = useState('')
  const [supports, setSupports] = useState('')
  const [busy, setBusy] = useState(false)
  const [jobs, setJobs] = useState(null)
  const [error, setError] = useState(null)

  const loadFleet = () => api.printers().then((r) => setFleet(r.printers || [])).catch(() => {})
  useEffect(() => { loadFleet() }, [])

  const chosen = fleet.find((p) => p.name === printer)

  const queue = async () => {
    setBusy(true)
    setError(null)
    try {
      const settings = {}
      if (adhesion) settings.adhesion = adhesion
      if (supports) settings.supports = supports
      const queued = []
      for (const model of modelIds) {
        queued.push(await api.queuePrint({
          model, copies: Number(copies) || 1, quality,
          printer: printer || null, settings: Object.keys(settings).length ? settings : null,
        }))
      }
      setJobs(queued)
      loadFleet()
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

  const markClear = async (name) => {
    setBusy(true)
    try {
      await api.printerBedClear(name)
      await loadFleet()
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

  const label = (p) => [
    p.name,
    p.location,
    p.filament,
    p.online === false || p.state === 'offline' ? 'offline' : (p.job ? 'busy' : (p.bed_clear ? 'bed clear' : 'bed not clear')),
  ].filter(Boolean).join(' · ')

  const clearBeds = fleet.filter((p) => p.bed_clear && !p.job && p.state !== 'offline')

  return (
    <div className="dl-print">
      <span className="dl-inspector-label">Print it</span>
      <label className="dl-print-row">
        <span>Printer</span>
        <select value={printer} onChange={(e) => setPrinter(e.target.value)}>
          <option value="">Any that fits</option>
          {fleet.map((p) => <option key={p.name} value={p.name}>{label(p)}</option>)}
        </select>
      </label>
      <label className="dl-print-row">
        <span>Copies</span>
        <input type="number" min="1" max="50" value={copies} onChange={(e) => setCopies(e.target.value)} />
      </label>
      <label className="dl-print-row">
        <span>Quality</span>
        <select value={quality} onChange={(e) => setQuality(e.target.value)}>
          {QUALITIES.map((q) => <option key={q} value={q}>{q}</option>)}
        </select>
      </label>
      <label className="dl-print-row">
        <span>Adhesion</span>
        <select value={adhesion} onChange={(e) => setAdhesion(e.target.value)}>
          {ADHESION.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
        </select>
      </label>
      <label className="dl-print-row">
        <span>Supports</span>
        <select value={supports} onChange={(e) => setSupports(e.target.value)}>
          {SUPPORTS.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
        </select>
      </label>

      <div className="dl-inspector-actions">
        <button type="button" disabled={busy} onClick={queue}>
          {busy ? 'Working…' : `Print${modelIds.length > 1 ? ` ${modelIds.length} parts` : ''}${printer ? ` on ${printer}` : ''}`}
        </button>
      </div>

      {error && <div className="dl-model-msg is-error">{error}</div>}
      {jobs && (
        <div className="dl-print-done">
          Queued as {jobs.length > 1 ? 'jobs' : 'job'} {jobs.map((j) => `#${j.id}`).join(', ')}{jobs[0]?.pin ? ` on ${jobs[0].pin}` : ''}.
          {chosen && !chosen.bed_clear && !chosen.job && (
            <div className="dl-inspector-actions">
              <button type="button" disabled={busy} onClick={() => markClear(chosen.name)}>
                {chosen.name}'s bed is clear — start it
              </button>
            </div>
          )}
          {chosen && chosen.bed_clear && <div className="dl-inspector-hint">Its bed is marked clear, so it starts within a minute.</div>}
          {chosen && chosen.job && <div className="dl-inspector-hint">{chosen.name} is busy — it starts there after the current print.</div>}
          {!chosen && (
            <div className="dl-inspector-hint">
              {clearBeds.length
                ? `It starts on the first free printer with a clear bed (${clearBeds.map((p) => p.name).join(', ')}).`
                : 'No printer has its bed marked clear yet — pick one above, or mark a bed clear on the Printers page.'}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
