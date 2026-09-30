<script setup>
import { computed } from 'vue'

const props = defineProps({
  regions: { type: Array, default: () => [] },
  selectedId: { type: String, default: null },
  targetId: { type: String, default: null },
  interactive: { type: Boolean, default: true }
})

const emit = defineEmits(['select', 'hover'])

const KIND_LABELS = {
  text: 'Text',
  note: 'Notiz',
  story: 'Story',
  entity: 'Erwähnung',
  ignore: 'Ignore-Region'
}

function boxStyle(region) {
  const [x1, y1, x2, y2] = region.bbox
  return {
    left: `${x1 * 100}%`,
    top: `${y1 * 100}%`,
    width: `${(x2 - x1) * 100}%`,
    height: `${(y2 - y1) * 100}%`
  }
}

function ariaLabel(region) {
  const label = region.text || region.label || region.story_title || KIND_LABELS[region.kind]
  return `${KIND_LABELS[region.kind]}: ${label}`
}

const chipText = region => {
  if (region.kind === 'story') return region.story_title || 'Story'
  if (region.kind === 'entity') return region.label || 'Erwähnung'
  if (region.kind === 'note') return region.author ? `Notiz von ${region.author}` : 'Notiz'
  return ''
}

const isSelected = region => props.selectedId === region.id
</script>

<template>
  <div class="regions-layer">
    <button
      v-for="region in regions"
      :key="region.id"
      type="button"
      class="region-box"
      :class="[
        `kind-${region.kind}`,
        region.state ? `state-${region.state}` : null,
        { 'is-selected': isSelected(region), 'is-target': targetId === region.id }
      ]"
      :style="boxStyle(region)"
      :aria-label="ariaLabel(region)"
      :tabindex="interactive ? 0 : -1"
      @mouseenter="emit('hover', region)"
      @mouseleave="emit('hover', null)"
      @focus="emit('hover', region)"
      @blur="emit('hover', null)"
      @click.stop="interactive && emit('select', region)"
      @keydown.enter.stop.prevent="interactive && emit('select', region)"
    >
      <span v-if="chipText(region)" class="region-chip">{{ chipText(region) }}</span>
    </button>
  </div>
</template>

<style scoped>
.regions-layer {
  position: absolute;
  inset: 0;
  pointer-events: none;
}

.region-box {
  position: absolute;
  padding: 0;
  margin: 0;
  border: 1.5px solid transparent;
  background: transparent;
  cursor: pointer;
  pointer-events: auto;
  border-radius: 2px;
  transition: background-color 120ms ease, border-color 120ms ease, box-shadow 120ms ease;
}

/* ── Review-Status (nur Admin-Viewer): überlagert die Kind-Farben.
      Höhere Spezifität als .kind-*, Hover/.is-selected der Kind-Regeln
      kommt danach und gewinnt weiterhin. ── */
.region-box.state-open {
  border-color: #EF6C00;
  background: rgba(239, 108, 0, 0.14);
}

.region-box.state-approved {
  border-color: #2E7D32;
  background: rgba(46, 125, 50, 0.16);
}

.region-box.state-rejected {
  border-color: #C62828;
  background: rgba(198, 40, 40, 0.18);
}

.region-box.state-ignored {
  border-color: #9E9E9E;
  border-style: dashed;
  background: rgba(120, 120, 120, 0.1);
  opacity: 0.7;
}

/* ── Text-Boxen (OCR): dezent, stärker bei Hover ── */
.kind-text {
  border-color: rgba(44, 74, 62, 0.45);
  background: rgba(44, 74, 62, 0.07);
}

.kind-text:hover,
.kind-text.is-selected {
  border-color: var(--color-epoch-primary);
  background: rgba(44, 74, 62, 0.18);
  box-shadow: 0 0 0 2px rgba(44, 74, 62, 0.25);
  z-index: 3;
}

/* ── Notizen: orange gestrichelt ── */
.kind-note {
  border: 1.5px dashed #C77700;
  background: rgba(199, 119, 0, 0.1);
}

.kind-note:hover,
.kind-note.is-selected {
  background: rgba(199, 119, 0, 0.24);
  box-shadow: 0 0 0 2px rgba(199, 119, 0, 0.3);
  z-index: 3;
}

/* ── Story-Boxen:violett, kräftiger ── */
.kind-story {
  border: 2px solid #6B4E8A;
  background: rgba(107, 78, 138, 0.12);
}

.kind-story:hover,
.kind-story.is-selected {
  background: rgba(107, 78, 138, 0.26);
  box-shadow: 0 0 0 2px rgba(107, 78, 138, 0.35);
  z-index: 3;
}

/* ── Erschließungs-Erwähnungen: grün gepunktet ── */
.kind-entity {
  border: 1.5px dotted #2E7D32;
  background: rgba(46, 125, 50, 0.1);
}

.kind-entity:hover,
.kind-entity.is-selected {
  background: rgba(46, 125, 50, 0.24);
  box-shadow: 0 0 0 2px rgba(46, 125, 50, 0.3);
  z-index: 3;
}

.region-chip {
  position: absolute;
  top: -1.35em;
  left: -1px;
  max-width: 22ch;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: var(--font-sans);
  font-size: 0.6875rem;
  line-height: 1.3;
  padding: 1px 6px;
  border-radius: 3px;
  background: var(--color-epoch-primary);
  color: var(--color-surface);
  pointer-events: none;
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.25);
}

.kind-note .region-chip { background: #C77700; }
.kind-story .region-chip { background: #6B4E8A; }
.kind-entity .region-chip { background: #2E7D32; }

/* ── Deep-Link-Ziel: pulsieren ── */
.region-box.is-target {
  animation: region-pulse 1.4s ease-in-out 4;
  z-index: 4;
}

@keyframes region-pulse {
  0%,
  100% {
    box-shadow: 0 0 0 0 rgba(255, 152, 0, 0);
  }
  50% {
    box-shadow: 0 0 0 6px rgba(255, 152, 0, 0.55);
    background: rgba(255, 152, 0, 0.3);
    border-color: #ff9800;
  }
}

@media (prefers-reduced-motion: reduce) {
  .region-box.is-target {
    animation: none;
    box-shadow: 0 0 0 4px rgba(255, 152, 0, 0.6);
    border-color: #ff9800;
  }
}
</style>
