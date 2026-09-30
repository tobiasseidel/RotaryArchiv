<script setup>
import { ref, reactive, computed, watch, onMounted, nextTick } from 'vue'
import PageRegionsOverlay from './PageRegionsOverlay.vue'
import LayerToggles from './LayerToggles.vue'
import { useScanZoom } from '@/composables/useScanZoom'

const props = defineProps({
  pageId: { type: [Number, String], default: null },
  /** Region-ID, die nach dem Laden fokussiert werden soll (?bbox=) */
  focusRegion: { type: String, default: null },
  /** Darf reviewt werden (admin/editor)? */
  canReview: { type: Boolean, default: false },
  hasPrev: { type: Boolean, default: false },
  hasNext: { type: Boolean, default: false },
  positionLabel: { type: String, default: '' }
})

const emit = defineEmits(['prev', 'next', 'reviewed'])

const {
  scanEl, stageEl, scale, transformStyle,
  resetView, zoomIn, zoomOut, onWheel, onMouseDown, onClick, focusRegion
} = useScanZoom()

// ─── Status-Gruppen: rohe review_status -> filterbare Gruppe ────────────────

const STATUS_STATE = {
  pending: 'open',
  new: 'open',
  ocr_done: 'open',
  confirmed: 'approved',
  auto_confirmed: 'approved',
  rejected: 'rejected',
  ignored: 'ignored'
}

const STATUS_LABELS = {
  pending: 'Offen',
  new: 'Neu',
  ocr_done: 'OCR fertig',
  confirmed: 'Bestätigt',
  auto_confirmed: 'Auto bestätigt',
  rejected: 'Abgelehnt',
  ignored: 'Ignoriert'
}

const STATE_FILTERS = [
  { key: 'all', label: 'Alle' },
  { key: 'open', label: 'Offen' },
  { key: 'approved', label: 'Geprüft' },
  { key: 'rejected', label: 'Abgelehnt' },
  { key: 'ignored', label: 'Ignoriert' }
]

const KIND_LABELS = {
  text: 'Text',
  ignore: 'Ignore-Region',
  note: 'Notiz',
  story: 'Story',
  entity: 'Erwähnung'
}

const SOURCE_LABELS = {
  ollama_vision: 'DeepSeek-OCR',
  pdf_native: 'PDF-Text',
  tesseract: 'Tesseract',
  gpt_corrected: 'GPT korrigiert',
  manual: 'Manuell',
  combined: 'Kombiniert'
}

const LAYER_KINDS = [
  { key: 'text', label: 'Text' },
  { key: 'note', label: 'Notizen' },
  { key: 'story', label: 'Stories' },
  { key: 'entity', label: 'Erwähnungen' },
  { key: 'ignore', label: 'Ignore-Regionen' }
]

const LAYER_STORAGE_KEY = 'rotary_admin_viewer_layers'
const DEFAULT_LAYERS = { text: true, note: true, story: true, entity: true, ignore: true }

function loadLayers() {
  try {
    const raw = window.localStorage.getItem(LAYER_STORAGE_KEY)
    if (raw) return { ...DEFAULT_LAYERS, ...JSON.parse(raw) }
  } catch (e) {
    /* egal - Defaults nutzen */
  }
  return { ...DEFAULT_LAYERS }
}

// ─── Zustand ────────────────────────────────────────────────────────────────

const data = ref(null)
const loading = ref(false)
const loadError = ref(null)
const imageLoaded = ref(false)
const imageFailed = ref(false)
const imgEl = ref(null)
const layers = reactive(loadLayers())
const statusFilter = ref('all')
const selected = ref(null)
const hovered = ref(null)
const editing = ref(false)
const editText = ref('')
const actionBusy = ref(false)
const actionError = ref(null)

// ─── Daten laden ────────────────────────────────────────────────────────────

/**
 * Region aus ?bbox= fokussieren.
 *
 * Notiz-/Story-/Entity-Boxen haben in public und admin dieselbe ID
 * (n…, s…, e…). Textboxen unterscheiden sich: public t<ocr-id>:<index>,
 * admin b<index> – über den Index auflösen.
 */
function applyFocus() {
  const wanted = props.focusRegion
  if (!wanted || !data.value) return
  let found = regions.value.find(r => r.id === wanted)
  if (!found) {
    const match = /^t\d+:(\d+)$/.exec(wanted)
    if (match) found = regions.value.find(r => r.id === `b${match[1]}`)
  }
  if (!found) return
  if (layers[found.kind] === false) layers[found.kind] = true
  if (statusFilter.value !== 'all' && found.state && found.state !== statusFilter.value) {
    statusFilter.value = 'all'
  }
  selected.value = found
  nextTick(() => focusRegion(found.bbox, 1.75))
}

async function load() {
  if (!props.pageId) {
    data.value = null
    return
  }
  loading.value = true
  loadError.value = null
  imageFailed.value = false
  try {
    const res = await fetch(`/api/pages/${props.pageId}/viewer`, {
      credentials: 'include'
    })
    if (res.status === 401 || res.status === 403) {
      throw new Error('Anmeldung erforderlich')
    }
    if (!res.ok) throw new Error(`Seite konnte nicht geladen werden (${res.status})`)
    data.value = await res.json()
    // Bild-URL bleibt nach einem Review-Reload gleich -> kein neues load-Event,
    // deshalb den bereits geladenen Zustand direkt übernehmen.
    await nextTick()
    if (imgEl.value?.complete && imgEl.value.naturalWidth > 0) imageLoaded.value = true
    applyFocus()
  } catch (e) {
    data.value = null
    loadError.value = e.message || 'Seite konnte nicht geladen werden'
  } finally {
    loading.value = false
  }
}

watch(
  () => props.pageId,
  () => {
    resetView()
    clearSelection()
    // Neue Seite -> anderes Bild, bis dessen load-Event die Boxen freigibt.
    imageLoaded.value = false
    load()
  }
)

// Box-Fokus kann sich ändern, ohne dass die Seite wechselt (Treffer-Navigation).
watch(
  () => props.focusRegion,
  (value, previous) => {
    if (value && value !== previous) applyFocus()
    else if (!value && previous) clearSelection()
  }
)

onMounted(load)

// ─── Regionen ───────────────────────────────────────────────────────────────

const regions = computed(() =>
  (data.value?.regions || []).map(r => ({
    ...r,
    state: r.status ? STATUS_STATE[r.status] || 'open' : null
  }))
)

const counts = computed(() => data.value?.kind_counts || {})

const stateCounts = computed(() => {
  const out = { open: 0, approved: 0, rejected: 0, ignored: 0 }
  for (const [status, n] of Object.entries(data.value?.status_counts || {})) {
    const key = STATUS_STATE[status] || 'open'
    out[key] = (out[key] || 0) + n
  }
  return out
})

const visibleRegions = computed(() =>
  regions.value.filter(r => {
    if (layers[r.kind] === false) return false
    // Status-Filter greift nur auf Review-Boxen (Notizen/Entities bleiben)
    if (statusFilter.value !== 'all' && r.state && r.state !== statusFilter.value) {
      return false
    }
    return true
  })
)

const barRegion = computed(() => selected.value || hovered.value)

const sourceLabel = computed(() => {
  const s = data.value?.source
  return s ? SOURCE_LABELS[s] || s : null
})

// ─── Aktionen ───────────────────────────────────────────────────────────────

function toggleLayer(kind) {
  layers[kind] = !layers[kind]
  try {
    window.localStorage.setItem(LAYER_STORAGE_KEY, JSON.stringify({ ...layers }))
  } catch (e) {
    /* localStorage nicht verfügbar */
  }
}

function selectRegion(region) {
  selected.value = region
  editing.value = false
  actionError.value = null
}

function clearSelection() {
  selected.value = null
  editing.value = false
  actionError.value = null
}

function barText(region) {
  if (!region) return ''
  if (region.kind === 'note') return region.note_text || region.text || ''
  if (region.kind === 'entity') return region.label || ''
  if (region.kind === 'story') return region.story_title || region.note_text || ''
  return region.text || region.note_text || ''
}

function startEdit() {
  const region = selected.value
  if (!region || region.index == null || !props.canReview) return
  editText.value = region.text || region.note_text || ''
  editing.value = true
}

async function reloadKeepingSelection(index) {
  await load()
  selected.value = regions.value.find(r => r.index === index) || null
}

async function reviewAction(action) {
  const region = selected.value
  if (!region || region.index == null || !props.canReview || actionBusy.value) return
  actionBusy.value = true
  actionError.value = null
  try {
    const res = await fetch(
      `/api/review/pages/${props.pageId}/bboxes/${region.index}/${action}`,
      { method: 'POST', credentials: 'include' }
    )
    if (!res.ok) {
      const body = await res.json().catch(() => ({}))
      throw new Error(body.detail || `Aktion fehlgeschlagen (${res.status})`)
    }
    await reloadKeepingSelection(region.index)
    emit('reviewed', { index: region.index, action })
  } catch (e) {
    actionError.value = e.message || 'Aktion fehlgeschlagen'
  } finally {
    actionBusy.value = false
  }
}

async function saveText(confirmAfter) {
  const region = selected.value
  if (!region || region.index == null || !props.canReview || actionBusy.value) return
  actionBusy.value = true
  actionError.value = null
  try {
    const res = await fetch(
      `/api/review/pages/${props.pageId}/bboxes/${region.index}/set-text`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify({ text: editText.value, confirm: !!confirmAfter })
      }
    )
    if (!res.ok) {
      const body = await res.json().catch(() => ({}))
      throw new Error(body.detail || `Speichern fehlgeschlagen (${res.status})`)
    }
    editing.value = false
    await reloadKeepingSelection(region.index)
    emit('reviewed', { index: region.index, action: confirmAfter ? 'confirm' : 'set-text' })
  } catch (e) {
    actionError.value = e.message || 'Speichern fehlgeschlagen'
  } finally {
    actionBusy.value = false
  }
}
</script>

<template>
  <div class="page-viewer">
    <header class="viewer-header">
      <div class="viewer-heading">
        <h2 class="viewer-title">{{ data?.document_title || 'Seiten-Viewer' }}</h2>
        <span v-if="data" class="viewer-sub">
          Seite {{ data.page_number ?? '–' }}
          <template v-if="data.image_width"> · {{ data.image_width }}×{{ data.image_height }}</template>
          <template v-if="sourceLabel"> · {{ sourceLabel }}</template>
          <template v-if="data.deskew_angle != null"> · {{ data.deskew_angle.toFixed(1) }}°</template>
        </span>
      </div>
      <div class="viewer-nav">
        <button class="nav-btn" :disabled="!hasPrev || loading" @click="emit('prev')">
          &larr; Vorherige
        </button>
        <span class="nav-pos">{{ positionLabel }}</span>
        <button class="nav-btn" :disabled="!hasNext || loading" @click="emit('next')">
          Nächste &rarr;
        </button>
        <a
          v-if="data?.image_url"
          class="nav-btn"
          :href="data.image_url"
          target="_blank"
          rel="noopener"
          title="Bild in neuem Tab öffnen"
        >↗</a>
      </div>
    </header>

    <div class="viewer-toolbar">
      <button class="toolbar-btn" title="Vergrößern" :disabled="scale >= 4" @click="zoomIn">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 5v14M5 12h14"/></svg>
      </button>
      <span class="toolbar-label">{{ Math.round(scale * 100) }}%</span>
      <button class="toolbar-btn" title="Verkleinern" :disabled="scale <= 0.5" @click="zoomOut">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M5 12h14"/></svg>
      </button>
      <button class="toolbar-btn" title="Ansicht zurücksetzen" @click="resetView">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M8 3H5a2 2 0 0 0-2 2v3m18 0V5a2 2 0 0 0-2-2h-3m0 18h3a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2h3"/></svg>
      </button>

      <span class="toolbar-sep" aria-hidden="true"></span>

      <LayerToggles
        :layers="layers"
        :counts="counts"
        :kinds="LAYER_KINDS"
        @toggle="toggleLayer"
      />

      <span class="toolbar-sep" aria-hidden="true"></span>

      <div class="status-filters" role="group" aria-label="Review-Status filtern">
        <button
          v-for="filter in STATE_FILTERS"
          :key="filter.key"
          type="button"
          class="status-btn"
          :class="{ active: statusFilter === filter.key, [`is-${filter.key}`]: statusFilter === filter.key }"
          :disabled="filter.key !== 'all' && !stateCounts[filter.key] && statusFilter !== filter.key"
          @click="statusFilter = filter.key"
        >
          {{ filter.label }}
          <span v-if="filter.key !== 'all'" class="status-count">{{ stateCounts[filter.key] || 0 }}</span>
        </button>
      </div>
    </div>

    <div v-if="data" class="viewer-meta">
      <span>{{ data.total_boxes }} Boxen</span>
      <span>{{ data.rendered }} sichtbar</span>
      <span v-if="data.dropped">{{ data.dropped }} verworfen</span>
      <span v-if="data.ocr_count">{{ data.ocr_count }} OCR-Ergebnis(se)</span>
      <span v-if="data.truncated" class="meta-warn">gekappt (Halluzinations-Sturm)</span>
    </div>

    <div v-if="barRegion" class="review-bar" :class="barRegion.state ? `bar-${barRegion.state}` : ''">
      <div class="bar-main">
        <span class="bar-kind">{{ KIND_LABELS[barRegion.kind] || barRegion.kind }}</span>
        <span v-if="barRegion.status" class="bar-status">
          {{ STATUS_LABELS[barRegion.status] || barRegion.status }}
        </span>
        <span class="bar-text" :title="barText(barRegion)">{{ barText(barRegion) || '—' }}</span>

        <div class="bar-actions">
          <template v-if="selected && canReview && selected.index != null && !editing">
            <button
              class="bar-btn"
              :disabled="actionBusy"
              title="Text der Box bearbeiten"
              @click="startEdit"
            >Text</button>
            <button
              class="bar-btn bar-ok"
              :disabled="actionBusy || selected.status === 'confirmed'"
              @click="reviewAction('confirm')"
            >✓ Bestätigen</button>
            <button
              class="bar-btn bar-bad"
              :disabled="actionBusy || selected.status === 'rejected'"
              @click="reviewAction('reject')"
            >✗ Verwerfen</button>
            <button
              class="bar-btn"
              :disabled="actionBusy || selected.status === 'ignored'"
              @click="reviewAction('ignore')"
            >– Ignorieren</button>
          </template>
          <span v-else-if="selected && !canReview" class="bar-hint">nur Lesen</span>
          <button class="bar-clear" title="Auswahl aufheben" aria-label="Auswahl aufheben" @click="clearSelection">✕</button>
        </div>
      </div>

      <div v-if="editing" class="bar-edit">
        <textarea
          v-model="editText"
          class="bar-textarea"
          rows="3"
          spellcheck="false"
          aria-label="Text der Box"
        ></textarea>
        <div class="bar-edit-actions">
          <button class="bar-btn" :disabled="actionBusy" @click="saveText(false)">Speichern</button>
          <button class="bar-btn bar-ok" :disabled="actionBusy" @click="saveText(true)">
            Speichern + bestätigen
          </button>
          <button class="bar-btn" :disabled="actionBusy" @click="editing = false">Abbrechen</button>
        </div>
      </div>

      <p v-if="actionError" class="bar-error">{{ actionError }}</p>
    </div>

    <div
      class="scan-area"
      ref="scanEl"
      @wheel.prevent="onWheel"
      @mousedown.prevent="onMouseDown"
      @click="onClick"
    >
      <div
        v-if="data && !imageFailed"
        class="scan-stage"
        ref="stageEl"
        :style="transformStyle"
      >
        <img
          ref="imgEl"
          :src="data.image_url"
          :alt="`Seite ${data.page_number ?? ''}`"
          class="scan-image"
          draggable="false"
          @load="imageLoaded = true"
          @error="imageFailed = true"
        />
        <PageRegionsOverlay
          v-if="imageLoaded && visibleRegions.length"
          :regions="visibleRegions"
          :selected-id="selected?.id || null"
          @select="selectRegion"
          @hover="hovered = $event"
        />
      </div>
      <div v-else class="scan-placeholder">
        <template v-if="loading">Lade Seite…</template>
        <template v-else>{{ loadError || 'Bild nicht verfügbar' }}</template>
      </div>
      <!-- PDF-Vorschau wird beim ersten Zugriff erzeugt -> bis dahin Hinweis -->
      <div
        v-if="data && !imageLoaded && !imageFailed"
        class="scan-loading"
        aria-live="polite"
      >
        Lade Bild…
      </div>
    </div>
  </div>
</template>

<style scoped>
.page-viewer {
  display: flex;
  flex-direction: column;
  min-width: 0;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 6px;
  padding: var(--space-m);
}

.viewer-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--space-s);
  margin-bottom: var(--space-s);
}

.viewer-heading {
  min-width: 0;
}

.viewer-title {
  font-family: var(--font-serif);
  font-size: 1.125rem;
  margin: 0;
  color: var(--color-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.viewer-sub {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: var(--color-stub);
}

.viewer-nav {
  display: flex;
  align-items: center;
  gap: var(--space-xs);
  flex-wrap: wrap;
}

.nav-btn {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  padding: 4px var(--space-s);
  border: 1px solid var(--color-border);
  border-radius: 4px;
  background: var(--color-surface);
  color: var(--color-text-secondary);
  text-decoration: none;
  cursor: pointer;
}

.nav-btn:hover:not(:disabled) {
  background: var(--color-epoch-primary);
  color: var(--color-surface);
  border-color: var(--color-epoch-primary);
}

.nav-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.nav-pos {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: var(--color-stub);
  min-width: 64px;
  text-align: center;
}

.viewer-toolbar {
  display: flex;
  align-items: center;
  gap: var(--space-xs);
  flex-wrap: wrap;
  padding-bottom: var(--space-s);
  border-bottom: 1px solid var(--color-border);
  margin-bottom: var(--space-s);
}

.toolbar-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  background: none;
  border: 1px solid var(--color-border);
  border-radius: 4px;
  cursor: pointer;
  color: var(--color-text-secondary);
}

.toolbar-btn:hover:not(:disabled) {
  background: var(--color-epoch-primary);
  color: var(--color-surface);
  border-color: var(--color-epoch-primary);
}

.toolbar-btn:disabled {
  opacity: 0.3;
  cursor: not-allowed;
}

.toolbar-label {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: var(--color-text-secondary);
  min-width: 38px;
  text-align: center;
}

.toolbar-sep {
  width: 1px;
  height: 22px;
  background: var(--color-border);
  margin: 0 var(--space-xs);
}

.status-filters {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.status-btn {
  font-family: var(--font-sans);
  font-size: 0.6875rem;
  padding: 4px 8px;
  border: 1px solid var(--color-border);
  border-radius: 4px;
  background: var(--color-surface);
  color: var(--color-text-secondary);
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.status-btn.active {
  background: var(--color-epoch-primary);
  border-color: var(--color-epoch-primary);
  color: var(--color-surface);
}

.status-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.status-count {
  font-weight: 700;
}

.viewer-meta {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-s);
  font-family: var(--font-sans);
  font-size: 0.6875rem;
  color: var(--color-stub);
  margin-bottom: var(--space-s);
}

.meta-warn {
  color: #B45309;
  font-weight: 600;
}

/* ─── Review-Leiste ──────────────────────────────────────────────────────── */

.review-bar {
  border: 1px solid var(--color-border);
  border-left-width: 3px;
  border-radius: 4px;
  background: var(--color-bg);
  padding: var(--space-s);
  margin-bottom: var(--space-s);
}

.bar-open { border-left-color: #EF6C00; }
.bar-approved { border-left-color: #2E7D32; }
.bar-rejected { border-left-color: #C62828; }
.bar-ignored { border-left-color: #9E9E9E; }

.bar-main {
  display: flex;
  align-items: center;
  gap: var(--space-s);
  flex-wrap: wrap;
}

.bar-kind {
  font-family: var(--font-sans);
  font-size: 0.6875rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--color-stub);
}

.bar-status {
  font-family: var(--font-sans);
  font-size: 0.6875rem;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 3px;
  background: #E5E7EB;
  color: #374151;
  white-space: nowrap;
}

.bar-open .bar-status { background: #FEF3C7; color: #92400E; }
.bar-approved .bar-status { background: #D1FAE5; color: #065F46; }
.bar-rejected .bar-status { background: #FEE2E2; color: #991B1B; }
.bar-ignored .bar-status { background: #E5E7EB; color: #4B5563; }

.bar-text {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-text-primary);
  flex: 1;
  min-width: 120px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.bar-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-left: auto;
  flex-wrap: wrap;
}

.bar-btn {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  padding: 4px 8px;
  border: 1px solid var(--color-border);
  border-radius: 4px;
  background: var(--color-surface);
  color: var(--color-text-secondary);
  cursor: pointer;
  white-space: nowrap;
}

.bar-btn:hover:not(:disabled) {
  border-color: var(--color-epoch-primary);
  color: var(--color-epoch-primary);
}

.bar-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.bar-ok { color: #065F46; border-color: #A7F3D0; }
.bar-ok:hover:not(:disabled) { background: #D1FAE5; border-color: #065F46; color: #065F46; }
.bar-bad { color: #991B1B; border-color: #FECACA; }
.bar-bad:hover:not(:disabled) { background: #FEE2E2; border-color: #991B1B; color: #991B1B; }

.bar-clear {
  border: none;
  background: none;
  color: var(--color-stub);
  cursor: pointer;
  font-size: 0.875rem;
  padding: 2px 4px;
}

.bar-clear:hover { color: var(--color-text-primary); }

.bar-hint {
  font-family: var(--font-sans);
  font-size: 0.6875rem;
  color: var(--color-stub);
  font-style: italic;
}

.bar-edit {
  margin-top: var(--space-s);
  display: flex;
  flex-direction: column;
  gap: var(--space-xs);
}

.bar-textarea {
  width: 100%;
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  line-height: 1.5;
  padding: var(--space-s);
  border: 1px solid var(--color-border);
  border-radius: 4px;
  background: var(--color-surface);
  color: var(--color-text-primary);
  resize: vertical;
}

.bar-textarea:focus {
  outline: none;
  border-color: var(--color-epoch-primary);
}

.bar-edit-actions {
  display: flex;
  gap: var(--space-xs);
  flex-wrap: wrap;
}

.bar-error {
  margin: var(--space-xs) 0 0;
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: #B91C1C;
}

/* ─── Bildbereich ───────────────────────────────────────────────────────── */

.scan-area {
  min-width: 0;
  height: var(--viewer-h, clamp(380px, 56vh, 820px));
  display: flex;
  align-items: center;
  justify-content: center;
  background: #E8E4DB;
  border-radius: 4px;
  overflow: hidden;
  position: relative;
  user-select: none;
}

.scan-stage {
  position: relative;
  display: inline-block;
  max-width: 100%;
  transform-origin: 0 0;
  transition: transform 100ms ease-out;
  will-change: transform;
}

.scan-image {
  display: block;
  max-width: 100%;
  /* Gleiche Höhe wie der Bereich: Portrait-Seiten dürfen nicht überstehen. */
  max-height: var(--viewer-h, clamp(380px, 56vh, 820px));
  object-fit: contain;
  pointer-events: none;
}

.scan-placeholder {
  font-family: var(--font-sans);
  font-size: 0.875rem;
  color: var(--color-stub);
  padding: var(--space-xl);
  text-align: center;
}

.scan-loading {
  position: absolute;
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-stub);
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 4px;
  padding: var(--space-s) var(--space-m);
  pointer-events: none;
}

@media (max-width: 900px) {
  .page-viewer {
    --viewer-h: clamp(320px, 50vh, 600px);
  }
}
</style>
