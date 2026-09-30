<script setup>
import { ref, reactive, computed, watch, onMounted, onUnmounted, nextTick } from 'vue'
import { useRoute } from 'vue-router'
import { useApi } from '@/composables/useApi'
import { useScanZoom } from '@/composables/useScanZoom'
import { viewerLocation } from '@/composables/useViewerContext'
import { useAuthStore } from '@/stores/auth'
import PageRegionsOverlay from './PageRegionsOverlay.vue'
import LayerToggles from './LayerToggles.vue'
import RegionInfoBar from './RegionInfoBar.vue'

const props = defineProps({
  document: { type: Object, required: true },
  startPage: { type: Number, default: 0 },
  initialLayers: {
    type: Object,
    default: () => ({ text: true, note: true, story: true, entity: true })
  },
  highlight: { type: String, default: null },
  bbox: { type: String, default: null },
  initialRegions: { type: Array, default: () => [] },
  initialCounts: {
    type: Object,
    default: () => ({ text: 0, note: 0, story: 0, entity: 0 })
  }
})

const emit = defineEmits(['close', 'update-layers'])

const { getPageRegions } = useApi()
const {
  scanEl, stageEl, scale, transformStyle, resetView,
  zoomIn, zoomOut, onWheel, onMouseDown, onClick, focusRegion
} = useScanZoom()

const pages = computed(() => props.document.pages || [])
const currentPageIdx = ref(Math.min(props.startPage, Math.max(0, pages.value.length - 1)))
const currentPage = computed(() => pages.value[currentPageIdx.value] || {})

const regions = ref([...props.initialRegions])
const counts = ref({ ...props.initialCounts })
const layers = reactive({ ...props.initialLayers })
const hovered = ref(null)
const selected = ref(null)
const targetId = ref(null)

const visibleRegions = computed(() => regions.value.filter(r => layers[r.kind] !== false))
const activeRegion = computed(() => hovered.value || selected.value)

const pagesLabel = computed(
  () => `Seite ${currentPageIdx.value + 1} / ${pages.value.length}`
)

const route = useRoute()
const authStore = useAuthStore()

/** Sprung in den Admin-Viewer mit Unit-Kontext, Seiten- und Box-Fokus. */
const adminViewerLink = computed(() => {
  const page = currentPage.value || {}
  return viewerLocation({
    ctx: 'unit',
    unit: props.document.id,
    page: page.id,
    pageno: page.page_number,
    bbox: selected.value?.id || undefined,
    back: route.fullPath
  })
})

async function loadRegions() {
  const page = currentPage.value
  if (!page?.page_number) {
    regions.value = []
    counts.value = { text: 0, note: 0, story: 0, entity: 0 }
    return
  }
  const data = await getPageRegions(props.document.id, page.page_number)
  regions.value = data.regions || []
  counts.value = data.counts || { text: 0, note: 0, story: 0, entity: 0 }
}

function ensureLayer(kind) {
  if (layers[kind] === false) layers[kind] = true
}

function applyDeepLink() {
  if (props.bbox) {
    const found = regions.value.find(r => r.id === props.bbox)
    if (found) {
      ensureLayer(found.kind)
      selected.value = found
      targetId.value = found.id
      focusRegion(found.bbox, 1.75)
      return
    }
  }
  if (props.highlight) {
    const needle = props.highlight.toLowerCase()
    const found = regions.value.find(r => (r.text || '').toLowerCase().includes(needle))
    if (found) {
      ensureLayer(found.kind)
      selected.value = found
      targetId.value = found.id
      focusRegion(found.bbox, 1.75)
    }
  }
}

function gotoPage(idx) {
  if (idx < 0 || idx >= pages.value.length) return
  currentPageIdx.value = idx
}

watch(currentPageIdx, async () => {
  resetView()
  selected.value = null
  hovered.value = null
  targetId.value = null
  await loadRegions()
})

function toggleLayer(kind) {
  layers[kind] = !layers[kind]
  emit('update-layers', { ...layers })
}

function selectRegion(region) {
  selected.value = region
  targetId.value = null
}

function onKeydown(e) {
  if (e.key === 'Escape') {
    e.preventDefault()
    emit('close')
  } else if (e.key === 'ArrowRight') {
    e.preventDefault()
    gotoPage(currentPageIdx.value + 1)
  } else if (e.key === 'ArrowLeft') {
    e.preventDefault()
    gotoPage(currentPageIdx.value - 1)
  } else if (e.key === '+' || e.key === '=') {
    e.preventDefault()
    zoomIn()
  } else if (e.key === '-') {
    e.preventDefault()
    zoomOut()
  } else if (e.key === '0') {
    e.preventDefault()
    resetView()
  }
}

let previousOverflow = ''

onMounted(async () => {
  previousOverflow = window.document.body.style.overflow
  window.document.body.style.overflow = 'hidden'
  window.addEventListener('keydown', onKeydown)
  await nextTick()
  applyDeepLink()
})

onUnmounted(() => {
  window.document.body.style.overflow = previousOverflow
  window.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <Teleport to="body">
    <div class="scan-reader" :class="'epoch-' + (document.epoch || '30er')" role="dialog" aria-modal="true" aria-label="Scan-Vollbild" @click.self="emit('close')">
      <header class="reader-header">
        <div class="reader-title">
          <span class="reader-doc">{{ document.title }}</span>
          <span v-if="pages.length > 1" class="reader-pages">{{ pagesLabel }}</span>
        </div>
        <div class="reader-nav">
          <button
            v-if="pages.length > 1"
            type="button"
            class="reader-btn"
            :disabled="currentPageIdx === 0"
            @click="gotoPage(currentPageIdx - 1)"
          >&larr;</button>
          <button
            v-if="pages.length > 1"
            type="button"
            class="reader-btn"
            :disabled="currentPageIdx >= pages.length - 1"
            @click="gotoPage(currentPageIdx + 1)"
          >&rarr;</button>
          <RouterLink
            v-if="authStore.isAuthenticated && currentPage.id"
            :to="adminViewerLink"
            class="reader-btn"
            title="Diese Seite im Admin-Viewer öffnen"
          >Admin-Viewer</RouterLink>
          <button type="button" class="reader-btn reader-close" @click="emit('close')">
            Schließen <kbd>Esc</kbd>
          </button>
        </div>
      </header>

      <div
        class="reader-stage"
        ref="scanEl"
        @wheel.prevent="onWheel"
        @mousedown.prevent="onMouseDown"
        @click="onClick"
      >
        <div v-if="currentPage.image_url" class="reader-canvas" ref="stageEl" :style="transformStyle">
          <img
            :src="currentPage.image_url"
            :alt="'Scan Seite ' + (currentPage.page_number || currentPageIdx + 1)"
            class="reader-image"
            draggable="false"
          />
          <PageRegionsOverlay
            :regions="visibleRegions"
            :selected-id="selected?.id || null"
            :target-id="targetId"
            @select="selectRegion"
            @hover="hovered = $event"
          />
        </div>
        <div v-else class="scan-placeholder">Scan nicht verfügbar</div>
      </div>

      <footer class="reader-footer">
        <div class="reader-zoom">
          <button type="button" class="reader-btn" title="Verkleinern (-)" @click="zoomOut">&minus;</button>
          <span class="reader-zoom-label">{{ Math.round(scale * 100) }}%</span>
          <button type="button" class="reader-btn" title="Vergrößern (+)" @click="zoomIn">+</button>
          <button type="button" class="reader-btn" title="Ansicht zurücksetzen (0)" @click="resetView">↺</button>
        </div>

        <LayerToggles :layers="layers" :counts="counts" @toggle="toggleLayer" />

        <RegionInfoBar
          :region="activeRegion"
          :selected="!!selected && hovered?.id === selected.id"
          @clear="selected = null"
        />

        <p class="reader-hint">
          Pfeiltasten = Seiten wechseln · +/− = Zoom · Esc = schließen
        </p>
      </footer>
    </div>
  </Teleport>
</template>

<style scoped>
.scan-reader {
  position: fixed;
  inset: 0;
  z-index: 1000;
  display: flex;
  flex-direction: column;
  background: #16130F;
  color: #F5F1EA;
}

.reader-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-m);
  padding: var(--space-s) var(--space-m);
  background: rgba(0, 0, 0, 0.35);
  border-bottom: 1px solid rgba(255, 255, 255, 0.12);
}

.reader-title {
  display: flex;
  align-items: baseline;
  gap: var(--space-m);
  min-width: 0;
}

.reader-doc {
  font-family: var(--font-serif);
  font-size: 1rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.reader-pages {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: rgba(245, 241, 234, 0.65);
  flex: none;
}

.reader-nav {
  display: flex;
  gap: var(--space-xs);
  flex: none;
}

.reader-btn {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  padding: 6px 10px;
  background: rgba(255, 255, 255, 0.08);
  border: 1px solid rgba(255, 255, 255, 0.2);
  border-radius: 4px;
  color: #F5F1EA;
  cursor: pointer;
}

.reader-btn:hover:not(:disabled) {
  background: rgba(255, 255, 255, 0.18);
}

a.reader-btn {
  text-decoration: none;
}

.reader-btn:disabled {
  opacity: 0.35;
  cursor: not-allowed;
}

.reader-close kbd {
  font-family: var(--font-sans);
  font-size: 0.6875rem;
  opacity: 0.7;
  margin-left: 4px;
}

.reader-stage {
  flex: 1;
  min-height: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
  position: relative;
  user-select: none;
}

.reader-canvas {
  position: relative;
  display: inline-block;
  max-width: 100%;
  transform-origin: 0 0;
  transition: transform 100ms ease-out;
  will-change: transform;
}

.reader-image {
  display: block;
  max-width: calc(100vw - 4rem);
  max-height: calc(100vh - 11rem);
  object-fit: contain;
  pointer-events: none;
  box-shadow: 0 8px 40px rgba(0, 0, 0, 0.55);
}

.scan-placeholder {
  font-family: var(--font-sans);
  color: rgba(245, 241, 234, 0.6);
  padding: var(--space-xl);
}

.reader-footer {
  display: flex;
  align-items: center;
  gap: var(--space-m);
  flex-wrap: wrap;
  padding: var(--space-s) var(--space-m);
  background: rgba(0, 0, 0, 0.35);
  border-top: 1px solid rgba(255, 255, 255, 0.12);
}

.reader-zoom {
  display: flex;
  align-items: center;
  gap: var(--space-xs);
}

.reader-zoom-label {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  min-width: 42px;
  text-align: center;
  color: rgba(245, 241, 234, 0.75);
}

.reader-footer :deep(.layer-btn) {
  background: rgba(255, 255, 255, 0.06);
  border-color: rgba(255, 255, 255, 0.2);
  color: rgba(245, 241, 234, 0.85);
}

.reader-footer :deep(.layer-btn.active) {
  border-color: rgba(255, 255, 255, 0.65);
}

.reader-footer :deep(.layer-count) {
  color: rgba(245, 241, 234, 0.55);
}

.reader-footer :deep(.region-info) {
  flex: 1;
  min-width: 220px;
  background: rgba(255, 255, 255, 0.06);
  border-color: rgba(255, 255, 255, 0.18);
}

.reader-footer :deep(.info-text) {
  color: #F5F1EA;
}

.reader-footer :deep(.info-link) {
  color: #9EC7A8;
}

.reader-hint {
  width: 100%;
  margin: 0;
  font-family: var(--font-sans);
  font-size: 0.6875rem;
  color: rgba(245, 241, 234, 0.45);
}
</style>
