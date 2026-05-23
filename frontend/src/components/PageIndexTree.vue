<script setup>
defineOptions({ name: 'PageIndexTree' })

const props = defineProps({
  nodes: {
    type: Array,
    default: () => []
  },
  selectedNodeId: {
    type: String,
    default: ''
  },
  depth: {
    type: Number,
    default: 0
  }
})

const emit = defineEmits(['select'])

function pickNode(node) {
  emit('select', node)
}

function bubbleNode(node) {
  emit('select', node)
}
</script>

<template>
  <ul v-if="props.nodes.length" class="tree-list">
    <li v-for="node in props.nodes" :key="node.node_id || `${depth}-${node.title}`" class="tree-item">
      <button
        type="button"
        class="tree-button"
        :class="{ active: props.selectedNodeId && props.selectedNodeId === node.node_id }"
        :style="{ '--depth': depth }"
        @click="pickNode(node)"
      >
        <span class="tree-title">{{ node.title || '未命名节点' }}</span>
        <span class="tree-meta">{{ node.line_num ? `行 ${node.line_num}` : '' }}</span>
      </button>

      <PageIndexTree
        v-if="node.nodes && node.nodes.length"
        :nodes="node.nodes"
        :depth="depth + 1"
        :selected-node-id="props.selectedNodeId"
        @select="bubbleNode"
      />
    </li>
  </ul>
</template>

<style scoped>
.tree-list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.tree-item {
  margin: 0;
}

.tree-button {
  align-items: center;
  background: transparent;
  border: 0;
  border-left: 1px solid rgba(32, 64, 54, 0.12);
  color: inherit;
  cursor: pointer;
  display: grid;
  gap: 0.35rem;
  justify-items: start;
  margin-left: calc(var(--depth) * 1rem);
  padding: 0.6rem 0.9rem;
  text-align: left;
  width: calc(100% - (var(--depth) * 1rem));
}

.tree-button:hover {
  background: rgba(235, 244, 233, 0.9);
}

.tree-button.active {
  background: rgba(28, 72, 60, 0.12);
  border-left-color: rgba(28, 72, 60, 0.45);
}

.tree-title {
  font-size: 0.94rem;
  font-weight: 600;
  line-height: 1.45;
}

.tree-meta {
  color: rgba(52, 73, 66, 0.8);
  font-size: 0.78rem;
}
</style>