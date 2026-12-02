<script setup lang="ts">
import type {Theme} from './appearance'
const theme=defineModel<Theme>({required:true})
</script>
<template>
  <select v-model="theme" class="theme-choice" aria-label="Тема сайта" title="Тема сайта">
    <option value="system">Системная</option><option value="light">Светлая</option><option value="dark">Тёмная</option>
  </select>
</template>
