// Sends a browser-side failure to the web log (assistant/web/routes/client_log.py), so a
// screen that went black leaves a stack trace on the server. Fire-and-forget: reporting
// must never itself throw, and a burst of the same error is sent once.
const sent = new Set()

export function reportClientError(kind, error, where = '') {
  try {
    const message = String(error?.message || error || 'unknown error')
    const key = `${kind}|${message}|${where}`
    if (sent.has(key) || sent.size > 50) return
    sent.add(key)
    fetch('/api/client-error', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kind, message, where, stack: String(error?.stack || ''), url: location.href }),
      keepalive: true,
    }).catch(() => {})
  } catch {
    // nothing to do -- the report is best effort
  }
}

export function installGlobalErrorReporting() {
  window.addEventListener('error', (e) => reportClientError('window', e.error || e.message, `${e.filename}:${e.lineno}`))
  window.addEventListener('unhandledrejection', (e) => reportClientError('promise', e.reason))
}
