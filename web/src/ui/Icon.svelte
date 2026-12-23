<script lang="ts">
  let { name, class: cls = '' }: { name: string; class?: string } = $props();
</script>

<svg class="ic {cls}" aria-hidden="true"><use href="#i-{name}" /></svg>
