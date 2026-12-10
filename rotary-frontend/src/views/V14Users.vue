<script setup>
import { ref, onMounted } from 'vue'
import { useAdminStore } from '@/stores/admin'
import AdminLayout from '@/components/AdminLayout.vue'

const adminStore = useAdminStore()

const showCreateModal = ref(false)
const editingUser = ref(null)
const showEditModal = ref(false)

const newUser = ref({
  username: '',
  display_name: '',
  password: '',
  role: 'viewer'
})

const editData = ref({
  display_name: '',
  role: '',
  password: '',
  is_active: true
})

const resetPasswordData = ref({
  user_id: null,
  new_password: ''
})
const showResetModal = ref(false)

const message = ref(null)
const messageType = ref(null)

onMounted(async () => {
  await adminStore.fetchUsers()
})

function showMessage(text, type = 'success') {
  message.value = text
  messageType.value = type
  setTimeout(() => { message.value = null }, 3000)
}

async function createUser() {
  try {
    await adminStore.createUser(newUser.value)
    showCreateModal.value = false
    newUser.value = { username: '', display_name: '', password: '', role: 'viewer' }
    showMessage('Benutzer erstellt')
    await adminStore.fetchUsers()
  } catch (err) {
    showMessage(err.message, 'error')
  }
}

function openEdit(user) {
  editingUser.value = user
  editData.value = {
    display_name: user.display_name,
    role: user.role,
    password: '',
    is_active: user.is_active
  }
  showEditModal.value = true
}

async function saveEdit() {
  try {
    const payload = {
      display_name: editData.value.display_name,
      role: editData.value.role,
      is_active: editData.value.is_active
    }
    if (editData.value.password) {
      payload.password = editData.value.password
    }
    await adminStore.updateUser(editingUser.value.id, payload)
    showEditModal.value = false
    showMessage('Benutzer aktualisiert')
    await adminStore.fetchUsers()
  } catch (err) {
    showMessage(err.message, 'error')
  }
}

function openResetPassword(user) {
  resetPasswordData.value = { user_id: user.id, new_password: '' }
  showResetModal.value = true
}

async function saveResetPassword() {
  try {
    await adminStore.resetPassword(resetPasswordData.value.user_id, resetPasswordData.value.new_password)
    showResetModal.value = false
    showMessage('Passwort zurückgesetzt')
  } catch (err) {
    showMessage(err.message, 'error')
  }
}

async function deleteUser(user) {
  if (!confirm(`Benutzer "${user.display_name}" wirklich löschen?`)) return
  try {
    await adminStore.deleteUser(user.id)
    showMessage('Benutzer gelöscht')
    await adminStore.fetchUsers()
  } catch (err) {
    showMessage(err.message, 'error')
  }
}
</script>

<template>
  <AdminLayout>
    <div class="users-page">
      <div class="page-header">
        <h1 class="page-title">Benutzerverwaltung</h1>
        <button @click="showCreateModal = true" class="create-btn">+ Neuer Benutzer</button>
      </div>

      <div v-if="message" :class="['message', messageType]">{{ message }}</div>

      <div v-if="adminStore.loading" class="loading">Lade Benutzer...</div>

      <div v-else-if="adminStore.users.length === 0" class="empty-state">
        Keine Benutzer gefunden
      </div>

      <div v-else class="user-table-wrapper">
        <table class="user-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>Benutzername</th>
              <th>Anzeigename</th>
              <th>Rolle</th>
              <th>Status</th>
              <th>Aktionen</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="user in adminStore.users" :key="user.id">
              <td>{{ user.id }}</td>
              <td>{{ user.username }}</td>
              <td>{{ user.display_name }}</td>
              <td>
                <span :class="['role-badge', `role-${user.role}`]">{{ user.role }}</span>
              </td>
              <td>
                <span :class="['status-badge', user.is_active ? 'status-active' : 'status-inactive']">
                  {{ user.is_active ? 'Aktiv' : 'Inaktiv' }}
                </span>
              </td>
              <td class="actions">
                <button @click="openEdit(user)" class="action-btn" title="Bearbeiten">✎</button>
                <button @click="openResetPassword(user)" class="action-btn" title="Passwort zurücksetzen">🔑</button>
                <button @click="deleteUser(user)" class="action-btn danger" title="Löschen">×</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- Erstellen Modal -->
      <div v-if="showCreateModal" class="modal-overlay" @click.self="showCreateModal = false">
        <div class="modal">
          <h2 class="modal-title">Neuer Benutzer</h2>
          <div class="field-group">
            <label class="field-label">Benutzername</label>
            <input v-model="newUser.username" type="text" class="field-input" />
          </div>
          <div class="field-group">
            <label class="field-label">Anzeigename</label>
            <input v-model="newUser.display_name" type="text" class="field-input" />
          </div>
          <div class="field-group">
            <label class="field-label">Passwort</label>
            <input v-model="newUser.password" type="password" class="field-input" />
          </div>
          <div class="field-group">
            <label class="field-label">Rolle</label>
            <select v-model="newUser.role" class="field-input">
              <option value="viewer">Viewer</option>
              <option value="editor">Editor</option>
              <option value="admin">Admin</option>
            </select>
          </div>
          <div class="modal-actions">
            <button @click="showCreateModal = false" class="cancel-btn">Abbrechen</button>
            <button @click="createUser" class="save-btn">Erstellen</button>
          </div>
        </div>
      </div>

      <!-- Bearbeiten Modal -->
      <div v-if="showEditModal" class="modal-overlay" @click.self="showEditModal = false">
        <div class="modal">
          <h2 class="modal-title">Benutzer bearbeiten</h2>
          <div class="field-group">
            <label class="field-label">Anzeigename</label>
            <input v-model="editData.display_name" type="text" class="field-input" />
          </div>
          <div class="field-group">
            <label class="field-label">Rolle</label>
            <select v-model="editData.role" class="field-input">
              <option value="viewer">Viewer</option>
              <option value="editor">Editor</option>
              <option value="admin">Admin</option>
            </select>
          </div>
          <div class="field-group">
            <label class="field-label">Neues Passwort (optional)</label>
            <input v-model="editData.password" type="password" class="field-input" placeholder="Leer lassen für keine Änderung" />
          </div>
          <div class="field-group">
            <label class="checkbox-line">
              <input v-model="editData.is_active" type="checkbox" />
              <span>Aktiv – darf sich anmelden</span>
            </label>
            <p class="field-hint">Deaktivieren hält den Zugang sofort an (auch bei bestehender Session), ohne den Benutzer zu löschen.</p>
          </div>
          <div class="modal-actions">
            <button @click="showEditModal = false" class="cancel-btn">Abbrechen</button>
            <button @click="saveEdit" class="save-btn">Speichern</button>
          </div>
        </div>
      </div>

      <!-- Passwort zurücksetzen Modal -->
      <div v-if="showResetModal" class="modal-overlay" @click.self="showResetModal = false">
        <div class="modal">
          <h2 class="modal-title">Passwort zurücksetzen</h2>
          <div class="field-group">
            <label class="field-label">Neues Passwort</label>
            <input v-model="resetPasswordData.new_password" type="password" class="field-input" />
          </div>
          <div class="modal-actions">
            <button @click="showResetModal = false" class="cancel-btn">Abbrechen</button>
            <button @click="saveResetPassword" class="save-btn">Zurücksetzen</button>
          </div>
        </div>
      </div>
    </div>
  </AdminLayout>
</template>

<style scoped>
.users-page {
  max-width: 900px;
}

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
}

.create-btn {
  padding: var(--space-s) var(--space-m);
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  font-weight: 600;
  color: white;
  background: var(--color-epoch-primary);
  border: none;
  border-radius: 4px;
  cursor: pointer;
}

.create-btn:hover {
  opacity: 0.9;
}

.message {
  padding: var(--space-s) var(--space-m);
  border-radius: 4px;
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  margin-bottom: var(--space-m);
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

.loading,
.empty-state {
  padding: var(--space-2xl);
  text-align: center;
  font-family: var(--font-sans);
  font-size: 0.875rem;
  color: var(--color-stub);
}

.user-table-wrapper {
  overflow-x: auto;
}

.user-table {
  width: 100%;
  border-collapse: collapse;
  font-family: var(--font-sans);
  font-size: 0.8125rem;
}

.user-table th {
  text-align: left;
  padding: var(--space-s) var(--space-m);
  font-weight: 600;
  color: var(--color-text-secondary);
  border-bottom: 1px solid var(--color-border);
}

.user-table td {
  padding: var(--space-s) var(--space-m);
  color: var(--color-text-primary);
  border-bottom: 1px solid var(--color-border);
}

.user-table tbody tr:hover {
  background: var(--color-bg);
}

.role-badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 3px;
  font-size: 0.6875rem;
  font-weight: 600;
  text-transform: uppercase;
}

.role-admin {
  background: #FEE2E2;
  color: #991B1B;
}

.role-editor {
  background: #DBEAFE;
  color: #1E40AF;
}

.role-viewer {
  background: #E5E7EB;
  color: #374151;
}

.status-badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 3px;
  font-size: 0.6875rem;
  font-weight: 600;
}

.status-active {
  background: #D1FAE5;
  color: #065F46;
}

.status-inactive {
  background: #FEE2E2;
  color: #991B1B;
}

.actions {
  display: flex;
  gap: var(--space-xs);
}

.action-btn {
  padding: 4px 8px;
  font-size: 0.875rem;
  color: var(--color-text-secondary);
  background: none;
  border: 1px solid var(--color-border);
  border-radius: 3px;
  cursor: pointer;
}

.action-btn:hover {
  background: var(--color-bg);
  color: var(--color-epoch-primary);
  border-color: var(--color-epoch-primary);
}

.action-btn.danger:hover {
  color: var(--color-error);
  border-color: var(--color-error);
}

.modal-overlay {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.4);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 200;
}

.modal {
  background: var(--color-surface);
  border-radius: 8px;
  padding: var(--space-l);
  width: 100%;
  max-width: 400px;
  box-shadow: 0 4px 24px rgba(0, 0, 0, 0.15);
}

.modal-title {
  font-family: var(--font-serif);
  font-size: 1.125rem;
  color: var(--color-text-primary);
  margin-bottom: var(--space-l);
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

.field-input {
  width: 100%;
  padding: var(--space-s) var(--space-m);
  font-family: var(--font-sans);
  font-size: 0.875rem;
  color: var(--color-text-primary);
  background: var(--color-bg);
  border: 1px solid var(--color-border);
  border-radius: 4px;
}

.field-input:focus {
  outline: none;
  border-color: var(--color-epoch-primary);
}

.modal-actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--space-s);
  margin-top: var(--space-l);
}

.cancel-btn {
  padding: var(--space-s) var(--space-m);
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-text-secondary);
  background: transparent;
  border: 1px solid var(--color-border);
  border-radius: 4px;
  cursor: pointer;
}

.cancel-btn:hover {
  background: var(--color-bg);
}

.save-btn {
  padding: var(--space-s) var(--space-m);
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  font-weight: 600;
  color: white;
  background: var(--color-epoch-primary);
  border: none;
  border-radius: 4px;
  cursor: pointer;
}

.save-btn:hover {
  opacity: 0.9;
}
</style>
