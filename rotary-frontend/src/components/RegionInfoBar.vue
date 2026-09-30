<script setup>
import { computed } from 'vue'

const props = defineProps({
  region: { type: Object, default: null },
  selected: { type: Boolean, default: false }
})

const emit = defineEmits(['clear'])

const KIND_LABELS = {
  text: 'Textstelle',
  note: 'Notiz',
  story: 'Story-Quelle',
  entity: 'Erwähnung'
}

const title = computed(() => {
  const r = props.region
  if (!r) return ''
  if (r.kind === 'story') return r.story_title || 'Story-Quelle'
  if (r.kind === 'entity') return r.label || 'Erwähnung'
  if (r.kind === 'note') return r.author ? `Notiz von ${r.author}` : 'Notiz'
  return r.text || ''
})

const kindLabel = computed(() => (props.region ? KIND_LABELS[props.region.kind] : ''))
const showPersonLink = computed(() => props.region?.kind === 'entity' && props.region.person_slug)
const showStoryLink = computed(() => props.region?.kind === 'story' && props.region.story_slug)
</script>

<template>
  <div v-if="region" class="region-info" :class="{ selected }" role="status">
    <span class="info-kind" :class="`kind-${region.kind}`">{{ kindLabel }}</span>
    <span class="info-text" :title="title">{{ title }}</span>
    <RouterLink
      v-if="showPersonLink"
      :to="'/person/' + region.person_slug"
      class="info-link"
    >Zur Person →</RouterLink>
    <RouterLink
      v-if="showStoryLink"
      :to="'/geschichte/' + region.story_slug"
      class="info-link"
    >Story öffnen →</RouterLink>
    <button
      v-if="selected"
      type="button"
      class="info-clear"
      aria-label="Auswahl aufheben"
      @click="emit('clear')"
    >✕</button>
  </div>
</template>

<style scoped>
.region-info {
  display: flex;
  align-items: center;
  gap: var(--space-s);
  min-height: 28px;
  padding: 4px var(--space-s);
  margin-bottom: var(--space-xs);
  background: var(--color-bg);
  border: 1px solid var(--color-border);
  border-radius: 4px;
  font-family: var(--font-sans);
  font-size: 0.8125rem;
}

.region-info.selected {
  border-color: var(--color-epoch-primary);
  background: var(--color-surface);
}

.info-kind {
  flex: none;
  font-size: 0.6875rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  padding: 1px 6px;
  border-radius: 3px;
  background: var(--color-epoch-primary);
  color: var(--color-surface);
}

.info-kind.kind-note { background: #C77700; }
.info-kind.kind-story { background: #6B4E8A; }
.info-kind.kind-entity { background: #2E7D32; }

.info-text {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--color-text-primary);
}

.info-link {
  flex: none;
  color: var(--color-epoch-primary);
  font-weight: 600;
  text-decoration: none;
}

.info-link:hover {
  text-decoration: underline;
}

.info-clear {
  flex: none;
  border: none;
  background: none;
  cursor: pointer;
  color: var(--color-stub);
  font-size: 0.875rem;
  line-height: 1;
  padding: 2px 4px;
}

.info-clear:hover {
  color: var(--color-text-primary);
}
</style>
