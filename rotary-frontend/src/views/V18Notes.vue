<script setup>
import { ref, onMounted, computed } from 'vue'
import { useAuthStore } from '@/stores/auth'
import AdminLayout from '@/components/AdminLayout.vue'

const authStore = useAuthStore()

const notes = ref([])
const sharedNotes = ref([])
const loading = ref(false)
const message = ref(null)
const messageType = ref(null)
const filterTab = ref('mine') // 'mine' | 'shared'
const showCreateModal = ref(false)
const editingNote = ref(null)
const showStoryModal = ref(false)
const addingToNote = ref(null)
const stories = ref([])
const selectedStoryId = ref(null)

const formData = ref({
  text: '',
  page_id: null,
})

onMounted(async () => {
  await loadNotes()
})

async function loadNotes() {
  loading.value = true
  try {
    const [myRes, sharedRes] = await Promise.all([
      fetch('/api/notes/me', { credentials: 'include' }),
      (authStore.isAdmin || authStore.isEditor)
        ? fetch('/api/notes/shared', { credentials: 'include' })
        : Promise.resolve({ ok: true, json: () => [] })
    ])
    if (myRes.ok) notes.value = await myRes.json()
    if (sharedRes.ok) sharedNotes.value = await sharedRes.json()
  } finally {
    loading.value = false
  }
}

function showMessage(text, type = 'success') {
  message.value = text
  messageType.value = type
  setTimeout(() => { message.value = null }, 3000)
}

function openCreate() {
  formData.value = { text: '', page_id: null }
  editingNote.value = null
  showCreateModal.value = true
}

function openEdit(note) {
  editingNote.value = note
  formData.value = { text: note.text, shared: note.shared }
  showCreateModal.value = true
}

async function saveNote() {
  try {
    if (editingNote.value) {
      const res = await fetch(`/api/notes/${editingNote.value.id}`, {
        method: 'PATCH',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: formData.value.text })
      })
      if (!res.ok) throw new Error('Fehler beim Speichern')
      showMessage('Notiz aktualisiert')
    } else {
      const res = await fetch('/api/notes', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: formData.value.text, page_id: formData.value.page_id || null })
      })
      if (!res.ok) {
        const err = await res.json()
        throw new Error(err.detail || 'Fehler beim Erstellen')
      }
      showMessage('Notiz erstellt')
    }
    showCreateModal.value = false
    await loadNotes()
  } catch (err) {
    showMessage(err.message, 'error')
  }
}

async function toggleShare(note) {
  const endpoint = note.shared ? 'unshare' : 'share'
  try {
    const res = await fetch(`/api/notes/${note.id}/${endpoint}`, {
      method: 'POST',
      credentials: 'include'
    })
    if (!res.ok) throw new Error('Fehler')
    showMessage(note.shared ? 'Notiz zurückgezogen' : 'Notiz geteilt')
    await loadNotes()
  } catch (err) {
    showMessage(err.message, 'error')
  }
}

async function openStoryModal(note) {
  addingToNote.value = note
  selectedStoryId.value = null
  const res = await fetch('/api/stories', { credentials: 'include' })
  if (res.ok) stories.value = await res.json()
  showStoryModal.value = true
}

async function addToStory() {
  if (!selectedStoryId.value || !addingToNote.value) return
  try {
    const detailRes = await fetch(`/api/stories/${selectedStoryId.value}`, { credentials: 'include' })
    if (!detailRes.ok) throw new Error('Story nicht gefunden')
    const detail = await detailRes.json()
    const existingIds = (detail.notes || []).map(n => n.id)
    const newIds = [...existingIds, addingToNote.value.id]

    const res = await fetch(`/api/stories/${selectedStoryId.value}`, {
      method: 'PATCH',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ note_ids: newIds })
    })
    if (!res.ok) throw new Error('Fehler beim Verknüpfen')
    showStoryModal.value = false
    showMessage(`Notiz zu Story "${detail.title}" hinzugefügt`)
  } catch (err) {
    showMessage(err.message, 'error')
  }
}

async function deleteNote(note) {
  if (!confirm('Notiz wirklich löschen?')) return
  try {
    const res = await fetch(`/api/notes/${note.id}`, {
      method: 'DELETE',
      credentials: 'include'
    })
    if (!res.ok) throw new Error('Fehler beim Löschen')
    showMessage('Notiz gelöscht')
    await loadNotes()
  } catch (err) {
    showMessage(err.message, 'error')
  }
}

function formatDate(dateStr) {
  if (!dateStr) return '-'
  return new Date(dateStr).toLocaleString('de-DE', {
    day: '2-digit', month: '2-digit', year: 'numeric',
    hour: '2-digit', minute: '2-digit'
  })
}

const displayedNotes = computed(() =>
  filterTab.value === 'mine' ? notes.value : sharedNotes.value
)
</script>

<template>
  <AdminLayout>
    <div class="notes-page">
      <div class="page-header">
        <h1 class="page-title">Notizen</h1>
        <button @click="openCreate" class="create-btn">+ Neue Notiz</button>
      </div>

      <div v-if="message" :class="['message', messageType]">{{ message }}</div>

      <div class="tabs">
        <button
          :class="['tab', filterTab === 'mine' && 'active']"
          @click="filterTab = 'mine'"
        >Meine Notizen ({{ notes.length }})</button>
        <button
          v-if="authStore.isAdmin || authStore.isEditor"
          :class="['tab', filterTab === 'shared' && 'active']"
          @click="filterTab = 'shared'"
        >Geteilte Notizen ({{ sharedNotes.length }})</button>
      </div>

      <div v-if="loading" class="loading">Lade Notizen...</div>

      <div v-else-if="displayedNotes.length === 0" class="empty-state">
        {{ filterTab === 'mine' ? 'Noch keine Notizen erstellt' : 'Keine geteilten Notizen' }}
      </div>

      <div v-else class="notes-list">
        <div v-for="note in displayedNotes" :key="note.id" class="note-card">
          <div class="note-header">
            <div class="note-meta">
              <span class="note-author">{{ note.note_author }}</span>
              <span v-if="note.filename" class="note-doc">
                {{ note.filename }}
                <span v-if="note.page_number">, S. {{ note.page_number }}</span>
              </span>
              <span class="note-date">{{ formatDate(note.created_at) }}</span>
            </div>
            <div class="note-badges">
              <span v-if="note.shared" class="badge badge-shared">geteilt</span>
              <span v-else class="badge badge-private">privat</span>
            </div>
          </div>
          <div class="note-text">{{ note.text }}</div>
          <div class="note-actions">
            <button @click="openEdit(note)" class="action-btn">Bearbeiten</button>
            <button v-if="note.shared" @click="openStoryModal(note)" class="action-btn">Zu Story</button>
            <button @click="toggleShare(note)" class="action-btn">
              {{ note.shared ? 'Zurückziehen' : 'Teilen' }}
            </button>
            <button @click="deleteNote(note)" class="action-btn danger">Löschen</button>
          </div>
        </div>
      </div>

      <!-- Create/Edit Modal -->
      <div v-if="showCreateModal" class="modal-overlay" @click.self="showCreateModal = false">
        <div class="modal">
          <h2 class="modal-title">{{ editingNote ? 'Notiz bearbeiten' : 'Neue Notiz' }}</h2>

          <div class="field-group">
            <label class="field-label">Text</label>
            <textarea v-model="formData.text" class="field-textarea" rows="6" placeholder="Deine Notiz..."></textarea>
          </div>

          <div v-if="!editingNote" class="field-group">
            <label class="field-label">Seiten-ID (optional)</label>
            <input v-model.number="formData.page_id" type="number" class="field-input" placeholder="Seiten-ID" />
          </div>

          <div class="modal-actions">
            <button @click="showCreateModal = false" class="cancel-btn">Abbrechen</button>
            <button @click="saveNote" class="save-btn">
              {{ editingNote ? 'Speichern' : 'Erstellen' }}
            </button>
          </div>
        </div>
      </div>

      <!-- Story Selection Modal -->
      <div v-if="showStoryModal" class="modal-overlay" @click.self="showStoryModal = false">
        <div class="modal">
          <h2 class="modal-title">Zu Story hinzufügen</h2>
          <p class="modal-hint">Notiz "{{ addingToNote?.text?.substring(0, 60) }}..." einer Story zuordnen:</p>
          <div v-if="stories.length === 0" class="no-stories">Keine Stories vorhanden</div>
          <div v-else class="story-select-list">
            <label
              v-for="story in stories"
              :key="story.id"
              class="story-select-item"
              :class="{ selected: selectedStoryId === story.id }"
            >
              <input
                type="radio"
                :value="story.id"
                v-model="selectedStoryId"
                name="story-select"
              />
              <div class="story-select-content">
                <span class="story-select-title">{{ story.title }}</span>
                <span class="story-select-meta">/{{ story.slug }} · {{ story.is_published ? 'publiziert' : 'Entwurf' }}</span>
              </div>
            </label>
          </div>
          <div class="modal-actions">
            <button @click="showStoryModal = false" class="cancel-btn">Abbrechen</button>
            <button @click="addToStory" class="save-btn" :disabled="!selectedStoryId">Hinzufügen</button>
          </div>
        </div>
      </div>
    </div>
  </AdminLayout>
</template>

<style scoped>
.notes-page { max-width: 900px; }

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
  margin: 0;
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

.create-btn:hover { opacity: 0.9; }

.message {
  padding: var(--space-s) var(--space-m);
  border-radius: 4px;
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  margin-bottom: var(--space-m);
}

.message.success { background: #DCFCE7; color: #166534; border: 1px solid #BBF7D0; }
.message.error { background: #FEE2E2; color: #991B1B; border: 1px solid #FECACA; }

.tabs {
  display: flex;
  gap: 0;
  margin-bottom: var(--space-l);
  border-bottom: 1px solid var(--color-border);
}

.tab {
  padding: var(--space-s) var(--space-m);
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-stub);
  background: none;
  border: none;
  border-bottom: 2px solid transparent;
  cursor: pointer;
}

.tab:hover { color: var(--color-text-secondary); }

.tab.active {
  color: var(--color-epoch-primary);
  border-bottom-color: var(--color-epoch-primary);
  font-weight: 600;
}

.loading, .empty-state {
  padding: var(--space-2xl);
  text-align: center;
  font-family: var(--font-sans);
  font-size: 0.875rem;
  color: var(--color-stub);
}

.notes-list {
  display: flex;
  flex-direction: column;
  gap: var(--space-s);
}

.note-card {
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 6px;
  padding: var(--space-m);
}

.note-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--space-s);
}

.note-meta {
  display: flex;
  gap: var(--space-s);
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: var(--color-stub);
}

.note-author { font-weight: 600; color: var(--color-text-secondary); }

.note-badges { display: flex; gap: var(--space-xs); }

.badge {
  font-family: var(--font-sans);
  font-size: 0.625rem;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 3px;
  text-transform: uppercase;
}

.badge-shared { background: #DBEAFE; color: #1E40AF; }
.badge-private { background: #F3F4F6; color: #6B7280; }

.note-text {
  font-family: var(--font-sans);
  font-size: 0.875rem;
  color: var(--color-text-primary);
  line-height: 1.5;
  margin-bottom: var(--space-s);
  white-space: pre-wrap;
}

.note-actions {
  display: flex;
  gap: var(--space-s);
}

.action-btn {
  padding: 4px 10px;
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: var(--color-text-secondary);
  background: none;
  border: 1px solid var(--color-border);
  border-radius: 3px;
  cursor: pointer;
}

.action-btn:hover { background: var(--color-bg); color: var(--color-epoch-primary); border-color: var(--color-epoch-primary); }
.action-btn.danger:hover { color: var(--color-error); border-color: var(--color-error); }

/* Modal */
.modal-overlay {
  position: fixed; inset: 0;
  background: rgba(0,0,0,0.4);
  display: flex; align-items: center; justify-content: center;
  z-index: 200;
}

.modal {
  background: var(--color-surface);
  border-radius: 8px;
  padding: var(--space-l);
  width: 100%; max-width: 520px;
  max-height: 90vh; overflow-y: auto;
  box-shadow: 0 4px 24px rgba(0,0,0,0.15);
}

.modal-title {
  font-family: var(--font-serif);
  font-size: 1.125rem;
  margin-bottom: var(--space-l);
}

.field-group { margin-bottom: var(--space-m); }

.field-label {
  display: block;
  font-family: var(--font-sans);
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--color-text-secondary);
  margin-bottom: var(--space-xs);
}

.field-input, .field-textarea {
  width: 100%;
  padding: var(--space-s) var(--space-m);
  font-family: var(--font-sans);
  font-size: 0.875rem;
  color: var(--color-text-primary);
  background: var(--color-bg);
  border: 1px solid var(--color-border);
  border-radius: 4px;
  box-sizing: border-box;
}

.field-textarea {
  resize: vertical;
  line-height: 1.5;
}

.field-input:focus, .field-textarea:focus {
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

.save-btn:hover { opacity: 0.9; }
.save-btn:disabled { opacity: 0.5; cursor: not-allowed; }

.modal-hint {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-text-secondary);
  margin-bottom: var(--space-m);
  font-style: italic;
}

.no-stories {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-stub);
  padding: var(--space-s);
}

.story-select-list {
  max-height: 250px;
  overflow-y: auto;
  border: 1px solid var(--color-border);
  border-radius: 4px;
  margin-bottom: var(--space-m);
}

.story-select-item {
  display: flex;
  align-items: center;
  gap: var(--space-s);
  padding: var(--space-s) var(--space-m);
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  cursor: pointer;
  border-bottom: 1px solid var(--color-border);
}

.story-select-item:last-child { border-bottom: none; }
.story-select-item:hover { background: var(--color-bg); }
.story-select-item.selected { background: #EFF6FF; }

.story-select-item input[type="radio"] { flex-shrink: 0; }

.story-select-content {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.story-select-title { font-weight: 600; color: var(--color-text-primary); }
.story-select-meta { font-size: 0.75rem; color: var(--color-stub); }
</style>
