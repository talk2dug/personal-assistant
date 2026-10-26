import { Component } from 'react'
import { reportClientError } from '../clientLog'

/**
 * Catches a render crash below it so the rest of the app stays up.
 *
 * Without one, any component that throws unmounts the whole tree and the screen goes
 * to its dark background -- the board, the open section and the conversation all gone
 * at once. Wrapped around each section (SectionModal) and the app root (main.jsx), a
 * crash now shows this card instead, the board keeps running, and the error goes to
 * the web log so it can be fixed.
 */
export default class ErrorBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { error: null }
  }

  static getDerivedStateFromError(error) {
    return { error }
  }

  componentDidCatch(error, info) {
    reportClientError('render', error, `${this.props.name || 'app'}${info?.componentStack?.split('\n').slice(0, 4).join(' <') || ''}`)
  }

  render() {
    if (!this.state.error) return this.props.children
    return (
      <div className="modal-empty" style={{ padding: 24, display: 'grid', gap: 12, justifyItems: 'start' }}>
        <div>Something on this screen crashed{this.props.name ? ` (${this.props.name})` : ''}. Your work is saved.</div>
        <div style={{ opacity: 0.7, fontSize: 12 }}>{String(this.state.error?.message || this.state.error)}</div>
        <div style={{ display: 'flex', gap: 8 }}>
          <button type="button" className="cc-btn" onClick={() => this.setState({ error: null })}>TRY AGAIN</button>
          <button type="button" className="cc-btn" onClick={() => location.reload()}>RELOAD PAGE</button>
        </div>
      </div>
    )
  }
}
