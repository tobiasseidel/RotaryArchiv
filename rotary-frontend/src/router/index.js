import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

// ── Public-Frontend vorerst abgeschaltet ──────────────────────────────────
// Die Besucher-Seite (Home, Person, Dokument, Geschichte, Suche) ist ein
// Entwurf und noch nicht publizierbar. Deshalb: ohne Anmeldung landet man
// auf /login (die erste Seite ist der Login-Screen), nach dem Login
// kommt erstmal das Admin-Panel. Die Frontseite selbst ist fuer ALLE
// Rollen erreichbar, sobald man angemeldet ist (das Logo im AdminLayout
// fuehrt hin). Das Backend /api/v1/* war zuletzt noch oeffentlich -- das
// ist es nicht mehr: ohne Anmeldung liefert die API 401 (Besucher-Seite
// ist abgeschaltet, sonst stunde der Dokumentwortlaut ohne Login im
// Netz). Gesperrt ist hier wie dort die Darbietung.
const routes = [
  {
    path: '/',
    name: 'home',
    component: () => import('@/views/V01Home.vue'),
    // Ohne Anmeldung: Login-Screen (siehe Hinweis oben).
    meta: { requiresAuth: true }
  },
  {
    path: '/login',
    name: 'login',
    component: () => import('@/views/V00Login.vue'),
    meta: { guest: true }
  },
  {
    path: '/admin',
    name: 'admin',
    component: () => import('@/views/V11Upload.vue'),
    meta: { requiresAuth: true }
  },
  {
    path: '/admin/dokumente',
    name: 'documents',
    component: () => import('@/views/V15Documents.vue'),
    meta: { requiresAuth: true }
  },
  {
    path: '/admin/upload',
    name: 'upload',
    component: () => import('@/views/V11Upload.vue'),
    // Hochladen braucht DOCUMENT_CREATE (admin/editor); viewer sieht den
    // Punkt in der Navigation nicht und darf die Route nicht erreichen.
    meta: { requiresAuth: true, requiresEditor: true }
  },
  {
    path: '/admin/queue',
    name: 'queue',
    component: () => import('@/views/V12Queue.vue'),
    meta: { requiresAuth: true }
  },
  {
    path: '/admin/profil',
    name: 'profile',
    component: () => import('@/views/V13Profile.vue'),
    meta: { requiresAuth: true }
  },
  {
    path: '/admin/users',
    name: 'users',
    component: () => import('@/views/V14Users.vue'),
    // Benutzerverwaltung ist admin-only (USER_LIST/CREATE/UPDATE/DELETE).
    meta: { requiresAuth: true, requiresAdmin: true }
  },
  {
    path: '/admin/units',
    name: 'units',
    component: () => import('@/views/V16Units.vue'),
    meta: { requiresAuth: true }
  },
  {
    path: '/admin/stories',
    name: 'stories',
    component: () => import('@/views/V17Stories.vue'),
    meta: { requiresAuth: true }
  },
  {
    path: '/admin/notizen',
    name: 'notizen',
    component: () => import('@/views/V18Notes.vue'),
    meta: { requiresAuth: true }
  },
  {
    path: '/admin/seiten',
    name: 'pages-viewer',
    component: () => import('@/views/V19Pages.vue'),
    meta: { requiresAuth: true }
  },
  {
    path: '/person/:slug',
    name: 'person',
    component: () => import('@/views/V03Person.vue'),
    meta: { requiresAuth: true }
  },
  {
    path: '/dokument/:id',
    name: 'document',
    component: () => import('@/views/V04Document.vue'),
    meta: { requiresAuth: true }
  },
  {
    path: '/suche',
    name: 'search',
    component: () => import('@/views/V05Search.vue'),
    meta: { requiresAuth: true }
  },
  {
    path: '/geschichte/:slug',
    name: 'story',
    component: () => import('@/views/V02Story.vue'),
    meta: { requiresAuth: true }
  },
  {
    path: '/ueber',
    name: 'about',
    component: () => import('@/views/V20About.vue')
  },
  // Phase 2 (auskommentierte Platzhalter)
  // { path: '/epochen', name: 'epochs', component: () => import('@/views/V02Epochs.vue') },
  // { path: '/karte', name: 'map', component: () => import('@/views/V06Map.vue') },
  // { path: '/netzwerk', name: 'network', component: () => import('@/views/V07Network.vue') },
  // { path: '/geschichte-einreichen', name: 'story-submit', component: () => import('@/views/V09StorySubmit.vue') },
  // { path: '/korrektur-einreichen', name: 'correction-submit', component: () => import('@/views/V10CorrectionSubmit.vue') },
  // { path: '/profil', name: 'profile', component: () => import('@/views/V11Profile.vue') },
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: () => import('@/views/V21NotFound.vue')
  }
]

export const router = createRouter({
  history: createWebHistory(),
  routes
})

// Route Guards
router.beforeEach(async (to, from, next) => {
  const authStore = useAuthStore()

  // Beim ersten Laden: Session ueber das HttpOnly-Cookie pruefen.
  // Kein localStorage-Token mehr -- die Wahrheit liegt beim Server.
  if (!authStore.initialized) {
    await authStore.fetchMe()
  }

  // Geschützte Routes
  if (to.meta.requiresAuth && !authStore.isAuthenticated) {
    return next({ name: 'login', query: { redirect: to.fullPath } })
  }

  // Rollen-Routen. Die Navigation zeigt nur das, was die Rolle darf -- hier
  // wird der Direktaufruf über die URL abgefangen (sonst wäre /admin/users
  // für viewer erreichbar und scheiterte erst im Backend mit 403).
  if (to.meta.requiresAdmin && !authStore.isAdmin) {
    return next({ name: 'admin' })
  }
  if (to.meta.requiresEditor && !authStore.isEditor) {
    return next({ name: 'admin' })
  }

  // Gast-Routes (z.B. Login) - wenn bereits angemeldet, weiterleiten
  if (to.meta.guest && authStore.isAuthenticated) {
    return next({ name: 'admin' })
  }

  next()
})
