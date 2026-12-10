<script setup>
import { computed, ref, watch } from 'vue'
import { useAuthStore } from '@/stores/auth'
import { useRouter, useRoute } from 'vue-router'
import { viewerLocation } from '@/composables/useViewerContext'

const authStore = useAuthStore()
const router = useRouter()
const route = useRoute()

async function handleLogout() {
  await authStore.logout()
  router.push('/login')
}

// ─── Volltextsuche -> Admin-Viewer mit Trefferliste (ctx=search) ────────────

const searchText = ref('')
const canSearch = computed(() => searchText.value.trim().length >= 2)

// Query spiegeln, damit der eingetippte Begriff dem Kontext entspricht.
watch(
  () => [route.query.ctx, route.query.q].join('|'),
  () => {
    if (route.query.ctx === 'search') {
      searchText.value = String(route.query.q || '')
    }
  },
  { immediate: true }
)

function submitSearch() {
  const term = searchText.value.trim()
  if (term.length < 2) return // das Backend akzeptiert ab 2 Zeichen

  const params = { ctx: 'search', q: term }
  if (route.path === '/admin/seiten') {
    // Schon im Viewer: Treffer neu aufsetzen, Rückweg aus dem Kontext behalten.
    params.back = route.query.back || '/admin/seiten'
    router.replace(viewerLocation(params))
  } else {
    // Sprung aus einer Admin-Seite: dahin führt der Zurück-Link zurück.
    params.back = route.fullPath
    router.push(viewerLocation(params))
  }
}

// Navigation nach Rolle. Die Backend-Rechte stehen in
// core/permissions.py; hier geht es nur darum, dem Nutzer nicht zu zeigen,
// was er ohnehin nicht darf (viewer darf nicht hochladen, nur admin darf
// Benutzer verwalten). Gruppen ohne sichtbare Punkte fallen weg.
const NAV_ITEMS = [
  {
    label: 'Dokumente',
    items: [
      { path: '/admin/dokumente', label: 'Übersicht', icon: '☰' },
      { path: '/admin/upload', label: 'Upload', icon: '↑', minRolle: 'editor' },
      { path: '/admin/queue', label: 'Queue', icon: '◉' },
    ]
  },
  {
    label: 'Seiten',
    items: [
      { path: '/admin/seiten', label: 'Alle Seiten', icon: '▦' },
      { label: 'Review', icon: '✓', disabled: true },
      { label: 'Qualität', icon: '◆', disabled: true },
    ]
  },
  {
    label: 'Erschließung',
    items: [
      { path: '/admin/units', label: 'Units', icon: '□' },
      { label: 'Personen', icon: '○', disabled: true },
      { label: 'BBoxen', icon: '▭', disabled: true },
      { label: 'Karte', icon: '◈', disabled: true },
      { label: 'Events', icon: '◎', disabled: true },
      { label: 'Notizen', icon: '»', disabled: true },
    ]
  },
  {
    label: 'OCR & Analyse',
    items: [
      { label: 'OCR-Sichtung', icon: '⚙', disabled: true },
      { label: 'Analyse', icon: '◇', disabled: true },
    ]
  },
  {
    label: 'Stories',
    items: [
      { path: '/admin/stories', label: 'Stories', icon: '❦' },
      { path: '/admin/notizen', label: 'Notizen', icon: '✎' },
    ]
  },
  {
    label: 'System',
    items: [
      { path: '/admin/users', label: 'Benutzer', icon: '☺', minRolle: 'admin' },
    ]
  }
]

function sichtbar(item) {
  if (item.minRolle === 'admin') return authStore.isAdmin
  if (item.minRolle === 'editor') return authStore.isEditor
  return true
}

const navGroups = computed(() =>
  NAV_ITEMS.map((gruppe) => ({
    ...gruppe,
    items: gruppe.items.filter(sichtbar)
  })).filter((gruppe) => gruppe.items.length > 0)
)
</script>

<template>
  <div class="admin-layout">
    <aside class="sidebar">
      <div class="sidebar-header">
        <RouterLink to="/" class="logo">RotaryArchiv</RouterLink>
        <span class="admin-badge">Admin</span>
      </div>

      <form class="sidebar-search" @submit.prevent="submitSearch" role="search">
        <input
          v-model="searchText"
          type="search"
          class="sidebar-search-input"
          placeholder="Volltextsuche …"
          aria-label="Volltextsuche im Admin-Viewer"
          title="OCR-Volltext durchsuchen – öffnet die Trefferliste im Admin-Viewer (mind. 2 Zeichen)"
        />
        <button
          type="submit"
          class="sidebar-search-btn"
          :disabled="!canSearch"
          title="Trefferliste im Admin-Viewer öffnen"
          aria-label="Suche im Admin-Viewer anzeigen"
        >⌕</button>
      </form>
      <p class="sidebar-search-hint">OCR-Volltext → Trefferliste im Viewer</p>

      <nav class="sidebar-nav">
        <div v-for="group in navGroups" :key="group.label" class="nav-group">
          <div class="nav-group-label">{{ group.label }}</div>
          <template v-for="item in group.items" :key="item.label">
            <RouterLink
              v-if="item.path"
              :to="item.path"
              class="nav-item"
              :class="{ active: route.path === item.path }"
            >
              <span class="nav-icon">{{ item.icon }}</span>
              <span class="nav-label">{{ item.label }}</span>
            </RouterLink>
            <span v-else class="nav-item disabled">
              <span class="nav-icon">{{ item.icon }}</span>
              <span class="nav-label">{{ item.label }}</span>
            </span>
          </template>
        </div>
      </nav>

      <div class="sidebar-footer">
        <RouterLink to="/admin/profil" class="user-info">
          <svg class="avatar-icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
            <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/>
            <circle cx="12" cy="7" r="4"/>
          </svg>
          <div class="user-text">
            <span class="user-name">{{ authStore.user?.display_name }}</span>
            <span class="user-role">{{ authStore.user?.role }}</span>
          </div>
        </RouterLink>
        <button @click="handleLogout" class="logout-btn">Abmelden</button>
      </div>
    </aside>

    <main class="admin-main">
      <slot></slot>
    </main>
  </div>
</template>

<style scoped>
.admin-layout {
  display: flex;
  min-height: 100vh;
}

.sidebar {
  width: 240px;
  background: var(--color-surface);
  border-right: 1px solid var(--color-border);
  display: flex;
  flex-direction: column;
  position: fixed;
  top: 0;
  left: 0;
  bottom: 0;
  z-index: 50;
}

.sidebar-header {
  padding: var(--space-m) var(--space-l);
  border-bottom: 1px solid var(--color-border);
  display: flex;
  align-items: center;
  gap: var(--space-s);
}

.logo {
  font-family: var(--font-serif);
  font-size: 1.125rem;
  font-weight: 700;
  color: var(--color-text-primary);
  text-decoration: none;
}

.admin-badge {
  font-family: var(--font-sans);
  font-size: 0.625rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  background: var(--color-epoch-primary);
  color: white;
  padding: 2px 6px;
  border-radius: 3px;
}

.sidebar-nav {
  flex: 1;
  overflow-y: auto;
  padding: var(--space-m) 0;
}

/* ─── Volltextsuche in der Sidebar ──────────────────────────────────────── */

.sidebar-search {
  display: flex;
  gap: var(--space-xs);
  padding: var(--space-m) var(--space-l) 0;
}

.sidebar-search-input {
  flex: 1;
  min-width: 0;
  padding: var(--space-s) var(--space-m);
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-text-primary);
  background: var(--color-bg);
  border: 1px solid var(--color-border);
  border-radius: 4px;
  transition: border-color var(--transition-fast);
}

.sidebar-search-input::placeholder {
  color: var(--color-stub);
}

.sidebar-search-input:focus {
  outline: none;
  border-color: var(--color-epoch-primary);
}

.sidebar-search-btn {
  flex-shrink: 0;
  padding: 0 var(--space-m);
  font-size: 0.9375rem;
  line-height: 1;
  color: #fff;
  background: var(--color-epoch-primary);
  border: none;
  border-radius: 4px;
  cursor: pointer;
  transition: opacity var(--transition-fast);
}

.sidebar-search-btn:hover:not(:disabled) {
  opacity: 0.85;
}

.sidebar-search-btn:disabled {
  opacity: 0.35;
  cursor: not-allowed;
}

.sidebar-search-hint {
  font-family: var(--font-sans);
  font-size: 0.6875rem;
  color: var(--color-stub);
  padding: var(--space-xs) var(--space-l) 0;
  margin: 0;
}

.nav-group {
  margin-bottom: var(--space-m);
}

.nav-group-label {
  font-family: var(--font-sans);
  font-size: 0.6875rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--color-stub);
  padding: var(--space-xs) var(--space-l);
  margin-bottom: var(--space-xs);
}

.nav-item {
  display: flex;
  align-items: center;
  gap: var(--space-s);
  padding: var(--space-s) var(--space-l);
  font-family: var(--font-sans);
  font-size: 0.875rem;
  color: var(--color-text-secondary);
  text-decoration: none;
  transition: all var(--transition-fast);
  border-left: 3px solid transparent;
}

.nav-item:hover {
  background: var(--color-bg);
  color: var(--color-text-primary);
  text-decoration: none;
}

.nav-item.active {
  background: var(--color-bg);
  color: var(--color-epoch-primary);
  border-left-color: var(--color-epoch-primary);
  font-weight: 600;
}

.nav-item.disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.nav-icon {
  font-size: 1rem;
  width: 20px;
  text-align: center;
}

.sidebar-footer {
  padding: var(--space-m) var(--space-l);
  border-top: 1px solid var(--color-border);
}

.user-info {
  display: flex;
  align-items: center;
  gap: var(--space-s);
  margin-bottom: var(--space-s);
  text-decoration: none;
  padding: var(--space-xs) var(--space-m);
  border-radius: 4px;
  transition: background var(--transition-fast);
}

.user-info:hover {
  background: var(--color-bg);
  text-decoration: none;
}

.avatar-icon {
  flex-shrink: 0;
  border-radius: 50%;
}

.user-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.user-name {
  font-family: var(--font-sans);
  font-size: 0.875rem;
  font-weight: 600;
  color: var(--color-text-primary);
}

.user-role {
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: var(--color-stub);
}

.logout-btn {
  width: 100%;
  padding: var(--space-s) var(--space-m);
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-text-secondary);
  background: transparent;
  border: 1px solid var(--color-border);
  border-radius: 4px;
  cursor: pointer;
  transition: all var(--transition-fast);
}

.logout-btn:hover {
  background: var(--color-bg);
  color: var(--color-text-primary);
  border-color: var(--color-text-secondary);
}

.admin-main {
  flex: 1;
  margin-left: 240px;
  padding: var(--space-xl);
  max-width: calc(100% - 240px);
}

@media (max-width: 768px) {
  .sidebar {
    width: 100%;
    position: relative;
    border-right: none;
    border-bottom: 1px solid var(--color-border);
  }

  .admin-main {
    margin-left: 0;
    max-width: 100%;
    padding: var(--space-l);
  }
}
</style>
