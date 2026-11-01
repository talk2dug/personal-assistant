// Thin fetch wrapper for the FastAPI backend. Session auth is a cookie, so every
// call needs credentials: 'include' (Vite's dev proxy keeps it same-origin locally;
// in production this is served from the same origin as the API, so it's moot there
// but harmless to always include).

class ApiError extends Error {
  constructor(status, body) {
    super(body?.detail || `Request failed (${status})`)
    this.status = status
    this.body = body
  }
}

async function request(path, options = {}) {
  const res = await fetch(path, {
    credentials: 'include',
    headers: options.body ? { 'Content-Type': 'application/json' } : undefined,
    ...options,
  })
  if (!res.ok) {
    let body = null
    try {
      body = await res.json()
    } catch {
      // no JSON body
    }
    throw new ApiError(res.status, body)
  }
  if (res.status === 204) return null
  return res.json()
}

export const api = {
  login: (name, password) =>
    request('/api/login', { method: 'POST', body: JSON.stringify({ name, password }) }),
  logout: () => request('/api/logout', { method: 'POST' }),
  me: () => request('/api/me'),

  // Returns a WAV Blob, not JSON, so it cannot go through request(). This is Jarvis's
  // own voice — the same Speaker the phone and the Pi terminals use — rather than the
  // browser's speechSynthesis, which was a different voice on every browser and OS.
  speak: async (text) => {
    const res = await fetch('/api/chat/say', {
      credentials: 'include',
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    })
    if (!res.ok) throw new ApiError(res.status, null)
    return res.blob()
  },

  chatHistory: () => request('/api/chat/history'),
  sendMessage: (text, image, viewingContext) =>
    request('/api/chat/message', {
      method: 'POST',
      body: JSON.stringify({
        text,
        ...(image ? { image } : {}),
        ...(viewingContext ? { context: viewingContext } : {}),
      }),
    }),
  // FormData, not JSON — must NOT go through request()'s helper, which force-sets
  // Content-Type: application/json; the browser needs to set the multipart boundary itself.
  transcribe: async (audioBlob) => {
    const form = new FormData()
    form.append('audio', audioBlob, 'recording.webm')
    const res = await fetch('/api/chat/transcribe', { method: 'POST', credentials: 'include', body: form })
    if (!res.ok) {
      const body = await res.json().catch(() => null)
      throw new ApiError(res.status, body)
    }
    return res.json()
  },

  agentStatus: () => request('/api/agents/status'),

  // The "needs you" board: what the business team is blocked on. Secrets travel one
  // way -- provideNeed sends a value up, and nothing ever sends one back down.
  // Sorting the checking account into required vs extra.
  spending: ({ since, unreviewed } = {}) => {
    const qs = new URLSearchParams()
    if (since) qs.set('since', since)
    if (unreviewed) qs.set('unreviewed', 'true')
    return request(`/api/spending${qs.toString() ? `?${qs}` : ''}`)
  },
  spendingTransactions: ({ merchant, since, necessity, limit } = {}) => {
    const qs = new URLSearchParams()
    if (merchant) qs.set('merchant', merchant)
    if (since) qs.set('since', since)
    if (necessity) qs.set('necessity', necessity)
    if (limit) qs.set('limit', String(limit))
    return request(`/api/spending/transactions${qs.toString() ? `?${qs}` : ''}`)
  },
  classifyMerchant: (merchant, necessity, note) =>
    request('/api/spending/merchants/classify',
      { method: 'POST', body: JSON.stringify({ merchant, necessity, note }) }),
  classifyTransaction: (eraId, necessity, note) =>
    request(`/api/spending/transactions/${encodeURIComponent(eraId)}/classify`,
      { method: 'POST', body: JSON.stringify({ necessity, note }) }),
  syncSpending: (accountKey) =>
    request('/api/spending/sync',
      { method: 'POST', body: JSON.stringify({ account_key: accountKey || null }) }),

  // One calendar over bills, paydays, tasks, reminders, deadlines and CalDAV.
  agenda: ({ days, backDays, start, end, exclude } = {}) => {
    const qs = new URLSearchParams()
    if (days) qs.set('days', String(days))
    if (backDays != null) qs.set('back_days', String(backDays))
    // An absolute range for the month/week grids; without it the relative window applies.
    if (start) qs.set('start', start)
    if (end) qs.set('end', end)
    // Kinds to leave out, e.g. 'reminder' -- a nudge is not a commitment with a place in
    // the day, and showing both made the schedule read busier than it is.
    if (exclude?.length) qs.set('exclude', [].concat(exclude).join(','))
    return request(`/api/agenda${qs.toString() ? `?${qs}` : ''}`)
  },
  company: () => request('/api/company'),
  // The only write on the company dashboard. Jack approves nothing going UP;
  // this is how something comes down, and the reason is what the team learns from.
  retractProduct: (listing_id, reason) =>
    request('/api/company/retract', { method: 'POST', body: JSON.stringify({ listing_id, reason }) }),
  needs: () => request('/api/needs'),
  provideNeed: (id, value) =>
    request(`/api/needs/${id}/provide`, { method: 'POST', body: JSON.stringify({ value }) }),
  setNeedStatus: (id, status, note) =>
    request(`/api/needs/${id}/status`, { method: 'POST', body: JSON.stringify({ status, note }) }),
  setBusinessTaskStatus: (id, status) =>
    request(`/api/needs/tasks/${id}/status`, { method: 'POST', body: JSON.stringify({ status }) }),

  cryptoDashboard: () => request('/api/crypto/dashboard'),

  scheduleReminders: (scope) => request(`/api/schedule/reminders${scope ? `?scope=${scope}` : ''}`),
  createReminder: (reminder) =>
    request('/api/schedule/reminders', { method: 'POST', body: JSON.stringify(reminder) }),
  deleteReminder: (id) => request(`/api/schedule/reminders/${id}`, { method: 'DELETE' }),
  schedulePlaces: () => request('/api/schedule/places'),
  createPlace: (place) => request('/api/schedule/places', { method: 'POST', body: JSON.stringify(place) }),
  deletePlace: (id) => request(`/api/schedule/places/${id}`, { method: 'DELETE' }),

  weatherNow: (forecastType = 'daily') => request(`/api/weather?forecast_type=${forecastType}`),

  personalProjects: (status) => request(`/api/personal/projects${status ? `?status=${status}` : ''}`),
  createPersonalProject: (project) =>
    request('/api/personal/projects', { method: 'POST', body: JSON.stringify(project) }),
  updatePersonalProject: (id, patch) =>
    request(`/api/personal/projects/${id}`, { method: 'PUT', body: JSON.stringify(patch) }),
  personalTasks: ({ status, projectId } = {}) => {
    const params = new URLSearchParams()
    if (status) params.set('status', status)
    if (projectId != null) params.set('project_id', projectId)
    const qs = params.toString()
    return request(`/api/personal/tasks${qs ? `?${qs}` : ''}`)
  },
  createPersonalTask: (task) =>
    request('/api/personal/tasks', { method: 'POST', body: JSON.stringify(task) }),
  updatePersonalTask: (id, patch) =>
    request(`/api/personal/tasks/${id}`, { method: 'PUT', body: JSON.stringify(patch) }),
  // status is optional -- the dashboard's Active Work panel asks for 'requested' only
  // (still in flight); Tasks.jsx asks for everything so it can show recent findings too.
  personalResearch: (limit = 10, status) =>
    request(`/api/personal/research?limit=${limit}${status ? `&status=${status}` : ''}`),
  requestPersonalResearch: (research) =>
    request('/api/personal/research', { method: 'POST', body: JSON.stringify(research) }),

  groceryCart: () => request('/api/grocery/cart'),
  clearGroceryCart: () => request('/api/grocery/cart/clear', { method: 'POST' }),
  searchGroceryStores: (zipCode) =>
    request(`/api/grocery/stores${zipCode ? `?zip_code=${zipCode}` : ''}`),
  preferredGroceryStore: () => request('/api/grocery/stores/preferred'),
  setPreferredStore: (locationId) =>
    request('/api/grocery/stores/preferred', { method: 'POST', body: JSON.stringify({ location_id: locationId }) }),
  proposeRecipe: (recipe) =>
    request('/api/grocery/recipe/propose', { method: 'POST', body: JSON.stringify(recipe) }),
  confirmRecipe: (items) =>
    request('/api/grocery/recipe/confirm', { method: 'POST', body: JSON.stringify({ items }) }),

  // Credit.jsx and web/src/components/credit/* -- the backend (routes/credit.py) and
  // these components were both built and working, but nothing ever bound them together
  // here, so the page crashed the instant it mounted (api.creditScores is not a
  // function). Found and fixed while wiring up Email, since it's the same page-registry
  // gap the Email page itself needed filling in.
  creditScores: (bureau) => request(`/api/credit/scores${bureau ? `?bureau=${bureau}` : ''}`),
  addCreditScore: (entry) => request('/api/credit/scores', { method: 'POST', body: JSON.stringify(entry) }),
  deleteCreditScore: (id) => request(`/api/credit/scores/${id}`, { method: 'DELETE' }),
  creditDisputes: ({ status, bureau } = {}) => {
    const params = new URLSearchParams()
    if (status) params.set('status', status)
    if (bureau) params.set('bureau', bureau)
    const qs = params.toString()
    return request(`/api/credit/disputes${qs ? `?${qs}` : ''}`)
  },
  createDispute: (dispute) => request('/api/credit/disputes', { method: 'POST', body: JSON.stringify(dispute) }),
  updateDispute: (id, patch) => request(`/api/credit/disputes/${id}`, { method: 'PUT', body: JSON.stringify(patch) }),
  disputeLetters: (disputeId) => request(`/api/credit/disputes/${disputeId}/letters`),
  draftDisputeLetter: (disputeId, letter) =>
    request(`/api/credit/disputes/${disputeId}/letters/draft`, { method: 'POST', body: JSON.stringify(letter) }),
  mailDisputeLetter: (letterId, expectedCost) =>
    request(`/api/credit/letters/${letterId}/mail`, { method: 'POST', body: JSON.stringify({ expected_cost: expectedCost }) }),
  trackDisputeLetter: (letterId) => request(`/api/credit/letters/${letterId}/track`, { method: 'POST' }),

  listEmails: (folder = 'INBOX', limit = 20, query) => {
    const params = new URLSearchParams({ folder, limit: String(limit) })
    if (query) params.set('query', query)
    return request(`/api/email/messages?${params.toString()}`)
  },
  readEmail: (uid, folder = 'INBOX') =>
    request(`/api/email/messages/${encodeURIComponent(uid)}?folder=${encodeURIComponent(folder)}`),
  sendEmail: (to, subject, body) =>
    request('/api/email/send', { method: 'POST', body: JSON.stringify({ to, subject, body }) }),
  markEmailRead: (uid, folder = 'INBOX') =>
    request(`/api/email/messages/${encodeURIComponent(uid)}/read?folder=${encodeURIComponent(folder)}`, { method: 'POST' }),
  archiveEmail: (uid, folder = 'INBOX') =>
    request(`/api/email/messages/${encodeURIComponent(uid)}/archive?folder=${encodeURIComponent(folder)}`, { method: 'POST' }),
  deleteEmail: (uid, folder = 'INBOX') =>
    request(`/api/email/messages/${encodeURIComponent(uid)}/delete?folder=${encodeURIComponent(folder)}`, { method: 'POST' }),
  mailJunkLog: (limit = 50) => request(`/api/email/junk-log?limit=${limit}`),
  mailBills: (limit = 50, status) => {
    const params = new URLSearchParams({ limit: String(limit) })
    if (status) params.set('status', status)
    return request(`/api/email/bills?${params.toString()}`)
  },
  mailImportance: (limit = 50, status) => {
    const params = new URLSearchParams({ limit: String(limit) })
    if (status) params.set('status', status)
    return request(`/api/email/importance?${params.toString()}`)
  },

  // One aggregated read for the Command Center board -- see routes/command_center.py
  // for why the cheap panels travel together instead of one endpoint each.
  commandCenter: () => request('/api/command-center/snapshot'),

  // The business team's work grouped by the product it belongs to, rather than as a
  // flat queue of unrelated approvals -- see routes/pipelines.py.
  pipelines: (market) => request(`/api/pipelines${market ? `?market=${market}` : ''}`),
  pipeline: (id) => request(`/api/pipelines/${id}`),
  setPipelineMarket: (id, market) =>
    request(`/api/pipelines/${id}/market`, { method: 'PUT', body: JSON.stringify({ market }) }),

  activeWork: () => request('/api/active-work'),
  sshHostsStatus: () => request('/api/infra/ssh-hosts'),
  // Network section: recorded host checks + Omada devices/clients + ops plans, joined.
  // Reads jarvis.db only (see core/network_overview.py), so it never waits on a dead box.
  infraNetwork: () => request('/api/infra/network'),

  // RF / Around the house -- the jarvishackrf sensor node's street picture. The dashboard
  // is a cheap cached read; refresh re-polls the Pi over SSH; labelDevice names a
  // transmitter as Jack's own (rf_sensorctl label, run on the node). See routes/rf.py.
  rfDashboard: () => request('/api/rf/dashboard'),
  rfRefresh: () => request('/api/rf/refresh', { method: 'POST' }),
  rfLabelDevice: (device) =>
    request('/api/rf/devices/label', { method: 'POST', body: JSON.stringify(device) }),

  kitchenRecipes: (query) => request(`/api/kitchen/recipes${query ? `?query=${encodeURIComponent(query)}` : ''}`),
  createRecipe: (recipe) => request('/api/kitchen/recipes', { method: 'POST', body: JSON.stringify(recipe) }),
  getRecipe: (id) => request(`/api/kitchen/recipes/${id}`),
  updateRecipe: (id, patch) => request(`/api/kitchen/recipes/${id}`, { method: 'PUT', body: JSON.stringify(patch) }),
  deleteRecipe: (id) => request(`/api/kitchen/recipes/${id}`, { method: 'DELETE' }),
  // FormData, not JSON — same reasoning as transcribe above.
  recipeFromPhoto: async (file) => {
    const form = new FormData()
    form.append('photo', file, file.name)
    const res = await fetch('/api/kitchen/recipes/from-photo', { method: 'POST', credentials: 'include', body: form })
    if (!res.ok) {
      const body = await res.json().catch(() => null)
      throw new ApiError(res.status, body)
    }
    return res.json()
  },

  kitchenInventory: (status) => request(`/api/kitchen/inventory${status ? `?status=${status}` : ''}`),
  upsertInventoryItem: (item) => request('/api/kitchen/inventory', { method: 'POST', body: JSON.stringify(item) }),
  deleteInventoryItem: (id) => request(`/api/kitchen/inventory/${id}`, { method: 'DELETE' }),
  // FormData, not JSON — same reasoning as recipeFromPhoto above. `item` is optional: pass
  // the already-known item name when this is a recount of an existing row.
  inventoryFromPhoto: async (file, item) => {
    const form = new FormData()
    form.append('photo', file, file.name)
    const qs = item ? `?item=${encodeURIComponent(item)}` : ''
    const res = await fetch(`/api/kitchen/inventory/from-photo${qs}`, { method: 'POST', credentials: 'include', body: form })
    if (!res.ok) {
      const body = await res.json().catch(() => null)
      throw new ApiError(res.status, body)
    }
    return res.json()
  },
  recordPurchases: (items, reason) =>
    request('/api/kitchen/purchases', { method: 'POST', body: JSON.stringify({ items, reason }) }),
  purchaseFromReceipt: async (file) => {
    const form = new FormData()
    form.append('photo', file, file.name)
    const res = await fetch('/api/kitchen/purchases/from-receipt', { method: 'POST', credentials: 'include', body: form })
    if (!res.ok) {
      const body = await res.json().catch(() => null)
      throw new ApiError(res.status, body)
    }
    return res.json()
  },

  currentMealPlan: () => request('/api/kitchen/meal-plan/current'),

  shoppingList: (status = 'pending') => request(`/api/kitchen/shopping-list?status=${status}`),
  addToShoppingList: (item, quantityHint) =>
    request('/api/kitchen/shopping-list', { method: 'POST', body: JSON.stringify({ item, quantity_hint: quantityHint }) }),
  removeFromShoppingList: (item) => request(`/api/kitchen/shopping-list/${encodeURIComponent(item)}`, { method: 'DELETE' }),
  markShoppingListItemPurchased: (item) =>
    request(`/api/kitchen/shopping-list/${encodeURIComponent(item)}/purchased`, { method: 'POST' }),

  reviewItems: (status = 'pending') => request(`/api/review/items?status=${status}`),
  reviewItem: (itemId) => request(`/api/review/items/${itemId}`),
  decideReview: (id, decision) =>
    request(`/api/review/items/${id}/decide`, { method: 'POST', body: JSON.stringify(decision) }),

  // Drive inventory: every folder on every drive, with category tags. See routes/inventory.py.
  inventoryOverview: () => request('/api/inventory/overview'),
  inventoryFolder: (id) => request(`/api/inventory/folders/${id}`),
  inventorySearch: (q) => request(`/api/inventory/search?q=${encodeURIComponent(q)}`),
  inventoryPlan: () => request('/api/inventory/plan'),
  inventoryPlanRebuild: () => request('/api/inventory/plan/rebuild', { method: 'POST' }),
  inventoryPlanUnits: (g) => request(`/api/inventory/plan/units?section=${encodeURIComponent(g.section)}` +
    `&bucket=${encodeURIComponent(g.bucket)}&source_volume_id=${g.source_volume_id}`),
  inventoryPlanStatus: (status, target) =>
    request('/api/inventory/plan/status', { method: 'POST', body: JSON.stringify({ status, ...target }) }),
  inventoryTag: (id, category) =>
    request(`/api/inventory/folders/${id}/tag`, { method: 'POST', body: JSON.stringify({ category }) }),
  mediaSummary: () => request('/api/media/summary'),
  mediaHosts: () => request('/api/media/hosts'),
  mediaFolders: ({ minFiles = 1, kind = '', decision = '', limit = 500, offset = 0 } = {}) =>
    request(`/api/media/folders?min_files=${minFiles}&kind=${kind}&decision=${decision}` +
            `&limit=${limit}&offset=${offset}`),
  decideMediaFolder: (id, decision, notes = '') =>
    request(`/api/media/folders/${id}/decide`, {
      method: 'POST', body: JSON.stringify({ decision, notes }),
    }),
  decideMediaFoldersBulk: (ids, decision) =>
    request('/api/media/folders/decide-bulk', {
      method: 'POST', body: JSON.stringify({ ids, decision }),
    }),
  mediaCollection: () => request('/api/media/collection'),
  mediaArchives: (unreadable = false) =>
    request(`/api/media/archives?unreadable=${unreadable}`),
  mediaDuplicates: () => request('/api/media/duplicates'),

  // The Design Library: everything that isn't the drive-scan triage above. 'design' routes
  // to design_assets.py under the hood, every other category to library_assets.py's shared
  // table -- the split is a backend detail the frontend never has to know about.
  libraryAssets: ({ category = '', status = '', search = '', limit = 100, offset = 0 } = {}) =>
    request(`/api/library/assets?${new URLSearchParams({
        ...(category ? { category } : {}),
        ...(status ? { status } : {}),
        ...(search ? { search } : {}),
        limit, offset,
      })}`),
  libraryCategories: () => request('/api/library/categories'),
  queuePrint: (job) => request('/api/printers/queue', { method: 'POST', body: JSON.stringify(job) }),
  printerBedClear: (name) => request(`/api/printers/${encodeURIComponent(name)}/bed-clear`, { method: 'POST' }),
  printers: () => request('/api/printers'),
  // His 3D library: shelves (categories) of groups (project folders -- a multi-part print is one group).
  modelShelves: () => request('/api/library/models/shelves'),
  modelGroups: ({ category = '', search = '', limit = 300 } = {}) =>
    request(`/api/library/models/groups?${new URLSearchParams({ category, search, limit })}`),
  modelGroup: (id) => request(`/api/library/models/groups/${encodeURIComponent(id)}`),
  moveModelGroup: (id, category) => request(`/api/library/models/groups/${encodeURIComponent(id)}/category`,
    { method: 'POST', body: JSON.stringify({ category }) }),
  addLibraryAsset: (asset) =>
    request('/api/library/assets', { method: 'POST', body: JSON.stringify(asset) }),
  decideLibraryAsset: (id, category, status) =>
    request(`/api/library/assets/${id}/decide`, {
      method: 'POST', body: JSON.stringify({ category, status }),
    }),
  decideLibraryAssetsBulk: (ids, category, status) =>
    request('/api/library/assets/decide-bulk', {
      method: 'POST', body: JSON.stringify({ ids, category, status }),
    }),
  generateMockup: (designAssetId, prompt) =>
    request('/api/library/mockups/generate', {
      method: 'POST', body: JSON.stringify({ design_asset_id: designAssetId, prompt }),
    }),

  financeSummary: () => request('/api/finance/summary'),
  financeProjection: (horizonDays = 180) =>
    request(`/api/finance/projection?horizon_days=${horizonDays}`),
  financeCalendar: (start, end) =>
    request(`/api/finance/calendar?start=${start}&end=${end}`),
  listGoals: () => request('/api/finance/goals'),
  createGoal: (goal) =>
    request('/api/finance/goals', { method: 'POST', body: JSON.stringify(goal) }),
  updateGoal: (id, patch) =>
    request(`/api/finance/goals/${id}`, { method: 'PUT', body: JSON.stringify(patch) }),
  deleteGoal: (id) => request(`/api/finance/goals/${id}`, { method: 'DELETE' }),

  financeSpending: (period = 'this_month') => request(`/api/finance/spending?period=${period}`),
  listBudgets: () => request('/api/finance/budgets'),
  createBudget: (budget) =>
    request('/api/finance/budgets', { method: 'POST', body: JSON.stringify(budget) }),
  deleteBudget: (id) => request(`/api/finance/budgets/${id}`, { method: 'DELETE' }),

  listRecurring: () => request('/api/finance/recurring'),
  createManualRecurring: (charge) =>
    request('/api/finance/recurring/manual', { method: 'POST', body: JSON.stringify(charge) }),
  deleteManualRecurring: (id) => request(`/api/finance/recurring/manual/${id}`, { method: 'DELETE' }),
  setEraRecurringExcluded: (chargeKey, excluded) =>
    request(`/api/finance/recurring/era/${encodeURIComponent(chargeKey)}`, {
      method: 'PUT',
      body: JSON.stringify({ excluded }),
    }),

  financeSafeToSpend: () => request('/api/finance/safe-to-spend'),
  financeSafetyBuffer: () => request('/api/finance/safety-buffer'),
  setFinanceSafetyBuffer: (safetyBuffer) =>
    request('/api/finance/safety-buffer', { method: 'PUT', body: JSON.stringify({ safety_buffer: safetyBuffer }) }),
  financeInsights: () => request('/api/finance/insights'),

  // What has to be settled by a human before any plan is worth making, and the planner's
  // own headline action. Separate calls because they answer different questions: one is a
  // queue of work, the other is the single thing to do first.
  // The day planner. One GET for the whole plan: the three answers are related, and
  // fetching them separately lets the page render a plan that contradicts itself.
  dayPlan: (onDate, track) => request('/api/day'
    + (onDate || track ? `?${new URLSearchParams({
        ...(onDate ? { on_date: onDate } : {}),
        ...(track ? { track } : {}),
      })}` : '')),
  pickForDay: (taskId, onDate) =>
    request(`/api/day/pick/${taskId}`, { method: 'POST', body: JSON.stringify({ on_date: onDate }) }),
  unpickForDay: (taskId, onDate) =>
    request(`/api/day/pick/${taskId}${onDate ? `?on_date=${onDate}` : ''}`, { method: 'DELETE' }),
  logRhythm: (rhythmId, state, onDate) =>
    request(`/api/day/rhythm/${rhythmId}/log`, {
      method: 'POST', body: JSON.stringify({ state, on_date: onDate }),
    }),
  clearRhythmLog: (rhythmId, onDate) =>
    request(`/api/day/rhythm/${rhythmId}/log${onDate ? `?on_date=${onDate}` : ''}`,
            { method: 'DELETE' }),

  // The week strip and tomorrow's brief -- both relative to a date, both read-only.
  weekShape: (start, days) => request('/api/day/week'
    + (start || days ? `?${new URLSearchParams({
        ...(start ? { start } : {}),
        ...(days ? { days } : {}),
      })}` : '')),
  tomorrowBrief: (onDate) => request('/api/day/brief' + (onDate ? `?on_date=${onDate}` : '')),

  // The quick-capture inbox: jot it down now, sort it into a real task later.
  dayCapture: (onDate, unsortedOnly) => request('/api/day/capture'
    + `?${new URLSearchParams({
        ...(onDate ? { on_date: onDate } : {}),
        ...(unsortedOnly ? { unsorted_only: 'true' } : {}),
      })}`),
  addCapture: (text, onDate) =>
    request('/api/day/capture', { method: 'POST', body: JSON.stringify({ text, on_date: onDate }) }),
  sortCapture: (captureId, taskId) =>
    request(`/api/day/capture/${captureId}/sort`, { method: 'POST', body: JSON.stringify({ task_id: taskId }) }),
  deleteCapture: (captureId) => request(`/api/day/capture/${captureId}`, { method: 'DELETE' }),

  // A dated scratchpad -- about the day, not about any one task.
  dayNotes: (onDate) => request('/api/day/notes' + (onDate ? `?on_date=${onDate}` : '')),
  addDayNote: (text, onDate) =>
    request('/api/day/notes', { method: 'POST', body: JSON.stringify({ text, on_date: onDate }) }),
  deleteDayNote: (noteId) => request(`/api/day/notes/${noteId}`, { method: 'DELETE' }),

  // A task's own checklist and its history.
  taskSteps: (taskId) => request(`/api/day/tasks/${taskId}/steps`),
  addTaskStep: (taskId, text) =>
    request(`/api/day/tasks/${taskId}/steps`, { method: 'POST', body: JSON.stringify({ text }) }),
  toggleTaskStep: (taskId, stepId, done) =>
    request(`/api/day/tasks/${taskId}/steps/${stepId}/toggle`, { method: 'POST', body: JSON.stringify({ done }) }),
  deleteTaskStep: (taskId, stepId) =>
    request(`/api/day/tasks/${taskId}/steps/${stepId}`, { method: 'DELETE' }),
  taskHistory: (taskId) => request(`/api/day/tasks/${taskId}/history`),

  // The whole credit picture in one call: the answers are related -- a dispute deadline
  // changes what is worth doing this week -- and fetching them apart lets the page show
  // something that disagrees with itself mid-load.
  // Report import is multipart, so it bypasses `request` (which sets a JSON content
  // type). credentials: 'include' is what keeps the session cookie on the upload.
  importCreditReport: async (file, { bureau, pulledOn } = {}) => {
    const form = new FormData()
    form.append('file', file)
    if (bureau) form.append('bureau', bureau)
    if (pulledOn) form.append('pulled_on', pulledOn)
    const res = await fetch('/api/credit/reports/import', {
      method: 'POST', credentials: 'include', body: form,
    })
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || 'import failed')
    return res.json()
  },
  creditProgress: () => request('/api/credit/reports/progress'),
  creditPicture: () => request('/api/credit/picture'),
  updateRecommendation: (id, patch) =>
    request(`/api/credit/recommendations/${id}`, { method: 'PUT', body: JSON.stringify(patch) }),
  recommendationToTask: (id) =>
    request(`/api/credit/recommendations/${id}/task`, { method: 'POST' }),

  financeReconcile: () => request('/api/finance/reconcile'),
  financePlanner: () => request('/api/finance/planner'),
  mergeDebts: (keepId, mergeIds, note) =>
    request('/api/debts/merge', {
      method: 'POST',
      body: JSON.stringify({ keep_id: keepId, merge_ids: mergeIds, note }),
    }),
  financeNetWorth: () => request('/api/finance/net-worth'),

  // Debts. listDebts defaults to tracked-only: a debt the mail sweep found in his history
  // is a PROPOSAL until he confirms it, and must never be shown as money he owes.
  listDebts: ({ status, includeProposed } = {}) => {
    const params = new URLSearchParams()
    if (status) params.set('status', status)
    if (includeProposed) params.set('include_proposed', 'true')
    const qs = params.toString()
    return request(`/api/debts${qs ? `?${qs}` : ''}`)
  },
  debtSummary: () => request('/api/debts/summary'),
  debtProposals: () => request('/api/debts/proposals'),
  debtSweepStatus: () => request('/api/debts/sweep-status'),
  createDebt: (debt) => request('/api/debts', { method: 'POST', body: JSON.stringify(debt) }),
  updateDebt: (id, patch) =>
    request(`/api/debts/${id}`, { method: 'PUT', body: JSON.stringify(patch) }),
  setDebtPriority: (id, priority) =>
    request(`/api/debts/${id}/priority`, { method: 'PUT', body: JSON.stringify({ priority }) }),
  debtObservations: (id) => request(`/api/debts/${id}/observations`),
  addDebtObservation: (id, observation) =>
    request(`/api/debts/${id}/observations`, { method: 'POST', body: JSON.stringify(observation) }),
  resolveDebtProposal: (id, verdict, note) =>
    request(`/api/debts/${id}/resolve`, { method: 'POST', body: JSON.stringify({ verdict, note }) }),
}

export { ApiError }
