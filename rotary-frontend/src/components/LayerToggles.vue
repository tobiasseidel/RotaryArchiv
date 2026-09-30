<script setup>
defineProps({
  layers: { type: Object, required: true },
  counts: { type: Object, default: () => ({ text: 0, note: 0, story: 0, entity: 0 }) },
  compact: { type: Boolean, default: false },
  /** Eigene Ebenen-Liste (z.B. Admin-Viewer), sonst die Standard-Vier. */
  kinds: { type: Array, default: null }
})

const emit = defineEmits(['toggle'])

const KINDS = [
  { key: 'text', label: 'Text' },
  { key: 'note', label: 'Notizen' },
  { key: 'story', label: 'Stories' },
  { key: 'entity', label: 'Erwähnungen' }
]
</script>

<template>
  <div class="layer-toggles" :class="{ compact }" role="group" aria-label="Box-Ebenen ein-/ausblenden">
    <button
      v-for="kind in (kinds || KINDS)"
      :key="kind.key"
      type="button"
      class="layer-btn"
      :class="{ active: layers[kind.key], 'has-boxes': counts[kind.key] > 0 }"
      :aria-pressed="layers[kind.key]"
      :title="`${kind.key === 'text' ? 'OCR-Textboxen' : kind.label} ein-/ausblenden`"
      @click="emit('toggle', kind.key)"
    >
      <span class="layer-dot" :class="`dot-${kind.key}`"></span>
      <span class="layer-label">{{ kind.label }}</span>
      <span class="layer-count">{{ counts[kind.key] || 0 }}</span>
    </button>
  </div>
</template>

<style scoped>
.layer-toggles {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-xs);
}

.layer-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-family: var(--font-sans);
  font-size: 0.75rem;
  padding: 4px 8px;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 4px;
  color: var(--color-text-secondary);
  cursor: pointer;
  opacity: 0.55;
  transition: opacity 120ms ease, border-color 120ms ease;
}

.layer-btn.active {
  opacity: 1;
  border-color: var(--color-epoch-primary);
}

.layer-btn.has-boxes {
  font-weight: 600;
}

.layer-dot {
  width: 10px;
  height: 10px;
  border-radius: 2px;
  border: 1.5px solid transparent;
  flex: none;
}

.dot-text { border-color: rgba(44, 74, 62, 0.7); background: rgba(44, 74, 62, 0.2); }
.dot-note { border: 1.5px dashed #C77700; background: rgba(199, 119, 0, 0.2); }
.dot-story { border-color: #6B4E8A; background: rgba(107, 78, 138, 0.25); }
.dot-entity { border: 1.5px dotted #2E7D32; background: rgba(46, 125, 50, 0.2); }

.layer-count {
  font-variant-numeric: tabular-nums;
  font-size: 0.6875rem;
  color: var(--color-stub);
}

.compact .layer-label {
  display: none;
}
</style>
