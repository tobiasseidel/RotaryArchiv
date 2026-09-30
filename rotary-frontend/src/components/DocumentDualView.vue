<script setup>
import { ref, reactive, computed, watch, onMounted, nextTick } from 'vue'
import { useRoute } from 'vue-router'
import EpochBadge from './EpochBadge.vue'
import PageRegionsOverlay from './PageRegionsOverlay.vue'
import LayerToggles from './LayerToggles.vue'
import RegionInfoBar from './RegionInfoBar.vue'
import ScanReader from './ScanReader.vue'
import { useApi } from '@/composables/useApi'
import { useScanZoom } from '@/composables/useScanZoom'
import { viewerLocation } from '@/composables/useViewerContext'
import { useAuthStore } from '@/stores/auth'

const props = defineProps({
  document: { type: Object, required: true },
  highlight: { type: String, default: null },
  bbox: { type: String, default: null },
  startPage: { type: Number, default: 0 }
})

const { getPageRegions } = useApi()
const {
  scanEl, stageEl, scale, transformStyle,
  resetView, zoomIn, zoomOut, onWheel, onMouseDown, onClick, focusRegion
} = useScanZoom()

// ─── Layers (Ebenen) ────────────────────────────────────────────────────────

const LAYER_STORAGE_KEY = 'rotary_viewer_layers'
const DEFAULT_LAYERS = { text: true, note: true, story: true, entity: true }

function loadLayers() {
  try {
    const raw = window.localStorage.getItem(LAYER_STORAGE_KEY)
    if (raw) return { ...DEFAULT_LAYERS, ...JSON.parse(raw) }
  } catch (e) {
    /* egal - Defaults nutzen */
  }
  return { ...DEFAULT_LAYERS }
}

function persistLayers() {
  try {
    window.localStorage.setItem(LAYER_STORAGE_KEY, JSON.stringify({ ...layers }))
  } catch (e) {
    /* localStorage nicht verfügbar */
  }
}

const layers = reactive(loadLayers())

function toggleLayer(kind) {
  layers[kind] = !layers[kind]
  persistLayers()
}

function syncLayers(next) {
  Object.assign(layers, next)
  persistLayers()
}

// ─── Transkription + Highlight ──────────────────────────────────────────────

function escapeHtml(str) {
  const div = window.document.createElement('div')
  div.appendChild(window.document.createTextNode(str))
  return div.innerHTML
}

const highlightQuery = ref(props.highlight)

const highlightedTranscription = computed(() => {
  const text = props.document.transcription
  if (!text) return ''
  const escaped = escapeHtml(text)
  if (!highlightQuery.value) return escaped
  const parts = highlightQuery.value.split(' ')
  let result = escaped
  for (const part of parts) {
    if (part.length < 2) continue
    result = result.replace(new RegExp(`(${part.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})`, 'gi'), '<mark class="tx-highlight">$1</mark>')
  }
  return result
})

function nameToSlug(name) {
  return name.toLowerCase().trim().replace(/[^a-z0-9\s-]/g, '').replace(/[\s-]+/g, '-').replace(/^-|-$/g, '')
}

// ─── Seiten + Regions ───────────────────────────────────────────────────────

const activeTab = ref('scan')
const currentPageIdx = ref(0)
const imageFailed = ref(false)
const readerOpen = ref(false)

const pages = computed(() => props.document.pages || [])
const currentPage = computed(() => pages.value[currentPageIdx.value] || {})

const regions = ref([])
const counts = ref({ text: 0, note: 0, story: 0, entity: 0 })
const hovered = ref(null)
const selected = ref(null)
const targetId = ref(null)
const deepBbox = ref(props.bbox)
let deepLinkApplied = false

const visibleRegions = computed(() => regions.value.filter(r => layers[r.kind] !== false))
const activeRegion = computed(() => hovered.value || selected.value)

async function loadRegions() {
  const page = currentPage.value
  if (!page || !page.page_number) {
    regions.value = []
    counts.value = { text: 0, note: 0, story: 0, entity: 0 }
    return
  }
  const data = await getPageRegions(props.document.id, page.page_number)
  regions.value = data.regions || []
  counts.value = data.counts || { text: 0, note: 0, story: 0, entity: 0 }
  applyDeepLink()
}

function ensureLayer(kind) {
  if (layers[kind] === false) layers[kind] = true
}

/**
 * Tiefen-Links: ?bbox=<region-id> springt direkt zur Box.
 * Ohne bbox wird ?highlight= als Textsuche in den Boxen genutzt
 * (z.B. aus Personen-Timeline oder Suchtreffern).
 */
function applyDeepLink() {
  if (deepLinkApplied) return

  if (deepBbox.value) {
    const found = regions.value.find(r => r.id === deepBbox.value)
    if (!found) return // Seite evtl. noch nicht geladen
    deepLinkApplied = true
    deepBbox.value = null
    ensureLayer(found.kind)
    selected.value = found
    targetId.value = found.id
    focusRegion(found.bbox, 1.75)
    return
  }

  if (props.highlight && regions.value.length) {
    const needle = props.highlight.toLowerCase()
    const found = regions.value.find(r => (r.text || '').toLowerCase().includes(needle))
    deepLinkApplied = true
    if (found) {
      ensureLayer(found.kind)
      selected.value = found
      targetId.value = found.id
      focusRegion(found.bbox, 1.75)
    }
  }
}

function selectRegion(region) {
  selected.value = region
  targetId.value = null
  if (region.kind === 'text' && region.text) {
    // Text-Box -> passende Stelle in der Transkription markieren
    highlightQuery.value = region.text
    scrollToMark()
  }
}

async function scrollToMark() {
  await nextTick()
  const el = window.document.querySelector('.transcription-wrapper .tx-highlight')
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

function clearSelection() {
  selected.value = null
}

watch(currentPageIdx, () => {
  resetView()
  imageFailed.value = false
  selected.value = null
  hovered.value = null
  targetId.value = null
  loadRegions()
})

// ─── Seiten-Navigation + Zoom ───────────────────────────────────────────────

function prevPage() {
  if (currentPageIdx.value > 0) currentPageIdx.value--
}

function nextPage() {
  if (currentPageIdx.value < pages.value.length - 1) currentPageIdx.value++
}

function handleImageError() {
  imageFailed.value = true
}

function openReader() {
  readerOpen.value = true
}

onMounted(() => {
  if (props.startPage > 0 && props.startPage < pages.value.length) {
    currentPageIdx.value = props.startPage
  }
  loadRegions()
})

const formattedDate = computed(() => {
  if (!props.document.date) return ''
  const d = new Date(props.document.date)
  return d.toLocaleDateString('de-DE', { day: 'numeric', month: 'long', year: 'numeric' })
})

// ─── Sprung in den Admin-Viewer ────────────────────────────────────────────

const route = useRoute()
const authStore = useAuthStore()

/**
 * Kontext für den Admin-Viewer: die Unit liefert die Seitenliste,
 * die aktuelle Seite und die ausgewählte Box den Fokus,
 * die aktuelle URL den Rückweg.
 */
const adminViewerLink = computed(() => {
  const page = pages.value[currentPageIdx.value] || {}
  return viewerLocation({
    ctx: 'unit',
    unit: props.document.id,
    page: page.id,
    pageno: page.page_number,
    bbox: selected.value?.id || undefined,
    back: route.fullPath
  })
})
</script>

<template>
  <div class="document-dual-view" :class="['epoch-' + (document.epoch || '30er')]">
    <header class="document-header">
      <div class="document-meta">
        <EpochBadge :epoch="document.epoch" />
        <h1 class="document-title">{{ document.title }}</h1>
        <p class="document-date">{{ formattedDate }}</p>
        <div class="document-tags">
          <span v-if="document.document_type" class="tag">{{ document.document_type }}</span>
          <span v-if="document.topic" class="tag">{{ document.topic }}</span>
          <span v-if="document.place" class="tag">{{ document.place }}</span>
        </div>
      </div>
    </header>

    <div v-if="document.summary" class="document-summary">
      <p>{{ document.summary }}</p>
    </div>

    <div class="dual-container">
      <div class="dual-tabs" role="tablist">
        <button role="tab" id="tab-scan" :aria-selected="activeTab === 'scan'"
          class="tab-btn" :class="{ active: activeTab === 'scan' }"
          @click="activeTab = 'scan'">Scan</button>
        <button role="tab" id="tab-transcription" :aria-selected="activeTab === 'transcription'"
          class="tab-btn" :class="{ active: activeTab === 'transcription' }"
          @click="activeTab = 'transcription'">Transkription</button>
        <button v-if="document.persons?.length" role="tab" id="tab-persons"
          :aria-selected="activeTab === 'persons'"
          class="tab-btn" :class="{ active: activeTab === 'persons' }"
          @click="activeTab = 'persons'">Personen</button>
      </div>

      <div class="dual-columns" :class="'tab-' + activeTab">
        <div class="column column-scan">
          <div v-if="pages.length > 1" class="page-nav">
            <button class="page-nav-btn" :disabled="currentPageIdx === 0" @click="prevPage">&larr; Vorherige</button>
            <span class="page-nav-label">Seite {{ currentPageIdx + 1 }} / {{ pages.length }}</span>
            <button class="page-nav-btn" :disabled="currentPageIdx >= pages.length - 1" @click="nextPage">Nächste &rarr;</button>
          </div>

          <div class="scan-toolbar">
            <button class="toolbar-btn" title="Vergrößern" @click="zoomIn" :disabled="scale >= 4">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 5v14M5 12h14"/></svg>
            </button>
            <span class="toolbar-label">{{ Math.round(scale * 100) }}%</span>
            <button class="toolbar-btn" title="Verkleinern" @click="zoomOut" :disabled="scale <= 0.5">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M5 12h14"/></svg>
            </button>
            <button class="toolbar-btn" title="Ansicht zurücksetzen" @click="resetView">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M8 3H5a2 2 0 0 0-2 2v3m18 0V5a2 2 0 0 0-2-2h-3m0 18h3a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2h3"/></svg>
            </button>

            <span class="toolbar-sep" aria-hidden="true"></span>

            <LayerToggles :layers="layers" :counts="counts" @toggle="toggleLayer" />

            <button class="toolbar-btn toolbar-btn-wide" title="Scan im Vollbild lesen" @click="openReader">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M8 3H5a2 2 0 0 0-2 2v3m18 0V5a2 2 0 0 0-2-2h-3m0 18h3a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2h3"/></svg>
              <span class="toolbar-btn-text">Vollbild</span>
            </button>

            <RouterLink
              v-if="authStore.isAuthenticated"
              :to="adminViewerLink"
              class="toolbar-btn toolbar-btn-wide"
              title="Diese Seite im Admin-Viewer öffnen"
            >
              <span class="toolbar-btn-text">Admin-Viewer</span>
            </RouterLink>
          </div>

          <RegionInfoBar
            :region="activeRegion"
            :selected="!!selected && hovered?.id === selected.id"
            @clear="clearSelection"
          />

          <div class="scan-wrapper" ref="scanEl" @wheel.prevent="onWheel" @mousedown.prevent="onMouseDown" @click="onClick">
            <div v-if="currentPage.image_url && !imageFailed" class="scan-stage" ref="stageEl" :style="transformStyle">
              <img
                :src="currentPage.image_url"
                :alt="'Scan Seite ' + (currentPage.page_number || currentPageIdx + 1)"
                class="scan-image"
                @error="handleImageError"
                draggable="false"
              />
              <PageRegionsOverlay
                v-if="visibleRegions.length"
                :regions="visibleRegions"
                :selected-id="selected?.id || null"
                :target-id="targetId"
                @select="selectRegion"
                @hover="hovered = $event"
              />
            </div>
            <div v-else class="scan-placeholder">
              <p>Scan nicht verfügbar</p>
            </div>
          </div>
        </div>

        <div class="column column-transcription">
          <div v-if="!document.transcription" class="transcription-empty">
            <p>Keine Transkription verfügbar.</p>
          </div>
          <div v-else class="transcription-wrapper">
            <p class="transcription-text" v-html="highlightedTranscription"></p>
          </div>
        </div>
      </div>

      <div
        v-if="document.persons?.length"
        class="column column-persons"
        :class="{ 'mobile-visible': activeTab === 'persons' }"
      >
        <h3 class="persons-title">Erwähnte Personen</h3>
        <ul class="persons-list">
          <li v-for="p in document.persons" :key="p.name" class="person-item">
            <RouterLink :to="'/person/' + nameToSlug(p.name)" class="person-link">
              {{ p.name }}
            </RouterLink>
            <span v-if="p.role" class="person-role">{{ p.role }}</span>
          </li>
        </ul>
      </div>
    </div>

    <ScanReader
      v-if="readerOpen"
      :document="document"
      :start-page="currentPageIdx"
      :initial-layers="layers"
      :initial-regions="regions"
      :initial-counts="counts"
      :highlight="highlightQuery"
      :bbox="deepBbox"
      @update-layers="syncLayers"
      @close="readerOpen = false"
    />
  </div>
</template>

<style scoped>
.document-dual-view {
  max-width: var(--grid-max);
  margin: 0 auto;
  padding: var(--space-l);
}

.document-header {
  margin-bottom: var(--space-l);
}

.document-title {
  font-family: var(--font-serif);
  font-size: 2rem;
  margin: var(--space-s) 0;
  line-height: 1.2;
}

.document-date {
  font-family: var(--font-sans);
  font-size: 0.875rem;
  color: var(--color-text-secondary);
  margin-bottom: var(--space-s);
}

.document-tags {
  display: flex;
  gap: var(--space-s);
  flex-wrap: wrap;
}

.tag {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  padding: 2px var(--space-s);
  background: var(--color-epoch-badge);
  border-radius: 4px;
  color: var(--color-text-secondary);
}

.document-summary {
  font-family: var(--font-serif);
  font-size: 1.0625rem;
  line-height: 1.6;
  color: var(--color-text-primary);
  padding: var(--space-l);
  background: var(--color-surface);
  border-radius: 8px;
  margin-bottom: var(--space-l);
  border: 1px solid var(--color-border);
}

.dual-tabs {
  display: none;
  margin-bottom: var(--space-m);
}

.tab-btn {
  font-family: var(--font-sans);
  font-size: 0.9375rem;
  padding: var(--space-s) var(--space-m);
  border: 1px solid var(--color-border);
  background: var(--color-surface);
  cursor: pointer;
}

.tab-btn:first-child { border-radius: 4px 0 0 4px; border-right: none; }
.tab-btn:last-child { border-radius: 0 4px 4px 0; }

.tab-btn.active {
  background: var(--color-epoch-primary);
  color: var(--color-surface);
  border-color: var(--color-epoch-primary);
}

.dual-columns {
  display: grid;
  /* minmax(0, ...) statt 1fr: verhindert, dass der min-Content der Spalte
     (Bild/Toolbar) die Grid-Spur aufbläht und aus dem Grid ausbricht. */
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: var(--space-l);
}

.column {
  min-width: 0;
  background: var(--color-surface);
  border-radius: 8px;
  padding: var(--space-l);
  box-shadow: 0 4px 24px rgba(28, 25, 23, 0.08);
}

.page-nav {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--space-xs);
  margin-bottom: var(--space-m);
}

.page-nav-btn {
  font-family: var(--font-sans);
  font-size: 0.875rem;
  color: var(--color-epoch-primary);
  background: none;
  border: 1px solid var(--color-border);
  padding: var(--space-xs) var(--space-s);
  border-radius: 4px;
  cursor: pointer;
}

.page-nav-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.page-nav-btn:hover:not(:disabled) {
  background: var(--color-epoch-primary);
  color: var(--color-surface);
}

.page-nav-label {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-text-secondary);
}

.scan-toolbar {
  display: flex;
  align-items: center;
  gap: var(--space-xs);
  flex-wrap: wrap;
  margin-bottom: var(--space-s);
}

.toolbar-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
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

.toolbar-btn-wide {
  width: auto;
  padding: 0 var(--space-s);
  gap: 6px;
}

a.toolbar-btn {
  text-decoration: none;
}

.toolbar-btn-text {
  font-family: var(--font-sans);
  font-size: 0.75rem;
}

.toolbar-label {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-text-secondary);
  min-width: 40px;
  text-align: center;
}

.toolbar-sep {
  width: 1px;
  height: 24px;
  background: var(--color-border);
  margin: 0 var(--space-xs);
}

.scan-wrapper {
  min-width: 0;
  min-height: 400px;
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
  /* Nie breiter als der Container - sonst sprengt das Bild die Spalte. */
  max-width: 100%;
  transform-origin: 0 0;
  transition: transform 100ms ease-out;
  will-change: transform;
}

.scan-image {
  display: block;
  max-width: 100%;
  max-height: 600px;
  object-fit: contain;
  pointer-events: none;
}

.scan-placeholder {
  font-family: var(--font-sans);
  color: var(--color-stub);
  padding: var(--space-xl);
}

.transcription-wrapper {
  min-height: 400px;
  max-height: 700px;
  overflow-y: auto;
}

.transcription-text {
  font-family: var(--font-serif);
  font-size: 1rem;
  line-height: 1.75;
  color: var(--color-text-primary);
  white-space: pre-wrap;
}

.transcription-empty {
  font-family: var(--font-sans);
  color: var(--color-stub);
  padding: var(--space-xl);
  text-align: center;
}

.column-persons {
  margin-top: var(--space-l);
}

.persons-title {
  font-family: var(--font-serif);
  font-size: 1.125rem;
  font-weight: 700;
  margin-bottom: var(--space-m);
}

.persons-list {
  list-style: none;
  padding: 0;
  margin: 0;
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-s);
}

.person-item {
  display: inline-flex;
  align-items: center;
  gap: var(--space-xs);
  padding: var(--space-xs) var(--space-s);
  background: var(--color-bg);
  border-radius: 4px;
}

.person-link {
  font-family: var(--font-sans);
  font-size: 0.875rem;
  color: var(--color-epoch-primary);
  text-decoration: none;
  font-weight: 600;
}

.person-link:hover {
  text-decoration: underline;
}

.person-role {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: var(--color-stub);
}

@media (max-width: 767px) {
  .dual-tabs {
    display: flex;
  }

  /* Eine Spalte: inaktive Spalten sind display:none, das Grid darf aber nur
     noch eine Spur haben - sonst steht die sichtbare Spalte auf halber Breite
     und bricht (über ihren min-Content) aus dem Grid aus. */
  .dual-columns {
    grid-template-columns: minmax(0, 1fr);
  }

  .dual-columns .column-scan,
  .dual-columns .column-transcription {
    display: none;
  }

  .dual-columns.tab-scan .column-scan {
    display: block;
  }

  .dual-columns.tab-transcription .column-transcription {
    display: block;
  }

  .column-persons {
    display: none;
  }

  .column-persons.mobile-visible {
    display: block;
  }
}
</style>

<style>
.tx-highlight {
  background: var(--color-epoch-accent);
  color: var(--color-surface);
  padding: 0 2px;
  border-radius: 2px;
}
</style>
