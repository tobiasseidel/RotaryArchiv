<script setup>
import { ref, computed, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAdminStore } from '@/stores/admin'
import { useAuthStore } from '@/stores/auth'
import AdminLayout from '@/components/AdminLayout.vue'
import AdminPageViewer from '@/components/AdminPageViewer.vue'
import {
  contextOf,
  contextLabel,
  contextBackLocation
} from '@/composables/useViewerContext'

const route = useRoute()
const router = useRouter()
const adminStore = useAdminStore()
const authStore = useAuthStore()

const PAGE_SIZE = 50

const pages = ref([])
const total = ref(0)
const loading = ref(false)
// True, wenn eine Neu-Auflistung läuft (ohne „Mehr laden"): die alte
// Liste bleibt stehen, bis die neue da ist -- deshalb braucht die Liste
// eigenen Ladehinweis, sonst sieht man beim Wechsel alte Treffer.
const refreshing = ref(false)
const loadError = ref(null)
const selectedId = ref(null)

const searchText = ref('')
const docFilter = ref('')
const typeFilter = ref('all')
const sort = ref('recent')

// ─── Kontext (siehe composables/useViewerContext.js) ────────────────────────

/** Kontexttypen, für die der Viewer bereits eine eigene Liste kann. */
const CONTEXT_LIST_TYPES = ['unit', 'document', 'search', 'story']

const context = computed(() => contextOf(route.query))
const scopeAll = computed(() => route.query.scope === 'all')
/** Eigene Kontextliste aktiv (Kontext vorhanden, Typ unterstützt, nicht umgeschaltet)? */
const inContext = computed(
  () => CONTEXT_LIST_TYPES.includes(context.value?.type) && !scopeAll.value
)
const isSearchContext = computed(
  () => inContext.value && context.value.type === 'search'
)
const contextTitle = ref('')

// ─── Suchkontext: Trefferliste mit Box-Fokus ────────────────────────────────

const hits = ref([])
const hitsTotal = ref(0)
const searchTruncated = ref(false)
// Welcher Suchweg beschritten wurde. Steht bewusst im Response, weil die zwei
// Wege verschiedene Quellen durchsuchen -- eine Trefferzahl ohne Herkunft
// lässt sich nicht beurteilen.
const suchQuelle = ref('')
// Wie die Anfrage zerlegt wurde: wort | und | gruppe | oder. Steht wie die
// Quelle bewusst im Response -- dieselbe Eingabe liefert je nach Zerlegung
// eine andere Seitenmenge, und der Benutzer muss sehen, welche Regel gegriffen
// hat, sonst ist „mehr Treffer als erwartet" nicht erklärbar.
const suchModus = ref('')
const hitByPage = computed(() => new Map(hits.value.map(h => [h.page_id, h])))

const QUELLE_LABEL = {
  index: 'Wortindex',
  ilike: 'Teilstringsuche (ohne Wortindex)',
  leer: 'kein verwertbarer Suchbegriff'
}
const MODUS_LABEL = {
  wort: '1 Wort',
  und: 'UND · seitenweit',
  gruppe: 'Wortgruppe · benachbart',
  oder: 'ODER'
}
const suchWegLabel = computed(() => {
  if (!suchQuelle.value) return ''
  const name = QUELLE_LABEL[suchQuelle.value] || suchQuelle.value
  const teile = [name]
  if (suchModus.value && MODUS_LABEL[suchModus.value]) {
    teile.push(MODUS_LABEL[suchModus.value])
  }
  return teile.join(' · ')
})

const hitIndex = computed(() => {
  const raw = Number(route.query.hit)
  return Number.isInteger(raw) && raw >= 0 && raw < hits.value.length ? raw : null
})
const activeHit = computed(() =>
  hitIndex.value !== null ? hits.value[hitIndex.value] : null
)
/** Box, die der Viewer fokussieren soll: aktiver Treffer schlägt ?bbox=. */
const focusRegionId = computed(() => {
  if (activeHit.value) return activeHit.value.region_id || null
  return route.query.bbox || null
})

const contextBack = computed(() => contextBackLocation(route.query))
const contextCountLabel = computed(() => {
  if (!inContext.value) return `Gesamtliste · ${total.value} Seiten`
  if (context.value.type === 'search') {
    // Während des Ladens sind hits/hitsTotal bereits auf 0 -- ohne diesen
    // Zweig stünde hier mitten in der Suche „0 Treffer", als gäbe es keine.
    if (loading.value) return 'Suche lädt …'
    const loaded = pages.value.length
    const where = searchTruncated.value
      ? `auf den ersten ${loaded} von ${total.value} Seiten`
      : `auf ${loaded} ${loaded === 1 ? 'Seite' : 'Seiten'}`
    const weg = suchWegLabel.value ? ` · ${suchWegLabel.value}` : ''
    return `${hitsTotal.value} Treffer ${where}${weg}`
  }
  if (loading.value) return 'Lädt …'
  if (context.value.type === 'unit') return `${total.value} Seiten in dieser Unit`
  if (context.value.type === 'story') {
    return `${total.value} Seiten mit Quellenbelegen`
  }
  return `${total.value} Seiten in diesem Dokument`
})

const typeOptions = [
  { value: 'all', label: 'Alle Seiten' },
  { value: 'bbox', label: 'Mit BBox' },
  { value: 'no-bbox', label: 'Ohne BBox' },
  { value: 'ocr', label: 'Mit OCR' },
  { value: 'no-ocr', label: 'Ohne OCR' },
  { value: 'unassigned', label: 'Ohne Unit' }
]

const sortOptions = [
  { value: 'recent', label: 'Neueste zuerst' },
  { value: 'oldest', label: 'Älteste zuerst' },
  { value: 'document', label: 'Nach Dokument' }
]

const canReview = computed(() => authStore.isEditor)
/** Suchkontext läuft alles auf einmal - kein „Mehr laden“. */
const hasMore = computed(
  () => !isSearchContext.value && pages.value.length < total.value
)

function buildParams(offset) {
  const params = new URLSearchParams()
  params.set('limit', String(PAGE_SIZE))
  params.set('offset', String(offset))

  if (inContext.value) {
    // Kontextliste: Seiten der Unit, des PDFs oder einer Story-Belegkette,
    // immer in Dokumentreihenfolge.
    params.set('sort', 'document')
    if (context.value.type === 'unit') params.set('unit_id', context.value.unit)
    else if (context.value.type === 'document') {
      params.set('document_id', context.value.document)
    } else if (context.value.type === 'story') {
      params.set('story_id', context.value.story)
    }
    return params
  }

  params.set('sort', sort.value)
  const term = searchText.value.trim()
  if (term) params.set('q', term)
  if (docFilter.value) params.set('document_id', docFilter.value)
  if (typeFilter.value === 'bbox') params.set('has_bbox', 'true')
  else if (typeFilter.value === 'no-bbox') params.set('has_bbox', 'false')
  else if (typeFilter.value === 'ocr') params.set('has_ocr', 'true')
  else if (typeFilter.value === 'no-ocr') params.set('has_ocr', 'false')
  else if (typeFilter.value === 'unassigned') params.set('only_unassigned', 'true')
  return params
}

// laeuft. Ergebnisse aus abgelaengerten Aufrufen werden verworfen:
// sonst kann eine langsamere alte Suche die neuere ueberschreiben.
let loadSeq = 0

async function loadPages({ append = false } = {}) {
  const req = ++loadSeq
  loading.value = true
  if (!append) refreshing.value = true
  loadError.value = null
  if (!append) {
    hits.value = []
    hitsTotal.value = 0
    searchTruncated.value = false
  }
  try {
    if (isSearchContext.value && !append) {
      await loadSearchContext(req)
      return
    }
    const params = buildParams(append ? pages.value.length : 0)
    const res = await fetch(`/api/pages?${params}`, { credentials: 'include' })
    if (res.status === 401 || res.status === 403) {
      throw new Error('Anmeldung erforderlich')
    }
    if (!res.ok) throw new Error(`Seitenliste konnte nicht geladen werden (${res.status})`)
    const data = await res.json()
    if (req !== loadSeq) return // zwischenzeitlich neu gestartet
    total.value = data.total || 0
    const list = data.pages || []
    pages.value = append ? [...pages.value, ...list] : list
    if (!append && inContext.value && list.length) {
      // Nur Unit/Dokument zeigen den Dokumenttitel; Story-Label kommt aus
      // dem Kontext (Slug), die Titel wären die der ersten Belegseite.
      const titled = ['unit', 'document'].includes(context.value?.type)
      if (titled) contextTitle.value = docLabel(list[0])
    }
  } catch (e) {
    if (req !== loadSeq) return // alter Fehler, nicht mehr relevant
    loadError.value = e.message || 'Seitenliste konnte nicht geladen werden'
    if (!append) {
      pages.value = []
      total.value = 0
    }
  } finally {
    if (req === loadSeq) {
      loading.value = false
      refreshing.value = false
    }
  }
}

/**
 * Volltextsuche (ctx=search): eine Liste mit Trefferseiten plus einer
 * flachen Trefferliste mit Region-ID für den Box-Fokus.
 */
async function loadSearchContext(req) {
  const term = String(route.query.q || '').trim()
  if (!term) throw new Error('Kein Suchbegriff angegeben')

  const params = new URLSearchParams({ q: term, limit: '500' })
  const res = await fetch(`/api/pages/search?${params}`, { credentials: 'include' })
  if (res.status === 401 || res.status === 403) {
    throw new Error('Anmeldung erforderlich')
  }
  if (!res.ok) throw new Error(`Suche konnte nicht geladen werden (${res.status})`)

  const data = await res.json()
  if (req !== loadSeq) return // abgelaengerte Suche -- nicht ueberschreiben
  pages.value = data.pages || []
  hits.value = data.hits || []
  hitsTotal.value = data.total_hits || 0
  total.value = data.total_pages || 0
  searchTruncated.value = !!data.truncated
  suchQuelle.value = data.quelle || ''
  suchModus.value = data.modus || ''
}

function loadMore() {
  if (!loading.value) loadPages({ append: true })
}

// ─── Filter ─────────────────────────────────────────────────────────────────

let searchTimer = null
watch(searchText, () => {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => loadPages(), 300)
})
watch([docFilter, typeFilter, sort], () => loadPages())

// ─── Kontextwechsel: Liste neu aufbauen, Auswahl neu setzen ────────────────

function applyContextSelection() {
  if (selectedId.value) return // gewählte Seite (z.B. aus ?page=) bleibt bestehen
  if (!context.value || !pages.value.length) return
  if (activeHit.value) {
    selectedId.value = activeHit.value.page_id
    return
  }
  const hint = Number(route.query.pageno) || null
  const target = (hint && pages.value.find(p => p.page_number === hint)) || pages.value[0]
  if (target) selectedId.value = target.id
}

watch(
  () =>
    [
      route.query.ctx,
      route.query.unit,
      route.query.document,
      route.query.story,
      route.query.q
    ].join('|'),
  async () => {
    contextTitle.value = ''
    selectedId.value = null
    await loadPages()
    applyContextSelection()
  }
)

watch(
  () => route.query.scope,
  async () => {
    await loadPages()
    applyContextSelection()
  }
)

function toggleScope() {
  const query = { ...route.query }
  if (scopeAll.value) delete query.scope
  else query.scope = 'all'
  router.replace({ query })
}

// ─── Auswahl <-> Deep-Link (?page=) ─────────────────────────────────────────

/** Nach dem Initialisieren dürfen Treffer-/Box-Fokus bereinigt werden. */
let ready = false

watch(selectedId, id => {
  const query = { ...route.query }
  if (id) query.page = String(id)
  else delete query.page

  // Treffer- bzw. Box-Fokus nur behalten, wenn er zu der Seite gehört.
  const hit = activeHit.value
  if (ready && (!hit || hit.page_id !== id)) {
    delete query.hit
    delete query.bbox
  }

  const changed =
    Object.keys(query).length !== Object.keys(route.query).length ||
    Object.entries(query).some(
      ([key, value]) => String(value) !== String(route.query[key])
    )
  if (changed) router.replace({ query })
})

watch(
  () => route.query.page,
  value => {
    const id = Number(value) || null
    if (id !== selectedId.value) selectedId.value = id
  }
)

const selectedIndex = computed(() =>
  pages.value.findIndex(p => p.id === selectedId.value)
)
const hasPrev = computed(() => selectedIndex.value > 0)
const hasNext = computed(
  () => selectedIndex.value >= 0 && selectedIndex.value < pages.value.length - 1
)
const listCount = computed(() =>
  isSearchContext.value ? pages.value.length : total.value
)
const positionLabel = computed(() =>
  selectedIndex.value >= 0 ? `${selectedIndex.value + 1} / ${listCount.value}` : ''
)

function goPrev() {
  if (hasPrev.value) selectedId.value = pages.value[selectedIndex.value - 1].id
}

async function goNext() {
  if (hasNext.value) {
    selectedId.value = pages.value[selectedIndex.value + 1].id
    return
  }
  if (hasMore.value) {
    // Am Ende des geladenen Ausschnitts: weiterladen, dann weiterblättern.
    await loadMore()
    const next = pages.value[selectedIndex.value + 1]
    if (next) selectedId.value = next.id
  }
}

// ─── Treffernavigation (ctx=search) ─────────────────────────────────────────

const hitPositionLabel = computed(() => {
  if (!hits.value.length) return ''
  if (hitIndex.value === null) return `${hits.value.length} Treffer`
  return `Treffer ${hitIndex.value + 1} / ${hits.value.length}`
})

/** Zum (vorherigen/nächsten) Treffer springen: Seite + Box-Fokus + ?hit=. */
function goToHit(step) {
  if (!hits.value.length) return
  const count = hits.value.length
  let next
  if (hitIndex.value === null) next = step > 0 ? 0 : count - 1
  else next = (((hitIndex.value + step) % count) + count) % count

  const hit = hits.value[next]
  const query = { ...route.query, page: String(hit.page_id), hit: String(next) }
  delete query.bbox // Der Treffer liefert seinen eigenen Fokus.
  router.replace({ query })
}

const docLabel = page => page.document_title || page.document_filename || `Dokument ${page.document_id}`

function thumbUrl(page) {
  return `${page.preview_url}?thumbnail=true`
}

function onThumbError(e) {
  if (e.target) e.target.classList.add('thumb-broken')
}

onMounted(async () => {
  const fromQuery = Number(route.query.page) || null
  if (fromQuery) selectedId.value = fromQuery
  adminStore.fetchDocuments({ limit: 500 }).catch(() => {})
  await loadPages()
  if (!selectedId.value) applyContextSelection()
  ready = true
})
</script>

<template>
  <AdminLayout>
    <div class="pages-page">
      <div class="page-header">
        <div class="page-heading">
          <h1 class="page-title">Seiten</h1>
          <p v-if="!context" class="page-sub">
            Alle Seiten aus den PDFs – unabhängig davon, ob daraus eine Dokument-Unit wurde.
          </p>
        </div>
        <span class="page-count">{{ total }} Seiten</span>
      </div>

      <div v-if="context" class="context-bar">
        <RouterLink :to="contextBack" class="context-back">&larr; Zurück</RouterLink>
        <div class="context-info">
          <span class="context-title">{{ contextTitle || contextLabel(route.query) }}</span>
          <span class="context-sub">{{ contextCountLabel }}</span>
          <span v-if="activeHit?.snippet" class="hit-snippet">&hellip;{{ activeHit.snippet }}&hellip;</span>
        </div>
        <div v-if="isSearchContext" class="hit-nav">
          <button
            type="button"
            class="hit-btn"
            :disabled="!hits.length"
            title="Vorheriger Treffer"
            @click="goToHit(-1)"
          >&lsaquo; Vorheriger</button>
          <span class="hit-pos">{{ hitPositionLabel }}</span>
          <button
            type="button"
            class="hit-btn"
            :disabled="!hits.length"
            title="Nächster Treffer"
            @click="goToHit(1)"
          >Nächster &rsaquo;</button>
        </div>
        <button type="button" class="context-toggle" @click="toggleScope">
          {{ scopeAll ? 'Kontextliste zeigen' : 'Gesamte Liste' }}
        </button>
      </div>

      <div v-if="!inContext" class="filters">
        <input
          v-model="searchText"
          type="search"
          class="search-input"
          placeholder="Titel, Dateiname oder Seiten-ID suchen..."
        />
        <select v-model="docFilter" class="filter-select">
          <option value="">Alle Dokumente</option>
          <option
            v-for="doc in adminStore.documents"
            :key="doc.id"
            :value="String(doc.id)"
          >
            {{ doc.title || doc.filename }}
          </option>
        </select>
        <select v-model="typeFilter" class="filter-select">
          <option v-for="opt in typeOptions" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </option>
        </select>
        <select v-model="sort" class="filter-select">
          <option v-for="opt in sortOptions" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </option>
        </select>
      </div>

      <div class="pages-layout">
        <aside class="pages-panel" aria-label="Seitenliste">
          <div v-if="loading && (!pages.length || refreshing)" class="list-state">Lade Seiten…</div>
          <div v-else-if="loadError" class="list-state list-error">{{ loadError }}</div>
          <div v-else-if="!pages.length" class="list-state">Keine Seiten gefunden</div>

          <ul v-else class="page-items">
            <li v-for="page in pages" :key="page.id">
              <button
                type="button"
                class="page-item"
                :class="{ active: page.id === selectedId }"
                :aria-current="page.id === selectedId ? 'true' : undefined"
                @click="selectedId = page.id"
              >
                <img
                  :src="thumbUrl(page)"
                  :alt="`Seite ${page.page_number ?? ''}`"
                  class="page-thumb"
                  loading="lazy"
                  @error="onThumbError"
                />
                <span class="page-item-main">
                  <span class="page-item-title" :title="docLabel(page)">{{ docLabel(page) }}</span>
                  <span class="page-item-sub">Seite {{ page.page_number ?? '–' }}</span>
                  <span class="page-item-badges">
                    <span
                      v-if="page.hit_count"
                      class="badge badge-hit"
                      :title="hitByPage.get(page.id)?.snippet"
                    >
                      {{ page.hit_count }} Treffer
                    </span>
                    <span class="badge" :class="page.has_bbox ? 'badge-ok' : 'badge-muted'">
                      {{ page.has_bbox ? 'BBox' : page.has_ocr ? `${page.ocr_count} OCR` : 'ohne OCR' }}
                    </span>
                    <span class="badge" :class="page.assigned ? 'badge-info' : 'badge-muted'">
                      {{ page.assigned ? `Unit ${page.unit_ids.join(', ')}` : 'ohne Unit' }}
                    </span>
                  </span>
                </span>
              </button>
            </li>
          </ul>

          <button
            v-if="pages.length && hasMore"
            type="button"
            class="load-more"
            :disabled="loading"
            @click="loadMore"
          >
            {{ loading ? 'Lade…' : `Mehr laden (${pages.length} von ${total})` }}
          </button>
        </aside>

        <AdminPageViewer
          v-if="selectedId"
          :page-id="selectedId"
          :focus-region="focusRegionId"
          :can-review="canReview"
          :has-prev="hasPrev"
          :has-next="hasNext || hasMore"
          :position-label="positionLabel"
          @prev="goPrev"
          @next="goNext"
        />
        <div v-else class="viewer-empty">
          <p>Seite aus der Liste wählen, um sie anzuzeigen.</p>
        </div>
      </div>
    </div>
  </AdminLayout>
</template>

<style scoped>
.pages-page {
  /* Kein max-width: Master-Detail darf die volle Admin-Breite nutzen. */
  --viewer-h: clamp(380px, 56vh, 820px);
}

.page-header {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--space-m);
  flex-wrap: wrap;
  margin-bottom: var(--space-m);
}

.page-title {
  font-family: var(--font-serif);
  font-size: 1.5rem;
  color: var(--color-text-primary);
  margin: 0;
}

.page-sub {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-stub);
  margin: 4px 0 0;
}

.page-count {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-stub);
  white-space: nowrap;
}

.filters {
  display: flex;
  gap: var(--space-s);
  flex-wrap: wrap;
  margin-bottom: var(--space-m);
}

.search-input {
  flex: 1;
  min-width: 220px;
  padding: var(--space-s) var(--space-m);
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-text-primary);
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 4px;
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
  max-width: 240px;
}

.search-input:focus,
.filter-select:focus {
  outline: none;
  border-color: var(--color-epoch-primary);
}

.pages-layout {
  display: grid;
  /* minmax(0, ...) verhindert min-Content-Aufblähung (Bild/Toolbar). */
  grid-template-columns: minmax(240px, 300px) minmax(0, 1fr);
  gap: var(--space-m);
  align-items: start;
}

/* ─── Kontextleiste ─────────────────────────────────────────────────────── */

.context-bar {
  display: flex;
  align-items: center;
  gap: var(--space-m);
  flex-wrap: wrap;
  padding: var(--space-s) var(--space-m);
  margin-bottom: var(--space-m);
  background: var(--color-bg);
  border: 1px solid var(--color-border);
  border-left: 3px solid var(--color-epoch-primary);
  border-radius: 4px;
}

.context-back {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  font-weight: 600;
  color: var(--color-epoch-primary);
  text-decoration: none;
  white-space: nowrap;
}

.context-back:hover {
  text-decoration: underline;
}

.context-info {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
  flex: 1;
}

.context-title {
  font-family: var(--font-sans);
  font-size: 0.875rem;
  font-weight: 600;
  color: var(--color-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.context-sub {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: var(--color-stub);
}

.context-toggle {
  padding: var(--space-s) var(--space-m);
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: var(--color-text-secondary);
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 4px;
  cursor: pointer;
  white-space: nowrap;
}

.context-toggle:hover {
  border-color: var(--color-epoch-primary);
  color: var(--color-epoch-primary);
}

.hit-snippet {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  font-style: italic;
  color: var(--color-text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

/* ─── Treffernavigation ─────────────────────────────────────────────────── */

.hit-nav {
  display: flex;
  align-items: center;
  gap: var(--space-xs);
}

.hit-btn {
  padding: var(--space-s) var(--space-m);
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: var(--color-text-secondary);
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 4px;
  cursor: pointer;
  white-space: nowrap;
}

.hit-btn:hover:not(:disabled) {
  border-color: var(--color-epoch-primary);
  color: var(--color-epoch-primary);
}

.hit-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.hit-pos {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--color-epoch-primary);
  white-space: nowrap;
}

/* ─── Liste ───────────────────────────────────────────────────────────── */

.pages-panel {
  min-width: 0;
  height: var(--viewer-h);
  display: flex;
  flex-direction: column;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 6px;
  overflow: hidden;
}

.page-items {
  list-style: none;
  margin: 0;
  padding: var(--space-xs);
  overflow-y: auto;
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.page-item {
  width: 100%;
  display: flex;
  align-items: stretch;
  gap: var(--space-s);
  padding: var(--space-xs);
  background: var(--color-surface);
  border: 1px solid transparent;
  border-radius: 4px;
  cursor: pointer;
  text-align: left;
}

.page-item:hover {
  background: var(--color-bg);
  border-color: var(--color-border);
}

.page-item.active {
  background: var(--color-bg);
  border-color: var(--color-epoch-primary);
}

.page-thumb {
  width: 44px;
  height: 60px;
  flex-shrink: 0;
  object-fit: cover;
  object-position: top;
  border: 1px solid var(--color-border);
  border-radius: 3px;
  background: var(--color-bg);
}

.page-thumb.thumb-broken {
  opacity: 0.25;
}

.page-item-main {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
  justify-content: center;
}

.page-item-title {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--color-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.page-item-sub {
  font-family: var(--font-sans);
  font-size: 0.6875rem;
  color: var(--color-text-secondary);
}

.page-item-badges {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
}

.badge {
  font-family: var(--font-sans);
  font-size: 0.625rem;
  font-weight: 600;
  padding: 1px 5px;
  border-radius: 3px;
  white-space: nowrap;
}

.badge-ok { background: #D1FAE5; color: #065F46; }
.badge-info { background: #DBEAFE; color: #1E40AF; }
.badge-muted { background: #E5E7EB; color: #4B5563; }
.badge-hit { background: #FEF3C7; color: #92400E; }

.load-more {
  margin: var(--space-xs);
  padding: var(--space-s);
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: var(--color-text-secondary);
  background: var(--color-bg);
  border: 1px solid var(--color-border);
  border-radius: 4px;
  cursor: pointer;
}

.load-more:hover:not(:disabled) {
  border-color: var(--color-epoch-primary);
  color: var(--color-epoch-primary);
}

.load-more:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.list-state {
  padding: var(--space-l);
  text-align: center;
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-stub);
}

.list-error {
  color: #B91C1C;
}

.viewer-empty {
  height: var(--viewer-h);
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--color-surface);
  border: 1px dashed var(--color-border);
  border-radius: 6px;
  font-family: var(--font-sans);
  font-size: 0.875rem;
  color: var(--color-stub);
}

@media (max-width: 900px) {
  .pages-page {
    --viewer-h: clamp(320px, 50vh, 600px);
  }

  .pages-layout {
    grid-template-columns: minmax(0, 1fr);
  }

  .pages-panel {
    height: 320px;
  }
}
</style>
