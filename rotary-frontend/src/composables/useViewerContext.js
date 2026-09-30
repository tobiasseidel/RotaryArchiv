/**
 * URL-Vertrag für Sprünge in den Admin Page Viewer (/admin/seiten).
 *
 * Query-Parameter:
 *   page     Admin-Seiten-ID (PageListEntry.id) – die zentrale Auswahl
 *   ctx      Kontexttyp: unit | document | search | story (weitere folgen: person …)
 *   story    Story-ID        (ctx=story)
 *   story_slug Story-Slug     (Kontextlabel + Rückweg der Story)
 *   person   Personen-Slug   (ctx=person)
 *   note     Notiz-ID        (ctx=note)
 *   unit     DocumentUnit-ID   (ctx=unit)
 *   document PDF-Dokument-ID   (ctx=document)
 *   pageno   Seitennummer als Auflösungshinweis, wenn keine Seiten-ID bekannt ist
 *   bbox     Region-ID, die im Viewer fokussiert werden soll
 *   scope    "all" blendet zusätzlich zur Kontextliste die Gesamtliste ein
 *   hit      Index des aktiven Treffers in der Trefferliste (ctx=search)
 *   back     optionaler Rückweg-Override (muss ein interner Pfad sein)
 *
 * Der Kontexttyp leitet den Rückweg ab; `back` schlägt diese Ableitung vor.
 * Die Ergebnisliste selbst steht nie in der URL – sie wird bei Reload/Sprung
 * neu aus denselben Parametern aufgebaut.
 */

const CONTEXT_TYPES = {
  unit: {
    label: query => (query.unit ? `Unit #${query.unit}` : 'Unit-Kontext'),
    back: query => ({ path: `/dokument/${query.unit}` })
  },
  document: {
    label: () => 'Dokument-Kontext',
    back: () => ({ path: '/admin/dokumente' })
  },
  search: {
    label: query => (query.q ? `Suche „${query.q}“` : 'Suche'),
    back: query => ({ path: '/suche', query: query.q ? { q: query.q } : undefined })
  },
  story: {
    label: query =>
      query.story_slug
        ? `Story „${query.story_slug}“`
        : query.story
          ? `Story #${query.story}`
          : 'Story',
    // Slug ist zuverlässig, ohne Slug zurück zur Story-Liste.
    back: query =>
      query.story_slug
        ? { path: `/geschichte/${query.story_slug}` }
        : { path: '/admin/stories' }
  },
  person: {
    label: query => (query.person ? `Person „${query.person}“` : 'Person'),
    back: query => ({ path: `/person/${query.person}` })
  },
  note: {
    label: () => 'Notizen',
    back: () => ({ path: '/admin/notizen' })
  },
  units: {
    label: () => 'Units',
    back: () => ({ path: '/admin/units' })
  }
}

/** Kontext aus der Query lesen; null, wenn keiner angegeben ist. */
export function contextOf(query) {
  const type = query?.ctx
  const def = CONTEXT_TYPES[type]
  if (!def) return null
  return { type, ...query }
}

/** Rückweg: back-Override, sonst aus dem Kontexttyp ableiten. */
export function contextBackLocation(query) {
  const explicit = safeFullPath(query?.back)
  if (explicit) return explicit
  const def = CONTEXT_TYPES[query?.ctx]
  return def ? def.back(query) : { path: '/' }
}

/** Kurzlabel für die Kontextleiste (bis ein Titel geladen ist). */
export function contextLabel(query) {
  const def = CONTEXT_TYPES[query?.ctx]
  return def ? def.label(query) : ''
}

/** Lokation des Viewers mit Kontext, Fokus und optionalem Rückweg. */
export function viewerLocation(params = {}) {
  const query = {}
  const copy = [
    'page', 'ctx', 'unit', 'document', 'story', 'story_slug', 'person', 'note',
    'q', 'pageno', 'bbox', 'hit', 'back', 'scope'
  ]
  for (const key of copy) {
    if (params[key] !== undefined && params[key] !== null && params[key] !== '') {
      query[key] = String(params[key])
    }
  }
  return { path: '/admin/seiten', query }
}

/**
 * Nur interne Vollpfade zulassen: kein externer Sprung über ?back=,
 * kein Protokoll-relativer Pfad wie //host. Pfad und Query werden
 * getrennt zurückgegeben, damit vue-router das Query nicht als Pfad sieht.
 */
function safeFullPath(path) {
  if (typeof path !== 'string') return null
  if (!path.startsWith('/') || path.startsWith('//')) return null
  const [pathname, search] = path.split('?')
  const query = {}
  if (search) {
    for (const [key, value] of new URLSearchParams(search)) query[key] = value
  }
  return { path: pathname || '/', query }
}
