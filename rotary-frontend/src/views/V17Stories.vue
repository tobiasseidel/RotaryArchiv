<script setup>
import { ref, onMounted, computed } from 'vue'
import { useAuthStore } from '@/stores/auth'
import AdminLayout from '@/components/AdminLayout.vue'

const authStore = useAuthStore()

const stories = ref([])
const loading = ref(false)
const showCreateModal = ref(false)
const editingStory = ref(null)
const showEditModal = ref(false)
const message = ref(null)
const messageType = ref(null)
const sharedNotes = ref([])
const selectedNoteIds = ref([])

const formData = ref({
  slug: '',
  title: '',
  teaser: '',
  body: '',
  epoch: '',
  image_url: '',
  is_published: false,
  is_featured: false
})

const filterPublished = ref(null)

onMounted(async () => {
  await loadStories()
})

async function loadStories() {
  loading.value = true
  try {
    const query = filterPublished.value !== null ? `?published=${filterPublished.value}` : ''
    const res = await fetch(`/api/stories${query}`, { credentials: 'include' })
    if (res.ok) stories.value = await res.json()
  } finally {
    loading.value = false
  }
}

async function loadSharedNotes() {
  const res = await fetch('/api/notes/shared', { credentials: 'include' })
  if (res.ok) sharedNotes.value = await res.json()
}

async function loadStoryNotes(storyId) {
  const res = await fetch(`/api/stories/${storyId}`, { credentials: 'include' })
  if (res.ok) {
    const detail = await res.json()
    selectedNoteIds.value = (detail.notes || []).map(n => n.id)
  }
}

function showMessage(text, type = 'success') {
  message.value = text
  messageType.value = type
  setTimeout(() => { message.value = null }, 3000)
}

function openCreate() {
  formData.value = {
    slug: '',
    title: '',
    teaser: '',
    body: '',
    epoch: '',
    image_url: '',
    is_published: false,
    is_featured: false
  }
  selectedNoteIds.value = []
  showCreateModal.value = true
  loadSharedNotes()
}

async function createStory() {
  try {
    const res = await fetch('/api/stories', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ...(authStore.isAdmin
          ? formData.value
          : (({ is_published, is_featured, ...rest }) => rest)(formData.value)),
        note_ids: selectedNoteIds.value
      })
    })
    if (!res.ok) {
      const err = await res.json()
      throw new Error(err.detail || 'Fehler beim Erstellen')
    }
    showCreateModal.value = false
    showMessage('Story erstellt')
    await loadStories()
  } catch (err) {
    showMessage(err.message, 'error')
  }
}

function openEdit(story) {
  editingStory.value = story
  formData.value = {
    slug: story.slug,
    title: story.title,
    teaser: story.teaser || '',
    body: story.body || '',
    epoch: story.epoch || '',
    image_url: story.image_url || '',
    is_published: story.is_published,
    is_featured: story.is_featured
  }
  showEditModal.value = true
  loadSharedNotes()
  loadStoryNotes(story.id)
}

async function saveEdit() {
  try {
    const res = await fetch(`/api/stories/${editingStory.value.id}`, {
      method: 'PATCH',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ...(authStore.isAdmin
          ? formData.value
          : (({ is_published, is_featured, ...rest }) => rest)(formData.value)),
        note_ids: selectedNoteIds.value
      })
    })
    if (!res.ok) {
      const err = await res.json()
      throw new Error(err.detail || 'Fehler beim Speichern')
    }
    showEditModal.value = false
    showMessage('Story aktualisiert')
    await loadStories()
  } catch (err) {
    showMessage(err.message, 'error')
  }
}

async function deleteStory(story) {
  if (!confirm(`Story "${story.title}" wirklich löschen?`)) return
  try {
    const res = await fetch(`/api/stories/${story.id}`, {
      method: 'DELETE',
      credentials: 'include'
    })
    if (!res.ok) throw new Error('Fehler beim Löschen')
    showMessage('Story gelöscht')
    await loadStories()
  } catch (err) {
    showMessage(err.message, 'error')
  }
}

async function togglePublished(story) {
  try {
    const res = await fetch(`/api/stories/${story.id}`, {
      method: 'PATCH',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ is_published: !story.is_published })
    })
    if (!res.ok) throw new Error('Fehler')
    await loadStories()
  } catch (err) {
    showMessage(err.message, 'error')
  }
}

async function toggleFeatured(story) {
  try {
    const res = await fetch(`/api/stories/${story.id}`, {
      method: 'PATCH',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ is_featured: !story.is_featured })
    })
    if (!res.ok) throw new Error('Fehler')
    await loadStories()
  } catch (err) {
    showMessage(err.message, 'error')
  }
}

function formatDate(dateStr) {
  if (!dateStr) return '-'
  return new Date(dateStr).toLocaleString('de-DE', {
    day: '2-digit', month: '2-digit', year: 'numeric'
  })
}

function toggleNoteSelection(noteId) {
  const idx = selectedNoteIds.value.indexOf(noteId)
  if (idx === -1) {
    selectedNoteIds.value.push(noteId)
  } else {
    selectedNoteIds.value.splice(idx, 1)
  }
}
</script>

<template>
  <AdminLayout>
    <div class="stories-page">
      <div class="page-header">
        <h1 class="page-title">Stories</h1>
        <button @click="openCreate" class="create-btn">+ Neue Story</button>
      </div>

      <div v-if="message" :class="['message', messageType]">{{ message }}</div>

      <div class="filters">
        <select v-model="filterPublished" @change="loadStories" class="filter-select">
          <option :value="null">Alle</option>
          <option :value="true">Veröffentlicht</option>
          <option :value="false">Entwürfe</option>
        </select>
        <span class="count">{{ stories.length }} Stories</span>
      </div>

      <div v-if="loading" class="loading">Lade Stories...</div>

      <div v-else-if="stories.length === 0" class="empty-state">
        Keine Stories vorhanden
      </div>

      <div v-else class="stories-list">
        <div v-for="story in stories" :key="story.id" class="story-card">
          <div class="story-main">
            <div class="story-info">
              <div class="story-title">{{ story.title }}</div>
              <div class="story-meta">
                <span class="story-slug">/{{ story.slug }}</span>
                <span v-if="story.epoch" class="story-epoch">{{ story.epoch }}</span>
                <span class="story-date">{{ formatDate(story.updated_at) }}</span>
              </div>
              <div v-if="story.teaser" class="story-teaser">{{ story.teaser }}</div>
            </div>
            <div class="story-status">
              <button
                v-if="authStore.isAdmin"
                @click="togglePublished(story)"
                :class="['toggle-btn', story.is_published ? 'active-green' : 'inactive']"
              >
                {{ story.is_published ? 'Publiziert' : 'Entwurf' }}
              </button>
              <span
                v-else
                :class="['toggle-btn', story.is_published ? 'active-green' : 'inactive']"
                :title="story.is_published ? 'Veröffentlicht' : 'Entwurf'"
              >
                {{ story.is_published ? 'Publiziert' : 'Entwurf' }}
              </span>
              <button
                v-if="authStore.isAdmin"
                @click="toggleFeatured(story)"
                :class="['toggle-btn', story.is_featured ? 'active-gold' : 'inactive']"
              >
                {{ story.is_featured ? '★ Feature' : '☆ Feature' }}
              </button>
            </div>
          </div>
          <div class="story-actions">
            <button @click="openEdit(story)" class="action-btn">Bearbeiten</button>
            <button
              v-if="authStore.isAdmin"
              @click="deleteStory(story)"
              class="action-btn danger"
            >Löschen</button>
          </div>
        </div>
      </div>

      <!-- Create/Edit Modal -->
      <div v-if="showCreateModal || showEditModal" class="modal-overlay" @click.self="showCreateModal = false; showEditModal = false">
        <div class="modal">
          <h2 class="modal-title">{{ showCreateModal ? 'Neue Story' : 'Story bearbeiten' }}</h2>

          <div class="field-group">
            <label class="field-label">Slug</label>
            <input v-model="formData.slug" type="text" class="field-input" :disabled="showEditModal" />
          </div>
          <div class="field-group">
            <label class="field-label">Titel</label>
            <input v-model="formData.title" type="text" class="field-input" />
          </div>
          <div class="field-group">
            <label class="field-label">Teaser</label>
            <input v-model="formData.teaser" type="text" class="field-input" />
          </div>
          <div class="field-group">
            <label class="field-label">Body (Markdown)</label>
            <textarea v-model="formData.body" class="field-textarea" rows="8"></textarea>
          </div>
          <div class="field-row">
            <div class="field-group half">
              <label class="field-label">Epoche</label>
              <input v-model="formData.epoch" type="text" class="field-input" />
            </div>
            <div class="field-group half">
              <label class="field-label">Bild-URL</label>
              <input v-model="formData.image_url" type="text" class="field-input" />
            </div>
          </div>
          <div class="field-checks" v-if="authStore.isAdmin">
            <label class="check-label">
              <input type="checkbox" v-model="formData.is_published" /> Veröffentlicht
            </label>
            <label class="check-label">
              <input type="checkbox" v-model="formData.is_featured" /> Featured
            </label>
          </div>

          <!-- Shared Notes Selection -->
          <div class="notes-section">
            <label class="field-label">Verknüpfte Notizen ({{ selectedNoteIds.length }})</label>
            <div v-if="sharedNotes.length === 0" class="no-notes">
              Keine geteilten Notizen vorhanden
            </div>
            <div v-else class="notes-select-list">
              <label
                v-for="note in sharedNotes"
                :key="note.id"
                class="note-select-item"
                :class="{ selected: selectedNoteIds.includes(note.id) }"
              >
                <input
                  type="checkbox"
                  :checked="selectedNoteIds.includes(note.id)"
                  @change="toggleNoteSelection(note.id)"
                />
                <div class="note-select-content">
                  <span class="note-select-author">{{ note.note_author }}</span>
                  <span class="note-select-text">{{ note.text?.substring(0, 120) }}{{ note.text?.length > 120 ? '…' : '' }}</span>
                  <span v-if="note.filename" class="note-select-doc">{{ note.filename }}<span v-if="note.page_number">, S. {{ note.page_number }}</span></span>
                </div>
              </label>
            </div>
          </div>

          <div class="modal-actions">
            <button @click="showCreateModal = false; showEditModal = false" class="cancel-btn">Abbrechen</button>
            <button @click="showCreateModal ? createStory() : saveEdit()" class="save-btn">
              {{ showCreateModal ? 'Erstellen' : 'Speichern' }}
            </button>
          </div>
        </div>
      </div>
    </div>
  </AdminLayout>
</template>

<style scoped>
.stories-page { max-width: 900px; }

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

.filters {
  display: flex;
  align-items: center;
  gap: var(--space-m);
  margin-bottom: var(--space-l);
}

.filter-select {
  padding: var(--space-s) var(--space-m);
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 4px;
}

.count {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-stub);
}

.loading, .empty-state {
  padding: var(--space-2xl);
  text-align: center;
  font-family: var(--font-sans);
  font-size: 0.875rem;
  color: var(--color-stub);
}

.stories-list {
  display: flex;
  flex-direction: column;
  gap: var(--space-s);
}

.story-card {
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 6px;
  padding: var(--space-m);
}

.story-main {
  display: flex;
  justify-content: space-between;
  gap: var(--space-l);
  margin-bottom: var(--space-s);
}

.story-info { flex: 1; min-width: 0; }

.story-title {
  font-family: var(--font-sans);
  font-size: 0.9375rem;
  font-weight: 600;
  color: var(--color-text-primary);
  margin-bottom: 4px;
}

.story-meta {
  display: flex;
  gap: var(--space-s);
  font-family: var(--font-sans);
  font-size: 0.75rem;
  color: var(--color-stub);
  margin-bottom: 4px;
}

.story-epoch {
  padding: 0 6px;
  background: var(--color-epoch-badge);
  border-radius: 3px;
  color: var(--color-epoch-primary);
  font-weight: 600;
}

.story-teaser {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.story-status {
  display: flex;
  gap: var(--space-xs);
  flex-shrink: 0;
}

.toggle-btn {
  padding: 4px 10px;
  font-family: var(--font-sans);
  font-size: 0.6875rem;
  font-weight: 600;
  border: 1px solid var(--color-border);
  border-radius: 3px;
  cursor: pointer;
  white-space: nowrap;
}

.toggle-btn.active-green { background: #D1FAE5; color: #065F46; border-color: #BBF7D0; }
.toggle-btn.active-gold { background: #FEF3C7; color: #92400E; border-color: #FDE68A; }
.toggle-btn.inactive { background: var(--color-bg); color: var(--color-stub); }

.story-actions {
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
  width: 100%; max-width: 560px;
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
}

.field-textarea {
  resize: vertical;
  font-family: monospace;
  font-size: 0.8125rem;
}

.field-input:focus, .field-textarea:focus {
  outline: none;
  border-color: var(--color-epoch-primary);
}

.field-row { display: flex; gap: var(--space-m); }
.field-group.half { flex: 1; }

.field-checks {
  display: flex;
  gap: var(--space-l);
  margin-bottom: var(--space-m);
}

.check-label {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-text-primary);
  display: flex;
  align-items: center;
  gap: var(--space-xs);
  cursor: pointer;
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

/* Notes selection */
.notes-section { margin-bottom: var(--space-m); }

.no-notes {
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  color: var(--color-stub);
  padding: var(--space-s);
}

.notes-select-list {
  max-height: 200px;
  overflow-y: auto;
  border: 1px solid var(--color-border);
  border-radius: 4px;
}

.note-select-item {
  display: flex;
  align-items: flex-start;
  gap: var(--space-s);
  padding: var(--space-s) var(--space-m);
  font-family: var(--font-sans);
  font-size: 0.8125rem;
  cursor: pointer;
  border-bottom: 1px solid var(--color-border);
}

.note-select-item:last-child { border-bottom: none; }
.note-select-item:hover { background: var(--color-bg); }
.note-select-item.selected { background: #EFF6FF; }

.note-select-item input[type="checkbox"] {
  margin-top: 3px;
  flex-shrink: 0;
}

.note-select-content {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.note-select-author {
  font-weight: 600;
  color: var(--color-text-secondary);
  font-size: 0.75rem;
}

.note-select-text {
  color: var(--color-text-primary);
  line-height: 1.4;
  overflow: hidden;
  text-overflow: ellipsis;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.note-select-doc {
  font-size: 0.6875rem;
  color: var(--color-stub);
}
</style>
