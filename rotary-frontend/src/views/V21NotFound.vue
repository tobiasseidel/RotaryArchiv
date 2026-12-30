<script setup>
import { RouterLink } from 'vue-router'
</script>

<template>
  <div class="view-not-found">
    <div class="view-not-found-inner">
      <p class="code">404</p>
      <h1>Seite nicht gefunden</h1>
      <p class="hint">
        Diese Adresse existiert nicht oder wurde verschoben.
      </p>
      <RouterLink to="/" class="back-link">Zur Startseite</RouterLink>
    </div>
  </div>
</template>

<style scoped>
.view-not-found-inner {
  max-width: var(--grid-max);
  margin: 0 auto;
  padding: var(--space-2xl) var(--space-l);
  text-align: center;
}
.code {
  font-family: var(--font-serif);
  font-size: 3rem;
  color: var(--color-stub);
  margin-bottom: var(--space-s);
}
.view-not-found-inner h1 {
  font-family: var(--font-serif);
  font-size: 1.5rem;
  margin-bottom: var(--space-s);
  color: var(--color-text-primary);
}
.hint {
  font-family: var(--font-sans);
  color: var(--color-text-secondary);
  margin-bottom: var(--space-l);
}
.back-link {
  font-family: var(--font-sans);
  font-weight: 600;
  color: var(--color-epoch-primary);
  text-decoration: none;
}
.back-link:hover {
  text-decoration: underline;
}
</style>
