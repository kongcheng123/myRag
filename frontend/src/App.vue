<script setup>
import { computed, onMounted, ref } from 'vue'
import PageIndexTree from './components/PageIndexTree.vue'

const documents = ref([])
const selectedDocId = ref('')
const selectedDocDetail = ref(null)
const selectedNode = ref(null)
const documentSearch = ref('')
const uploadFile = ref(null)
const question = ref('')
const queryResult = ref(null)
const queryThreads = ref([])
const activeQueryId = ref('')
const queryLoading = ref(false)
const uploadLoading = ref(false)
const deletingDocId = ref('')
const documentsLoading = ref(false)
const detailLoading = ref(false)
const activeDetailTab = ref('summary')
const errorMessage = ref('')
const activeView = ref('query')

const filteredDocuments = computed(() => {
  const keyword = documentSearch.value.trim().toLowerCase()
  if (!keyword) {
    return documents.value
  }

  return documents.value.filter((doc) => {
    return [doc.title, doc.summary, doc.doc_id]
      .join(' ')
      .toLowerCase()
      .includes(keyword)
  })
})

const selectedDocument = computed(() => {
  return documents.value.find((doc) => doc.doc_id === selectedDocId.value) ?? null
})

const activeQueryThread = computed(() => {
  return queryThreads.value.find((thread) => thread.id === activeQueryId.value) ?? null
})

const currentQueryPayload = computed(() => {
  return activeQueryThread.value ?? queryResult.value
})

const currentConversationTitle = computed(() => {
  const sourceText = activeQueryThread.value?.title || question.value.trim()
  return sourceText || '新对话'
})

const connectedDocumentTitles = computed(() => {
  return documents.value.slice(0, 4)
})

const formattedPageIndexJson = computed(() => {
  if (!selectedDocDetail.value?.pageindex_document) {
    return '{}'
  }
  return JSON.stringify(selectedDocDetail.value.pageindex_document, null, 2)
})

const querySummary = computed(() => {
  if (!currentQueryPayload.value) {
    return []
  }
  return currentQueryPayload.value.candidates ?? []
})

const matchedDocuments = computed(() => {
  if (!currentQueryPayload.value) {
    return []
  }
  return currentQueryPayload.value.matched_documents ?? []
})

const queryStatus = computed(() => {
  if (queryLoading.value) {
    return { label: '检索进行中', tone: 'loading' }
  }

  if (queryResult.value) {
    return { label: '结果已刷新', tone: 'success' }
  }

  return { label: '等待提问', tone: 'idle' }
})

const matchedNodeCount = computed(() => {
  return matchedDocuments.value.reduce((count, doc) => count + (doc.matched_nodes?.length ?? 0), 0)
})

const showDocumentDetailPanel = computed(() => {
  return detailLoading.value || !!selectedDocDetail.value
})

const starterPrompts = [
  {
    label: '人物能力',
    question: '谁能召唤亡灵？',
    summary: '快速验证角色能力和文档定位效果。'
  },
  {
    label: '系统概览',
    question: 'PageIndex 的核心作用是什么？',
    summary: '适合验证摘要召回和文档级解释。'
  },
  {
    label: '关系梳理',
    question: '红楼梦里贾宝玉和林黛玉是什么关系？',
    summary: '适合看结构化节点命中是否准确。'
  }
]

async function requestJson(url, options = {}) {
  const response = await fetch(url, options)
  const contentType = response.headers.get('content-type') || ''
  const data = contentType.includes('application/json') ? await response.json() : null

  if (!response.ok) {
    const detail = data?.detail || data?.message || `请求失败: ${response.status}`
    throw new Error(detail)
  }

  return data
}

function clearSelectedDocument() {
  selectedDocId.value = ''
  selectedDocDetail.value = null
  selectedNode.value = null
  activeDetailTab.value = 'summary'
}

function startNewConversation() {
  activeQueryId.value = ''
  question.value = ''
  queryResult.value = null
  errorMessage.value = ''
  focusQueryInput()
}

function applyStarterPrompt(promptText) {
  activeQueryId.value = ''
  queryResult.value = null
  question.value = promptText
  errorMessage.value = ''
  focusQueryInput()
}

function openQueryThread(threadId) {
  const thread = queryThreads.value.find((item) => item.id === threadId)
  if (!thread) {
    return
  }

  activeQueryId.value = thread.id
  question.value = thread.question
  queryResult.value = {
    question: thread.question,
    answer: thread.answer,
    candidates: thread.candidates,
    matched_documents: thread.matched_documents
  }
}

function buildThreadTitle(rawQuestion) {
  const normalized = (rawQuestion || '').trim()
  if (!normalized) {
    return '未命名对话'
  }
  return normalized.length > 18 ? `${normalized.slice(0, 18)}...` : normalized
}

function upsertQueryThread(result) {
  const threadId = activeQueryId.value || `query-${Date.now()}`
  const thread = {
    id: threadId,
    title: buildThreadTitle(result.question),
    question: result.question,
    answer: result.answer,
    candidates: result.candidates ?? [],
    matched_documents: result.matched_documents ?? [],
    updatedAt: new Date().toISOString()
  }

  const index = queryThreads.value.findIndex((item) => item.id === threadId)
  if (index >= 0) {
    queryThreads.value.splice(index, 1, thread)
  } else {
    queryThreads.value.unshift(thread)
  }
  activeQueryId.value = threadId
}

async function loadDocuments() {
  documentsLoading.value = true
  errorMessage.value = ''
  try {
    const data = await requestJson('/api/documents')
    documents.value = data.documents ?? []

     if (selectedDocId.value && !documents.value.some((doc) => doc.doc_id === selectedDocId.value)) {
      clearSelectedDocument()
    }
  } catch (error) {
    errorMessage.value = error.message
  } finally {
    documentsLoading.value = false
  }
}

async function openDocument(docId) {
  if (!docId) {
    return
  }

  selectedDocId.value = docId
  detailLoading.value = true
  errorMessage.value = ''
  activeDetailTab.value = 'summary'

  try {
    const data = await requestJson(`/api/documents/${docId}`)
    selectedDocDetail.value = data
    const firstNode = data.pageindex_structure?.[0] ?? null
    selectedNode.value = firstNode
  } catch (error) {
    errorMessage.value = error.message
  } finally {
    detailLoading.value = false
  }
}

function onFileSelected(event) {
  uploadFile.value = event.target.files?.[0] ?? null
}

async function submitUpload() {
  if (!uploadFile.value) {
    errorMessage.value = '请先选择一个文档。'
    return
  }

  uploadLoading.value = true
  errorMessage.value = ''

  const formData = new FormData()
  formData.append('file', uploadFile.value)

  try {
    const data = await requestJson('/api/documents/upload', {
      method: 'POST',
      body: formData
    })
    uploadFile.value = null
    const input = document.getElementById('upload-input')
    if (input) {
      input.value = ''
    }
    await loadDocuments()
  } catch (error) {
    errorMessage.value = error.message
  } finally {
    uploadLoading.value = false
  }
}

async function deleteDocument(doc) {
  const docLabel = doc.title || doc.doc_id
  const confirmed = window.confirm(`确认删除文档“${docLabel}”？这会同时移除摘要索引和 PageIndex 解析结果。`)
  if (!confirmed) {
    return
  }

  deletingDocId.value = doc.doc_id
  errorMessage.value = ''

  try {
    await requestJson(`/api/documents/${doc.doc_id}`, {
      method: 'DELETE'
    })
    if (selectedDocId.value === doc.doc_id) {
      clearSelectedDocument()
    }
    await loadDocuments()
  } catch (error) {
    errorMessage.value = error.message
  } finally {
    deletingDocId.value = ''
  }
}

async function runQuery() {
  if (!question.value.trim()) {
    errorMessage.value = '请输入要查询的问题。'
    return
  }

  queryLoading.value = true
  errorMessage.value = ''
  try {
    const result = await requestJson('/api/query', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({
        question: question.value,
        top_k_docs: 5,
        context_pages: 1,
        max_ranges_per_doc: 2
      })
    })
    queryResult.value = result
    upsertQueryThread(result)
  } catch (error) {
    errorMessage.value = error.message
  } finally {
    queryLoading.value = false
  }
}

function selectNode(node) {
  selectedNode.value = node
  activeDetailTab.value = 'structure'
}

async function ensureLibraryReady() {
  if (!documents.value.length) {
    await loadDocuments()
  }
}

function showQueryView() {
  activeView.value = 'query'
}

async function showLibraryView() {
  activeView.value = 'library'
  await ensureLibraryReady()
}

function focusQueryInput() {
  const input = document.getElementById('query-input')
  input?.focus()
}

onMounted(async () => {
  await loadDocuments()
})
</script>

<template>
  <div class="app-shell">
    <header class="product-header glass-panel">
      <div class="brand-lockup">
        <div class="brand-mark" aria-hidden="true">
          <span></span>
          <span></span>
          <span></span>
        </div>
        <div>
          <strong class="brand-title">myRag</strong>
          <p class="brand-subtitle">Knowledge Workspace</p>
        </div>
      </div>

      <nav class="product-nav">
        <button
          type="button"
          class="product-nav-item"
          :class="{ active: activeView === 'library' }"
          @click="showLibraryView"
        >
          知识库
        </button>
        <button
          type="button"
          class="product-nav-item"
          :class="{ active: activeView === 'query' }"
          @click="showQueryView"
        >
          聊天
        </button>
        <span class="product-nav-ghost">搜索</span>
        <span class="product-nav-ghost">Agent</span>
      </nav>

      <div class="product-actions">
        <div class="status-pill" :class="queryStatus.tone">
          <span class="status-dot"></span>
          {{ queryStatus.label }}
        </div>
        <div class="avatar-badge">R</div>
      </div>
    </header>

    <div v-if="errorMessage" class="error-banner global-banner">{{ errorMessage }}</div>

    <Transition name="view-fade" mode="out-in">
      <main v-if="activeView === 'query'" key="query-view" class="chat-workspace">
        <aside class="chat-assistant-panel glass-panel">
          <button type="button" class="primary-button assistant-create-button" @click="startNewConversation">
            新建对话
          </button>

          <section class="assistant-card panel-block">
            <div class="assistant-avatar">R</div>
            <div>
              <p class="section-title">检索助理</p>
              <p class="section-copy">已接入 {{ documents.length }} 份文档，支持摘要召回与 PageIndex 节点定位。</p>
            </div>
          </section>

          <section class="assistant-knowledge panel-block">
            <p class="assistant-section-title">知识范围</p>
            <div v-if="connectedDocumentTitles.length" class="assistant-chip-list">
              <span v-for="doc in connectedDocumentTitles" :key="doc.doc_id" class="assistant-doc-chip">{{ doc.title }}</span>
            </div>
            <div v-else class="empty-state compact">当前还没有文档，可先切换到知识库上传。</div>
          </section>

          <section class="assistant-knowledge panel-block">
            <p class="assistant-section-title">推荐提问</p>
            <button
              v-for="prompt in starterPrompts"
              :key="prompt.label"
              type="button"
              class="prompt-pick-button"
              @click="applyStarterPrompt(prompt.question)"
            >
              <strong>{{ prompt.label }}</strong>
              <span>{{ prompt.summary }}</span>
            </button>
          </section>
        </aside>

        <section class="chat-thread-panel glass-panel">
          <div class="chat-thread-header">
            <div class="thread-header-title">
              <p class="section-title">聊天</p>
              <span class="count-badge">{{ queryThreads.length }}</span>
            </div>
            <button type="button" class="session-add-button" @click="startNewConversation">+</button>
          </div>

          <div class="chat-thread-list">
            <button
              v-for="thread in queryThreads"
              :key="thread.id"
              type="button"
              class="chat-thread-item"
              :class="{ active: activeQueryId === thread.id }"
              @click="openQueryThread(thread.id)"
            >
              <strong>{{ thread.title }}</strong>
              <p>{{ thread.question }}</p>
            </button>

            <div v-if="!queryThreads.length" class="thread-empty-state">
              <p class="section-title">还没有聊天记录</p>
              <p>右侧输入问题后，会在这里累积当前会话列表。</p>
            </div>
          </div>
        </section>

        <section class="chat-main-panel glass-panel">
          <header class="chat-main-header">
            <div>
              <p class="eyebrow">聊天</p>
              <h2>{{ currentConversationTitle }}</h2>
            </div>
            <div class="chat-main-actions">
              <button type="button" class="ghost-button" @click="startNewConversation">新对话</button>
            </div>
          </header>

          <div class="chat-stream">
            <article class="chat-message assistant">
              <div class="message-avatar">R</div>
              <div class="message-bubble">
                <p class="message-label">检索助理</p>
                <p class="message-text">你好，我可以基于当前知识库回答问题，并展示命中文档和具体节点。</p>
              </div>
            </article>

            <article v-if="currentQueryPayload" class="chat-message user">
              <div class="message-avatar user-avatar">你</div>
              <div class="message-bubble user-bubble">
                <p class="message-text">{{ currentQueryPayload.question }}</p>
              </div>
            </article>

            <article v-if="queryLoading" class="chat-message assistant loading-message">
              <div class="message-avatar">R</div>
              <div class="message-bubble">
                <p class="message-label">检索中</p>
                <p class="message-text">正在召回文档、定位节点，并组织回答内容。</p>
              </div>
            </article>

            <article v-else-if="currentQueryPayload" class="chat-message assistant result-message">
              <div class="message-avatar">R</div>
              <div class="message-bubble">
                <div class="message-toolbar">
                  <p class="message-label">回答</p>
                  <span class="count-badge">{{ querySummary.length }} 份候选文档</span>
                </div>
                <p class="answer-text chat-answer-text">{{ currentQueryPayload.answer }}</p>

                <div class="chat-evidence-grid">
                  <section class="chat-evidence-card">
                    <div class="evidence-card-header">
                      <p class="section-title">命中文档</p>
                      <span class="count-badge">{{ querySummary.length }}</span>
                    </div>
                    <div v-if="querySummary.length" class="evidence-list">
                      <div v-for="candidate in querySummary" :key="candidate.doc_id" class="evidence-item">
                        <div class="candidate-topline">
                          <strong>{{ candidate.title }}</strong>
                          <span>分数 {{ candidate.score }}</span>
                        </div>
                        <p>{{ candidate.summary }}</p>
                      </div>
                    </div>
                    <div v-else class="empty-state compact">当前没有命中文档。</div>
                  </section>

                  <section class="chat-evidence-card">
                    <div class="evidence-card-header">
                      <p class="section-title">命中节点</p>
                      <span class="count-badge">{{ matchedNodeCount }}</span>
                    </div>
                    <div v-if="matchedDocuments.length" class="evidence-list">
                      <div v-for="matched in matchedDocuments" :key="matched.doc_id" class="evidence-item">
                        <div class="candidate-topline">
                          <strong>{{ matched.title }}</strong>
                          <span>{{ matched.matched_nodes?.length ?? 0 }} 个节点</span>
                        </div>
                        <div v-if="matched.matched_ranges?.length" class="range-badges compact-range-badges">
                          <span v-for="range in matched.matched_ranges" :key="`${matched.doc_id}-${range.display_range}-${range.reason}`" class="range-badge">
                            {{ range.display_range }}
                          </span>
                        </div>
                        <div v-if="matched.matched_nodes?.length" class="evidence-node-list">
                          <div v-for="node in matched.matched_nodes.slice(0, 2)" :key="`${matched.doc_id}-${node.node_id || node.display_range}`" class="evidence-node-item">
                            <div class="candidate-topline">
                              <strong>{{ node.title }}</strong>
                              <span>{{ node.display_range }}</span>
                            </div>
                            <p>{{ node.summary || node.reason }}</p>
                          </div>
                        </div>
                        <p v-else class="assistant-note">未定位到具体节点。</p>
                      </div>
                    </div>
                    <div v-else class="empty-state compact">当前没有节点命中结果。</div>
                  </section>
                </div>
              </div>
            </article>

            <div v-if="!currentQueryPayload && !queryLoading" class="chat-empty-state">
              <p class="section-title">从一个问题开始</p>
              <p>右侧会按聊天形式展示提问、回答，以及命中文档与节点。</p>
              <div class="chat-empty-grid">
                <button
                  v-for="prompt in starterPrompts"
                  :key="prompt.question"
                  type="button"
                  class="chat-empty-card"
                  @click="applyStarterPrompt(prompt.question)"
                >
                  <strong>{{ prompt.label }}</strong>
                  <span>{{ prompt.question }}</span>
                </button>
              </div>
            </div>
          </div>

          <div class="chat-composer panel-block">
            <textarea
              id="query-input"
              v-model="question"
              class="query-textarea chat-textarea"
              rows="5"
              placeholder="请输入你的问题，系统会结合摘要召回和 PageIndex 节点定位回答。"
            />
            <div class="chat-composer-footer">
              <div class="composer-hint">Top 5 摘要召回 · PageIndex 节点定位 · 证据同屏展示</div>
              <button class="primary-button large" :disabled="queryLoading" @click="runQuery">
                {{ queryLoading ? '检索中...' : '发送' }}
              </button>
            </div>
          </div>
        </section>
      </main>

      <main v-else key="library-view" class="library-screen">
        <section class="library-surface glass-panel">
          <header class="library-header">
            <div>
              <p class="eyebrow">Dataset</p>
              <h2>文档库</h2>
              <p class="section-copy">参考数据集管理台的表达方式，重点保留搜索、上传、列表和详情，不再堆叠多余装饰。</p>
            </div>
            <div class="library-header-stats">
              <article class="library-stat-card">
                <span class="meta-label">文档数量</span>
                <strong>{{ filteredDocuments.length }}</strong>
              </article>
              <article class="library-stat-card">
                <span class="meta-label">当前选择</span>
                <strong>{{ selectedDocument?.title || '--' }}</strong>
              </article>
            </div>
          </header>

          <section class="library-toolbar panel-block">
            <div class="library-toolbar-main">
              <label class="toolbar-upload-button" for="upload-input">选择文档</label>
              <input id="upload-input" class="hidden-input" type="file" accept=".pdf,.txt,.md,.markdown" @change="onFileSelected" />
              <div class="toolbar-file-chip">{{ uploadFile ? uploadFile.name : '支持 PDF / TXT / Markdown' }}</div>
              <button class="primary-button" :disabled="uploadLoading" @click="submitUpload">
                {{ uploadLoading ? '解析中...' : '上传并解析' }}
              </button>
            </div>
            <div class="library-toolbar-search">
              <input v-model="documentSearch" class="search-input" placeholder="搜索文档名称、摘要或文档 ID" />
            </div>
          </section>

          <section class="library-content-grid" :class="{ 'with-detail': showDocumentDetailPanel }">
            <section class="library-list panel-block">
              <div class="library-list-header">
                <div>
                  <p class="section-title">全部文档</p>
                  <p class="section-copy list-copy">按摘要快速浏览文档，点击“查看详情”后再进入 PageIndex 结构查看。</p>
                </div>
                <span class="count-badge">{{ filteredDocuments.length }}</span>
              </div>

              <div v-if="documentsLoading" class="empty-state">正在加载文档...</div>
              <div v-else-if="!filteredDocuments.length" class="empty-state">暂无文档。</div>
              <article
                v-for="doc in filteredDocuments"
                :key="doc.doc_id"
                class="dataset-row"
                :class="{ active: selectedDocId === doc.doc_id && showDocumentDetailPanel }"
              >
                <div class="dataset-row-main">
                  <div class="dataset-row-head">
                    <div>
                      <strong>{{ doc.title }}</strong>
                      <p class="dataset-row-id">{{ doc.doc_id }}</p>
                    </div>
                    <span class="dataset-type-badge">{{ doc.source_type?.toUpperCase() }}</span>
                  </div>
                  <p class="dataset-row-summary">{{ doc.summary }}</p>
                  <div class="dataset-row-meta">
                    <span>{{ doc.location_unit === 'page' ? `${doc.total_pages} 页` : `${doc.total_pages} 段` }}</span>
                    <span>{{ doc.ingested_at || '未记录时间' }}</span>
                  </div>
                </div>

                <div class="dataset-row-actions">
                  <button
                    type="button"
                    class="secondary-button"
                    @click="openDocument(doc.doc_id)"
                  >
                    {{ selectedDocId === doc.doc_id && showDocumentDetailPanel ? '查看中' : '查看详情' }}
                  </button>
                  <button
                    type="button"
                    class="document-delete-button"
                    :disabled="deletingDocId === doc.doc_id"
                    @click="deleteDocument(doc)"
                  >
                    {{ deletingDocId === doc.doc_id ? '删除中...' : '删除' }}
                  </button>
                </div>
              </article>
            </section>

            <section v-if="showDocumentDetailPanel" class="library-detail panel-block">
              <header class="detail-header compact-detail-header">
                <div>
                  <p class="eyebrow">文档详情</p>
                  <h2>{{ selectedDocument?.title || '请选择文档' }}</h2>
                </div>
                <div class="detail-header-actions">
                  <span v-if="selectedDocDetail" class="count-badge">{{ selectedDocDetail.pageindex_node_count }} 个节点</span>
                  <button type="button" class="ghost-button" @click="clearSelectedDocument">收起详情</button>
                </div>
              </header>

              <div v-if="detailLoading" class="empty-state">正在加载文档详情...</div>
              <div v-else-if="!selectedDocDetail" class="empty-state">选择一份文档后可查看摘要与 PageIndex 结果。</div>
              <div v-else class="detail-layout">
                <section class="detail-sidebar panel-block">
            <div class="tab-strip">
              <button
                type="button"
                class="tab-button"
                :class="{ active: activeDetailTab === 'summary' }"
                @click="activeDetailTab = 'summary'"
              >
                摘要
              </button>
              <button
                type="button"
                class="tab-button"
                :class="{ active: activeDetailTab === 'structure' }"
                @click="activeDetailTab = 'structure'"
              >
                结构树
              </button>
              <button
                type="button"
                class="tab-button"
                :class="{ active: activeDetailTab === 'json' }"
                @click="activeDetailTab = 'json'"
              >
                原始 JSON
              </button>
            </div>

            <div v-if="activeDetailTab === 'summary'" class="summary-panel">
              <div class="meta-grid">
                <div>
                  <span class="meta-label">文档 ID</span>
                  <strong>{{ selectedDocument?.doc_id }}</strong>
                </div>
                <div>
                  <span class="meta-label">解析时间</span>
                  <strong>{{ selectedDocument?.ingested_at }}</strong>
                </div>
              </div>
              <p class="summary-text">{{ selectedDocument?.summary }}</p>
            </div>

            <div v-else-if="activeDetailTab === 'structure'" class="tree-panel">
              <PageIndexTree
                :nodes="selectedDocDetail.pageindex_structure"
                :selected-node-id="selectedNode?.node_id || ''"
                @select="selectNode"
              />
            </div>

            <pre v-else class="json-panel">{{ formattedPageIndexJson }}</pre>
          </section>

          <section class="detail-content panel-block">
            <div v-if="selectedNode" class="node-card">
              <div class="node-card-header">
                <div>
                  <p class="meta-label">当前节点</p>
                  <h3>{{ selectedNode.title }}</h3>
                </div>
                <span class="count-badge">行 {{ selectedNode.line_num || '-' }}</span>
              </div>
              <p v-if="selectedNode.summary" class="node-summary">{{ selectedNode.summary }}</p>
              <pre class="node-text">{{ selectedNode.text || '该节点未保存原始文本。' }}</pre>
            </div>
            <div v-else class="empty-state">点击左侧结构树中的节点，可查看对应摘要和原始文本。</div>

            <div class="source-panel">
              <div class="source-panel-header">
                <p class="section-title">PageIndex 输入 Markdown</p>
                <span>{{ selectedDocument?.pageindex_source_path }}</span>
              </div>
              <pre class="source-code">{{ selectedDocDetail.pageindex_source_markdown }}</pre>
            </div>
                </section>

                <section class="detail-content panel-block">
                  <div v-if="selectedNode" class="node-card">
                    <div class="node-card-header">
                      <div>
                        <p class="meta-label">当前节点</p>
                        <h3>{{ selectedNode.title }}</h3>
                      </div>
                      <span class="count-badge">行 {{ selectedNode.line_num || '-' }}</span>
                    </div>
                    <p v-if="selectedNode.summary" class="node-summary">{{ selectedNode.summary }}</p>
                    <pre class="node-text">{{ selectedNode.text || '该节点未保存原始文本。' }}</pre>
                  </div>
                  <div v-else class="empty-state">点击左侧结构树中的节点，可查看对应摘要和原始文本。</div>

                  <div class="source-panel">
                    <div class="source-panel-header">
                      <p class="section-title">PageIndex 输入 Markdown</p>
                      <span>{{ selectedDocument?.pageindex_source_path }}</span>
                    </div>
                    <pre class="source-code">{{ selectedDocDetail.pageindex_source_markdown }}</pre>
                  </div>
                </section>
              </div>
            </section>
          </section>
        </section>
      </main>
    </Transition>
  </div>
</template>