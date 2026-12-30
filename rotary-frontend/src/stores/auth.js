import { defineStore } from 'pinia'
import { ref, computed } from 'vue'

const API_BASE = '/auth'

// Alte Versionen legten das Session-Token zusaetzlich in localStorage ab.
// Das ist unnoetig (die API authentifiziert nur ueber das HttpOnly-Cookie)
// und vergroessert bei XSS den Schaden. Beim Laden aufraeumen.
try {
  localStorage.removeItem('rotary_token')
  localStorage.removeItem('access_token')
} catch {
  /* localStorage nicht verfuegbar */
}

export const useAuthStore = defineStore('auth', () => {
  const user = ref(null)
  const initialized = ref(false)

  const isAuthenticated = computed(() => !!user.value)
  const isAdmin = computed(() => user.value?.role === 'admin')
  const isEditor = computed(() => ['admin', 'editor'].includes(user.value?.role))

  async function login(username, password) {
    const res = await fetch(`${API_BASE}/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password }),
      credentials: 'same-origin'
    })

    if (!res.ok) {
      const data = await res.json().catch(() => ({}))
      throw new Error(data.detail || 'Anmeldung fehlgeschlagen')
    }

    const data = await res.json()
    // Token wird bewusst nicht gespeichert: die Session laeuft
    // ausschliesslich ueber das HttpOnly-Cookie rotary_session.
    user.value = data.user
    initialized.value = true
  }

  async function logout() {
    await fetch(`${API_BASE}/logout`, {
      method: 'POST',
      credentials: 'same-origin'
    })
    user.value = null
    initialized.value = true
  }

  async function fetchMe() {
    try {
      const res = await fetch(`${API_BASE}/me`, {
        credentials: 'same-origin'
      })
      if (res.ok) {
        user.value = await res.json()
      } else {
        user.value = null
      }
    } catch {
      user.value = null
    } finally {
      initialized.value = true
    }
    return user.value
  }

  return {
    user,
    initialized,
    isAuthenticated,
    isAdmin,
    isEditor,
    login,
    logout,
    fetchMe
  }
})
