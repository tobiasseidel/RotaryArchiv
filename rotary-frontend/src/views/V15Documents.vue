<script setup>
import { ref, onMounted, onBeforeUnmount, computed, watch } from 'vue'
import { useAdminStore } from '@/stores/admin'
import AdminLayout from '@/components/AdminLayout.vue'
import { viewerLocation } from '@/composables/useViewerContext'

const adminStore = useAdminStore()

const statusFilter = ref(null)
const searchText = ref('')
// Tabelle ist der Standard: die Filmstrip-Ansicht laedt Seitenlisten und
// viele Preview-Bilder nach und ist dafuer gedacht, bewusst angeschaltet
// zu werden (dort jetzt sichtbarkeitsbasiert + mit fester Parallelitaet).
const viewMode = ref('table') // 'table' | 'filmstrip'
const docPages = ref({})
const loadingPages = ref({})

const statusOptions = [
  { value: null, label: 'Alle' },
  { value: 'uploaded', label: 'Hochgeladen' },
  { value: 'ocr_pending', label: 'OCR ausstehend' },
  { value: 'ocr_done', label: 'OCR fertig' },
  { value: 'review_pending', label: 'Review ausstehend' },
  { value: 'reviewed', label: 'Reviewed' },
  { value: 'classified', label: 'Klassifiziert' },
  { value: 'annotated', label: 'Annotiert' },
  { value: 'published', label: 'Veröffentlicht' }
]

onMounted(async () => {
  await loadDocuments()
})

async function loadDocuments() {
  await adminStore.fetchDocuments({ limit: 500, status_filter: statusFilter.value })
}

const filteredDocs = computed(() => {
  if (!searchText.value) return adminStore.documents
  const q = searchText.value.toLowerCase()
  return adminStore.documents.filter(d =>
    d.filename.toLowerCase().includes(q) ||
    (d.title && d.title.toLowerCase().includes(q))
  )
})

const statusLabel = {
  uploaded: 'Hochgeladen',
  ocr_pending: 'OCR ausstehend',
  ocr_done: 'OCR fertig',
  review_pending: 'Review ausstehend',
  reviewed: 'Reviewed',
  classified: 'Klassifiziert',
  annotated: 'Annotiert',
  published: 'Veröffentlicht'
}

function getStatusClass(status) {
  const map = {
    uploaded: 'status-neutral',
    ocr_pending: 'status-warning',
    ocr_done: 'status-info',
    review_pending: 'status-warning',
    reviewed: 'status-success',
    classified: 'status-success',
    annotated: 'status-success',
    published: 'status-published'
  }
  return map[status] || 'status-neutral'
}

// Seitenlisten nur sichtbarer Filmstrip-Zeilen laden, mit begrenzter
// Parallelitaet und Abbruch beim Verlassen der Seite. Vorher wurden fuer
// ALLE Dokumente gleichzeitig Seitenlisten und hunderte Preview-Bilder
// angefordert -- das hat den Backend-Threadpool blockiert.
const MAX_PARALLEL_PAGE_LOADS = 3
// Pro Zeile zunaechst nur wenige Thumbnails rendern: die Zeilen sind
// horizontale Scroll-Container, in denen Chrome trotz loading="lazy"
// sofort alle sichtbaren Bilder einer Zeile anfordert. Bei 13 sichtbaren
// Zeilen waren das sonst >200 Preview-Requests auf einmal.
const FILMSTRIP_PREVIEW_COUNT = 6
const expandedDocs = ref({})
const pendingControllers = new Set()
const loadQueue = []
const queuedIds = new Set()
const activeLoads = new Set()
let rowObserver = null
const observedRows = new Map()
let disposed = false

async function loadDocPages(docId) {
  if (docPages.value[docId] || loadingPages.value[docId]) return
  loadingPages.value[docId] = true
  const controller = new AbortController()
  pendingControllers.add(controller)
  try {
    const res = await fetch(`/api/pages/document/${docId}`, {
      credentials: 'include',
      signal: controller.signal
    })
    if (res.ok) {
      const data = await res.json()
      docPages.value[docId] = data.pages || []
    } else {
      docPages.value[docId] = []
    }
  } catch (e) {
    if (e?.name !== 'AbortError') docPages.value[docId] = []
  } finally {
    pendingControllers.delete(controller)
    loadingPages.value[docId] = false
  }
}

function runLoadQueue() {
  if (disposed) return
  while (activeLoads.size < MAX_PARALLEL_PAGE_LOADS && loadQueue.length) {
    const docId = loadQueue.shift()
    queuedIds.delete(docId)
    if (docPages.value[docId] || loadingPages.value[docId]) continue
    activeLoads.add(docId)
    loadDocPages(docId).finally(() => {
      activeLoads.delete(docId)
      runLoadQueue()
    })
  }
}

function enqueueDocPages(docId) {
  if (
    disposed ||
    docPages.value[docId] ||
    loadingPages.value[docId] ||
    queuedIds.has(docId)
  ) return
  queuedIds.add(docId)
  loadQueue.push(docId)
  runLoadQueue()
}

function ensureRowObserver() {
  if (rowObserver || typeof IntersectionObserver === 'undefined') return
  rowObserver = new IntersectionObserver(
    entries => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue
        const docId = Number(entry.target.dataset.docId)
        if (docId) enqueueDocPages(docId)
      }
    },
    { rootMargin: '0px' }
  )
}

function pagesForDoc(docId) {
  const all = docPages.value[docId] || []
  return expandedDocs.value[docId] ? all : all.slice(0, FILMSTRIP_PREVIEW_COUNT)
}

function remainingPages(docId) {
  return Math.max(0, (docPages.value[docId]?.length || 0) - FILMSTRIP_PREVIEW_COUNT)
}

function showAllPages(docId) {
  expandedDocs.value = { ...expandedDocs.value, [docId]: true }
}

function setRowRef(docId, el) {
  // Vue ruft die Ref-Funktion bei jedem Render auf: nur bei echtem
  // Elementwechsel beobachten/abmelden.
  const prev = observedRows.get(docId)
  if (prev === el) return
  if (prev && rowObserver) rowObserver.unobserve(prev)
  observedRows.delete(docId)
  if (el) {
    el.dataset.docId = String(docId)
    observedRows.set(docId, el)
    ensureRowObserver()
    rowObserver?.observe(el)
  }
}

function disconnectRowObserver() {
  if (rowObserver) {
    rowObserver.disconnect()
    rowObserver = null
  }
  observedRows.clear()
}

watch(viewMode, mode => {
  if (mode !== 'filmstrip') disconnectRowObserver()
})

onBeforeUnmount(() => {
  disposed = true
  disconnectRowObserver()
  for (const controller of pendingControllers) controller.abort()
  pendingControllers.clear()
  loadQueue.length = 0
  queuedIds.clear()
  activeLoads.clear()
})

function pageThumbnailUrl(pageId) {
  return `/api/pages/${pageId}/preview?thumbnail=true`
}

/** Filmstrip-Foto -> Admin-Viewer: Dokumentkontext + Seiten-Fokus. */
function pageViewerLocation(page, doc) {
  return viewerLocation({
    page: page.id,
    pageno: page.page_number,
    ctx: 'document',
    document: doc.id,
    back: '/admin/dokumente'
  })
}

function formatDate(dateStr) {
  if (!dateStr) return '-'
  return new Date(dateStr).toLocaleString('de-DE', {
    day: '2-digit', month: '2-digit', year: 'numeric',
    hour: '2-digit', minute: '2-digit'
  })
}
</script>

<template>
  <AdminLayout>
    <div class="documents-page">
      <div class="page-header">
        <h1 class="page-title">Dokumente</h1>
        <div class="header-right">
          <span class="doc-count">{{ filteredDocs.length }} Dokumente</span>
          <div class="view-toggle">
            <button
              :class="['toggle-btn', { active: viewMode === 'filmstrip' }]"
              @click="viewMode = 'filmstrip'"
              title="Vorschau"
            >▦</button>
            <button
              :class="['toggle-btn', { active: viewMode === 'table' }]"
              @click="viewMode = 'table'"
              title="Tabelle"
            >☰</button>
          </div>
        </div>
      </div>

      <div class="filters">
        <select v-model="statusFilter" @change="loadDocuments" class="filter-select">
          <option v-for="opt in statusOptions" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </option>
        </select>
        <input
          v-model="searchText"
          type="text"
          class="search-input"
          placeholder="Dateiname oder Titel suchen..."
        />
      </div>

      <div v-if="adminStore.loading" class="loading">Lade Dokumente...</div>

      <div v-else-if="filteredDocs.length === 0" class="empty-state">
        Keine Dokumente gefunden
      </div>

      <!-- Filmstrip View (Seitenlisten werden erst beim Sichtbarwerden geladen) -->
      <div v-else-if="viewMode === 'filmstrip'" class="filmstrip">
        <div
          v-for="doc in filteredDocs"
          :key="doc.id"
          :ref="el => setRowRef(doc.id, el)"
          class="filmstrip-row"
        >
          <div class="filmstrip-info">
            <div class="filmstrip-filename">{{ doc.filename }}</div>
            <div class="filmstrip-meta">
              <span :class="['status-badge', getStatusClass(doc.status)]">
                {{ statusLabel[doc.status] || doc.status }}
              </span>
              <span v-if="doc.title" class="filmstrip-title">{{ doc.title }}</span>
            </div>
          </div>
          <div class="filmstrip-pages">
            <div v-if="!docPages[doc.id]" class="filmstrip-loading">Lade...</div>
            <div v-else-if="docPages[doc.id].length === 0" class="filmstrip-empty">
              Keine Seiten
            </div>
            <div v-else class="filmstrip-scroll">
              <RouterLink
                v-for="page in pagesForDoc(doc.id)"
                :key="page.id"
                :to="pageViewerLocation(page, doc)"
                class="filmstrip-thumb"
                :title="`Seite ${page.page_number} im Viewer öffnen`"
              >
                <img
                  :src="pageThumbnailUrl(page.id)"
                  :alt="`Seite ${page.page_number}`"
                  loading="lazy"
                  decoding="async"
                  class="thumb-img"
                />
                <span class="thumb-label">{{ page.page_number }}</span>
              </RouterLink>
              <button
                v-if="!expandedDocs[doc.id] && remainingPages(doc.id) > 0"
                type="button"
                class="filmstrip-more"
                @click="showAllPages(doc.id)"
              >+{{ remainingPages(doc.id) }} weitere</button>
            </div>
          </div>
        </div>
      </div>

      <!-- Table View -->
      <div v-else class="doc-table-wrapper">
        <table class="doc-table">
          <thead>
            <tr>
              <th class="col-id">ID</th>
              <th class="col-filename">Dateiname</th>
              <th class="col-title">Titel</th>
              <th class="col-status">Status</th>
              <th class="col-date">Erstellt</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="doc in filteredDocs" :key="doc.id" class="doc-row">
              <td class="col-id">{{ doc.id }}</td>
              <td class="col-filename">
                <span class="filename">{{ doc.filename }}</span>
              </td>
              <td class="col-title">{{ doc.title || '—' }}</td>
              <td class="col-status">
                <span :class="['status-badge', getStatusClass(doc.status)]">
                  {{ statusLabel[doc.status] || doc.status }}
                </span>
              </td>
              <td class="col-date">{{ formatDate(doc.created_at) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </AdminLayout>
</template>

<style scoped>
.documents-page {
  max-width: 1200px;
}

.page-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--space-l);
}

.page-title {
  font-family: var(--font-serif);
  font-size: 1.5rem;
  color: var(--color-text-primary);
  margin: 0;
}

.header-right {
  display: flex;
  align-items: center;
  gap: var(--space-m);
}

.doc-count {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-stub);
}

.view-toggle {
  display: flex;
  border: 1px solid var(--color-border);
  border-radius: 4px;
  overflow: hidden;
}

.toggle-btn {
  padding: 4px 10px;
  font-size: 1rem;
  background: var(--color-surface);
  border: none;
  border-right: 1px solid var(--color-border);
  cursor: pointer;
  color: var(--color-stub);
  transition: all var(--transition-fast);
}

.toggle-btn:last-child {
  border-right: none;
}

.toggle-btn.active {
  background: var(--color-epoch-primary);
  color: white;
}

.toggle-btn:hover:not(.active) {
  background: var(--color-bg);
}

.filters {
  display: flex;
  gap: var(--space-m);
  margin-bottom: var(--space-l);
}

.filter-select {
  padding: var(--space-s) var(--space-m);
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-text-primary);
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 4px;
  cursor: pointer;
}

.search-input {
  flex: 1;
  padding: var(--space-s) var(--space-m);
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-text-primary);
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 4px;
}

.search-input:focus {
  outline: none;
  border-color: var(--color-epoch-primary);
}

.loading,
.empty-state {
  padding: var(--space-2xl);
  text-align: center;
  font-family: var(--font-sans);
  font-size: 0.875rem;
  color: var(--color-stub);
}

/* ─── Filmstrip ──────────────────────────────────────────────────── */

.filmstrip {
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.filmstrip-row {
  display: flex;
  align-items: stretch;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 6px;
  overflow: hidden;
  margin-bottom: var(--space-s);
}

.filmstrip-info {
  width: 220px;
  min-width: 220px;
  padding: var(--space-m);
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: var(--space-xs);
  border-right: 1px solid var(--color-border);
  background: var(--color-bg);
}

.filmstrip-filename {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  font-weight: 600;
  color: var(--color-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.filmstrip-meta {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.filmstrip-title {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: var(--color-stub);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.filmstrip-pages {
  flex: 1;
  padding: var(--space-s) var(--space-m);
  display: flex;
  align-items: center;
  min-width: 0;
}

.filmstrip-loading,
.filmstrip-empty {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: var(--color-stub);
  padding: var(--space-xs) 0;
}

.filmstrip-scroll {
  display: flex;
  gap: var(--space-s);
  overflow-x: auto;
  scroll-behavior: smooth;
  width: 100%;
  padding: 4px 0;
}

.filmstrip-scroll::-webkit-scrollbar {
  height: 6px;
}

.filmstrip-scroll::-webkit-scrollbar-track {
  background: var(--color-bg);
  border-radius: 3px;
}

.filmstrip-scroll::-webkit-scrollbar-thumb {
  background: var(--color-border);
  border-radius: 3px;
}

.filmstrip-thumb {
  flex-shrink: 0;
  width: 80px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
  text-decoration: none;
}

.thumb-img {
  width: 80px;
  height: 110px;
  object-fit: cover;
  border: 1px solid var(--color-border);
  border-radius: 3px;
  background: white;
}

.thumb-img:hover {
  border-color: var(--color-epoch-primary);
}

.thumb-label {
  font-family: var(--font-sans);
  font-size: 0.625rem;
  color: var(--color-stub);
}

.filmstrip-more {
  flex-shrink: 0;
  align-self: center;
  padding: var(--space-xs) var(--space-s);
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: var(--color-text-secondary);
  background: var(--color-bg);
  border: 1px solid var(--color-border);
  border-radius: 4px;
  cursor: pointer;
  white-space: nowrap;
}
.filmstrip-more:hover {
  border-color: var(--color-epoch-primary);
  color: var(--color-text-primary);
}

/* ─── Table ──────────────────────────────────────────────────────── */

.doc-table-wrapper {
  overflow-x: auto;
}

.doc-table {
  width: 100%;
  border-collapse: collapse;
  font-family: var(--font-sans);
  font-size: 0.8125rem;
}

.doc-table th {
  text-align: left;
  padding: var(--space-s) var(--space-m);
  font-weight: 600;
  color: var(--color-text-secondary);
  border-bottom: 1px solid var(--color-border);
  white-space: nowrap;
}

.doc-table td {
  padding: var(--space-s) var(--space-m);
  color: var(--color-text-primary);
  border-bottom: 1px solid var(--color-border);
}

.doc-row {
  transition: background var(--transition-fast);
}

.doc-row:hover {
  background: var(--color-bg);
}

.col-id {
  width: 50px;
  color: var(--color-stub);
}

.col-date {
  width: 140px;
  color: var(--color-stub);
}

.filename {
  font-weight: 600;
}

/* ─── Status Badges ──────────────────────────────────────────────── */

.status-badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 3px;
  font-size: 0.6875rem;
  font-weight: 600;
  white-space: nowrap;
}

.status-neutral { background: #E5E7EB; color: #374151; }
.status-warning { background: #FEF3C7; color: #92400E; }
.status-info { background: #DBEAFE; color: #1E40AF; }
.status-success { background: #D1FAE5; color: #065F46; }
.status-published { background: #E0E7FF; color: #3730A3; }
</style>
