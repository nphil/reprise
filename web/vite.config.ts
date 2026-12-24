import { svelte } from '@sveltejs/vite-plugin-svelte';
import { defineConfig } from 'vite';

export default defineConfig({
  plugins: [svelte()],
  // Fonts and pictures stay files, so the content policy needs no data: fonts.
  build: { assetsInlineLimit: 0, modulePreload: { polyfill: false } },
});
