<script setup>
import { ref, onMounted } from 'vue'
import { useAuthStore } from '@/stores/auth'
import { useRouter } from 'vue-router'
import AdminLayout from '@/components/AdminLayout.vue'

const authStore = useAuthStore()
const router = useRouter()

const displayName = ref('')
const currentPassword = ref('')
const newPassword = ref('')
const confirmPassword = ref('')

const success = ref(null)
const error = ref(null)
const saving = ref(false)

onMounted(() => {
  displayName.value = authStore.user?.display_name || ''
})

async function saveProfile() {
  error.value = null
  success.value = null
  saving.value = true

  try {
    // Display-Name aktualisieren
    if (displayName.value !== authStore.user?.display_name) {
      const res = await fetch('/auth/me', {
        method: 'PUT',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ display_name: displayName.value })
      })
      if (!res.ok) {
        const data = await res.json()
        throw new Error(data.detail || 'Fehler beim Speichern')
      }
      const updated = await res.json()
      authStore.user = updated
    }

    // Passwort ändern
    if (newPassword.value) {
      if (newPassword.value !== confirmPassword.value) {
        throw new Error('Passwörter stimmen nicht überein')
      }
      if (!currentPassword.value) {
        throw new Error('Aktuelles Passwort erforderlich')
      }

      const res = await fetch('/auth/me', {
        method: 'PUT',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          current_password: currentPassword.value,
          new_password: newPassword.value
        })
      })
      if (!res.ok) {
        const data = await res.json()
        throw new Error(data.detail || 'Fehler beim Ändern des Passworts')
      }

      currentPassword.value = ''
      newPassword.value = ''
      confirmPassword.value = ''
    }

    success.value = 'Profil erfolgreich gespeichert'
    setTimeout(() => { success.value = null }, 3000)
  } catch (err) {
    error.value = err.message
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <AdminLayout>
    <div class="profile-page">
      <h1 class="page-title">Mein Profil</h1>

      <div class="profile-card">
        <div class="field-group">
          <label class="field-label">Benutzername</label>
          <div class="field-value">{{ authStore.user?.username }}</div>
        </div>

        <div class="field-group">
          <label class="field-label" for="display-name">Anzeigename</label>
          <input
            id="display-name"
            v-model="displayName"
            type="text"
            class="field-input"
            placeholder="Dein Name"
          />
        </div>

        <div class="field-group">
          <label class="field-label">Rolle</label>
          <div class="field-value">
            <span class="role-badge">{{ authStore.user?.role }}</span>
          </div>
        </div>

        <hr class="divider" />

        <h2 class="section-title">Passwort ändern</h2>

        <div class="field-group">
          <label class="field-label" for="current-password">Aktuelles Passwort</label>
          <input
            id="current-password"
            v-model="currentPassword"
            type="password"
            class="field-input"
            placeholder="••••••••"
          />
        </div>

        <div class="field-group">
          <label class="field-label" for="new-password">Neues Passwort</label>
          <input
            id="new-password"
            v-model="newPassword"
            type="password"
            class="field-input"
            placeholder="Mindestens 6 Zeichen"
          />
        </div>

        <div class="field-group">
          <label class="field-label" for="confirm-password">Passwort bestätigen</label>
          <input
            id="confirm-password"
            v-model="confirmPassword"
            type="password"
            class="field-input"
            placeholder="Nochmal eingeben"
          />
        </div>

        <div v-if="success" class="message success">{{ success }}</div>
        <div v-if="error" class="message error">{{ error }}</div>

        <div class="actions">
          <button @click="saveProfile" class="save-btn" :disabled="saving">
            {{ saving ? 'Speichern...' : 'Speichern' }}
          </button>
        </div>
      </div>
    </div>
  </AdminLayout>
</template>

<style scoped>
.profile-page {
  max-width: 500px;
}

.page-title {
  font-family: var(--font-serif);
  font-size: 1.5rem;
  color: var(--color-text-primary);
  margin-bottom: var(--space-l);
}

.profile-card {
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 8px;
  padding: var(--space-l);
}

.field-group {
  margin-bottom: var(--space-m);
}

.field-label {
  display: block;
  font-family: var(--font-sans);
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--color-text-secondary);
  margin-bottom: var(--space-xs);
}

.field-value {
  font-family: var(--font-sans);
  font-size: 0.875rem;
  color: var(--color-text-primary);
  padding: var(--space-s) 0;
}

.field-input {
  width: 100%;
  padding: var(--space-s) var(--space-m);
  font-family: var(--font-sans);
  font-size: 0.875rem;
  color: var(--color-text-primary);
  background: var(--color-bg);
  border: 1px solid var(--color-border);
  border-radius: 4px;
  transition: border-color var(--transition-fast);
}

.field-input:focus {
  outline: none;
  border-color: var(--color-epoch-primary);
}

.role-badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 3px;
  font-size: 0.75rem;
  font-weight: 600;
  text-transform: uppercase;
  background: var(--color-epoch-badge);
  color: var(--color-epoch-primary);
}

.divider {
  border: none;
  border-top: 1px solid var(--color-border);
  margin: var(--space-l) 0;
}

.section-title {
  font-family: var(--font-sans);
  font-size: 0.875rem;
  font-weight: 600;
  color: var(--color-text-primary);
  margin-bottom: var(--space-m);
}

.message {
  padding: var(--space-s) var(--space-m);
  border-radius: 4px;
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  margin-top: var(--space-m);
}

.message.success {
  background: #DCFCE7;
  color: #166534;
  border: 1px solid #BBF7D0;
}

.message.error {
  background: #FEE2E2;
  color: #991B1B;
  border: 1px solid #FECACA;
}

.actions {
  margin-top: var(--space-l);
}

.save-btn {
  padding: var(--space-s) var(--space-l);
  font-family: var(--font-sans);
  font-size: 0.875rem;
  font-weight: 600;
  color: white;
  background: var(--color-epoch-primary);
  border: none;
  border-radius: 4px;
  cursor: pointer;
  transition: opacity var(--transition-fast);
}

.save-btn:hover:not(:disabled) {
  opacity: 0.9;
}

.save-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
</style>
