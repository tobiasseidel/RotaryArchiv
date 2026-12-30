<script setup>
</script>

<template>
  <div class="view-about">
    <div class="view-about-inner">
      <h1>Über das Projekt</h1>
      <p>
        RotaryArchiv ist das digitale Archiv des Rotary Clubs Dresden.
        Historische Protokolle, Einladungen und Dokumente werden erfasst,
        per OCR erschlossen und für die Recherche zugänglich gemacht.
      </p>
      <p>
        Die Nutzung des Archivs setzt eine Anmeldung voraus.
      </p>
    </div>
  </div>
</template>

<style scoped>
.view-about-inner {
  max-width: var(--grid-max);
  margin: 0 auto;
  padding: var(--space-xl) var(--space-l);
}
.view-about-inner h1 {
  font-family: var(--font-serif);
  font-size: 1.75rem;
  margin-bottom: var(--space-m);
  color: var(--color-text-primary);
}
.view-about-inner p {
  font-family: var(--font-sans);
  color: var(--color-text-secondary);
  line-height: 1.6;
  margin-bottom: var(--space-m);
}
</style>
