<script setup>
import { ref, onMounted, onBeforeUnmount, computed } from 'vue'
import { useAdminStore } from '@/stores/admin'
import AdminLayout from '@/components/AdminLayout.vue'
import { viewerLocation } from '@/composables/useViewerContext'

const adminStore = useAdminStore()
const units = ref([])
const loadingUnits = ref(false)
const searchText = ref('')
const expandedUnitId = ref(null)

onMounted(async () => {
  await loadUnits()
})

const UNIT_FETCH_PARALLEL = 4
const activeControllers = new Set()
let disposed = false

async function loadUnits() {
  loadingUnits.value = true
  try {
    // Dokumente laden, dann Units mit begrenzter Parallelitaet statt
    // 187 sequenzieller Roundtrips (bei vielen Dokumenten sonst sehr langsam).
    await adminStore.fetchDocuments({ limit: 500 })
    const docs = adminStore.documents
    const buckets = new Array(docs.length)
    let nextIndex = 0

    async function worker() {
      while (!disposed) {
        const idx = nextIndex++
        if (idx >= docs.length) return
        const doc = docs[idx]
        const controller = new AbortController()
        activeControllers.add(controller)
        try {
          const res = await fetch(`/api/documents/${doc.id}/units`, {
            credentials: 'include',
            signal: controller.signal
          })
          if (res.ok) {
            const docUnits = await res.json()
            buckets[idx] = docUnits.map(u => ({
              ...u,
              _docFilename: doc.filename,
              _docId: doc.id
            }))
          }
        } catch (e) {
          if (e?.name !== 'AbortError') buckets[idx] = []
        } finally {
          activeControllers.delete(controller)
        }
      }
    }

    const workers = Array.from(
      { length: Math.min(UNIT_FETCH_PARALLEL, Math.max(1, docs.length)) },
      () => worker()
    )
    await Promise.all(workers)
    if (!disposed) units.value = buckets.flatMap(b => b || [])
  } finally {
    loadingUnits.value = false
  }
}

onBeforeUnmount(() => {
  disposed = true
  for (const controller of activeControllers) controller.abort()
  activeControllers.clear()
})

const filteredUnits = computed(() => {
  if (!searchText.value) return units.value
  const q = searchText.value.toLowerCase()
  return units.value.filter(u =>
    u._docFilename?.toLowerCase().includes(q) ||
    u.title?.toLowerCase().includes(q) ||
    u.topic?.toLowerCase().includes(q) ||
    u.place?.toLowerCase().includes(q)
  )
})

function toggleExpand(unitId) {
  expandedUnitId.value = expandedUnitId.value === unitId ? null : unitId
}

/** Unit (oder eine einzelne Seite) im Admin-Viewer öffnen. */
function unitViewerLocation(unit, pageId) {
  return viewerLocation({
    ctx: 'unit',
    unit: unit.id,
    page: pageId,
    back: '/admin/units'
  })
}

function formatDate(dateStr) {
  if (!dateStr) return '-'
  return new Date(dateStr).toLocaleString('de-DE', {
    day: '2-digit', month: '2-digit', year: 'numeric'
  })
}
</script>

<template>
  <AdminLayout>
    <div class="units-page">
      <div class="page-header">
        <h1 class="page-title">Document Units</h1>
        <span class="count">{{ filteredUnits.length }} Units</span>
      </div>

      <div class="filters">
        <input
          v-model="searchText"
          type="text"
          class="search-input"
          placeholder="Suchen nach Datei, Titel, Thema, Ort..."
        />
        <button @click="loadUnits" class="refresh-btn" :disabled="loadingUnits">
          {{ loadingUnits ? 'Lade...' : 'Aktualisieren' }}
        </button>
      </div>

      <div v-if="loadingUnits" class="loading">Lade Units...</div>

      <div v-else-if="filteredUnits.length === 0" class="empty-state">
        Keine Units gefunden
      </div>

      <div v-else class="units-list">
        <div v-for="unit in filteredUnits" :key="unit.id" class="unit-card">
          <div class="unit-header" @click="toggleExpand(unit.id)">
            <div class="unit-main">
              <span class="unit-id">#{{ unit.id }}</span>
              <span class="unit-title">{{ unit.title || unit._docFilename }}</span>
              <span v-if="unit.belongs_with_next" class="unit-badge badge-linked">verknüpft</span>
              <span v-if="unit.is_public" class="unit-badge badge-public">öffentlich</span>
            </div>
            <div class="unit-meta">
              <span v-if="unit.document_type" class="unit-type">{{ unit.document_type }}</span>
              <span class="unit-pages">{{ unit.page_ids?.length || 0 }} Seiten</span>
              <span class="unit-expand">{{ expandedUnitId === unit.id ? '▾' : '▸' }}</span>
            </div>
          </div>

          <div v-if="expandedUnitId === unit.id" class="unit-detail">
            <div class="detail-grid">
              <div class="detail-item" v-if="unit.topic">
                <span class="detail-label">Thema</span>
                <span class="detail-value">{{ unit.topic }}</span>
              </div>
              <div class="detail-item" v-if="unit.place">
                <span class="detail-label">Ort</span>
                <span class="detail-value">{{ unit.place }}</span>
              </div>
              <div class="detail-item" v-if="unit.event_date">
                <span class="detail-label">Datum</span>
                <span class="detail-value">{{ unit.event_date }}</span>
              </div>
              <div class="detail-item" v-if="unit.date">
                <span class="detail-label">Erstellt</span>
                <span class="detail-value">{{ formatDate(unit.created_at) }}</span>
              </div>
            </div>
            <div v-if="unit.summary" class="detail-summary">
              <span class="detail-label">Zusammenfassung</span>
              <p>{{ unit.summary }}</p>
            </div>
            <div v-if="unit.persons?.length" class="detail-persons">
              <span class="detail-label">Personen</span>
              <div class="person-tags">
                <span v-for="(p, i) in unit.persons" :key="i" class="person-tag">
                  {{ p.name }} <span v-if="p.role" class="person-role">({{ p.role }})</span>
                </span>
              </div>
            </div>
            <div class="detail-pages">
              <span class="detail-label">Seiten-IDs</span>
              <span class="detail-value page-links">
                <RouterLink
                  v-for="pid in unit.page_ids || []"
                  :key="pid"
                  :to="unitViewerLocation(unit, pid)"
                  class="page-link"
                >{{ pid }}</RouterLink>
                <RouterLink :to="unitViewerLocation(unit)" class="unit-viewer-link">
                  Alle Seiten im Viewer &rarr;
                </RouterLink>
              </span>
            </div>
          </div>
        </div>
      </div>
    </div>
  </AdminLayout>
</template>

<style scoped>
.units-page { max-width: 1100px; }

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

.count {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-stub);
}

.filters {
  display: flex;
  gap: var(--space-m);
  margin-bottom: var(--space-l);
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

.refresh-btn {
  padding: var(--space-s) var(--space-m);
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-text-secondary);
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 4px;
  cursor: pointer;
}

.refresh-btn:hover:not(:disabled) { background: var(--color-bg); }

.loading, .empty-state {
  padding: var(--space-2xl);
  text-align: center;
  font-family: var(--font-sans);
  font-size: 0.875rem;
  color: var(--color-stub);
}

.units-list {
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.unit-card {
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 6px;
  overflow: hidden;
}

.unit-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: var(--space-s) var(--space-m);
  cursor: pointer;
  transition: background var(--transition-fast);
}

.unit-header:hover { background: var(--color-bg); }

.unit-main {
  display: flex;
  align-items: center;
  gap: var(--space-s);
  min-width: 0;
}

.unit-id {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: var(--color-stub);
  flex-shrink: 0;
}

.unit-title {
  font-family: var(--font-sans);
  font-size: 0.875rem;
  font-weight: 600;
  color: var(--color-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.unit-badge {
  font-family: var(--font-sans);
  font-size: 0.625rem;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 3px;
  text-transform: uppercase;
  flex-shrink: 0;
}

.badge-linked { background: #DBEAFE; color: #1E40AF; }
.badge-public { background: #D1FAE5; color: #065F46; }

.unit-meta {
  display: flex;
  align-items: center;
  gap: var(--space-s);
  flex-shrink: 0;
}

.unit-type {
  font-family: var(--font-sans);
  font-size: 0.6875rem;
  color: var(--color-stub);
}

.unit-pages {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: var(--color-text-secondary);
}

.unit-expand {
  font-size: 0.75rem;
  color: var(--color-stub);
}

.unit-detail {
  padding: var(--space-m) var(--space-l);
  border-top: 1px solid var(--color-border);
  background: var(--color-bg);
}

.detail-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
  gap: var(--space-m);
  margin-bottom: var(--space-m);
}

.detail-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.detail-label {
  font-family: var(--font-sans);
  font-size: 0.6875rem;
  font-weight: 600;
  color: var(--color-stub);
  text-transform: uppercase;
  letter-spacing: 0.03em;
}

.detail-value {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-text-primary);
}

.detail-summary {
  margin-bottom: var(--space-m);
}

.detail-summary p {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-text-secondary);
  line-height: 1.5;
  margin-top: 4px;
}

.detail-persons { margin-bottom: var(--space-m); }

.person-tags {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-xs);
  margin-top: 4px;
}

.person-tag {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  padding: 2px 8px;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 3px;
  color: var(--color-text-primary);
}

.person-role {
  color: var(--color-stub);
}

.detail-pages {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.page-links {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 8px;
}

.page-link {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: var(--color-text-secondary);
  text-decoration: none;
  border-bottom: 1px dotted var(--color-border);
}

.page-link + .page-link::before {
  content: ', ';
  color: var(--color-stub);
  margin-left: -6px;
}

.page-link:hover {
  color: var(--color-epoch-primary);
  border-bottom-color: var(--color-epoch-primary);
}

.unit-viewer-link {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--color-epoch-primary);
  text-decoration: none;
}

.unit-viewer-link:hover {
  text-decoration: underline;
}
</style>
