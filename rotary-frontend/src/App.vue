<script setup>
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { useEpochStore } from '@/stores/epoch'
import AppShell from '@/components/AppShell.vue'

const route = useRoute()
const epochStore = useEpochStore()

const isAdmin = computed(() => route.path.startsWith('/admin'))
</script>

<template>
  <AppShell v-if="!isAdmin" :class="epochStore.epochClass">
    <RouterView />
  </AppShell>
  <RouterView v-else />
</template>
