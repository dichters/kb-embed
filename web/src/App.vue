<script setup>
import { onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'

const token = ref(localStorage.getItem('kb_token') || '')
const showToken = ref(false)
const tokenInput = ref(token.value)

const tab = ref('libraries')
const libraries = ref([])
const trash = ref([])
const error = ref('')
const notice = ref('')

const selectedId = ref(null)
const detail = ref(null)
const editName = ref('')
const editSummary = ref('')
const editDocVersion = ref('')
const saving = ref(false)

const importForm = reactive({
  mode: 'file',
  file: null,
  url: '',
  name: '',
  summary: '',
  doc_version: '',
  keep_source: false,
})
const importing = ref(false)

const queryText = ref('')
const topk = ref(5)
const queryResults = ref([])
const queryEnvelope = ref(null)
const querying = ref(false)

let timer = null

const STATUS_LABELS = {
  building: '构建中',
  pending_summary: '等待摘要',
  ready: '就绪',
  failed: '失败',
}

function statusLabel(status) {
  return STATUS_LABELS[status] || status
}

function setNotice(message) {
  notice.value = message
  window.setTimeout(() => {
    if (notice.value === message) notice.value = ''
  }, 4500)
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) }
  if (token.value) headers['X-KB-Token'] = token.value
  let body = options.body
  if (body && !(body instanceof FormData) && typeof body !== 'string') {
    body = JSON.stringify(body)
    headers['Content-Type'] = 'application/json'
  }
  const resp = await fetch(path, { ...options, headers, body })
  let data = null
  try {
    data = await resp.json()
  } catch {
    data = null
  }
  if (resp.status === 401) {
    showToken.value = true
    throw new Error('需要访问令牌')
  }
  if (!resp.ok) {
    throw new Error((data && data.error && data.error.message) || (data && data.detail) || `请求失败 (${resp.status})`)
  }
  return data
}

function saveToken() {
  token.value = tokenInput.value.trim()
  localStorage.setItem('kb_token', token.value)
  showToken.value = false
  refreshLibraries()
}

async function refreshLibraries(silent = false) {
  try {
    libraries.value = await api('/api/kbs')
    if (!silent) error.value = ''
  } catch (e) {
    if (!silent) error.value = e.message
  }
}

async function refreshTrash() {
  try {
    trash.value = await api('/api/trash')
    error.value = ''
  } catch (e) {
    error.value = e.message
  }
}

async function openKb(id) {
  selectedId.value = id
  queryResults.value = []
  queryEnvelope.value = null
  try {
    const d = await api(`/api/kbs/${encodeURIComponent(id)}`)
    detail.value = d
    editName.value = d.name
    editSummary.value = d.summary
    editDocVersion.value = d.doc_version || ''
  } catch (e) {
    detail.value = null
    error.value = e.message
  }
}

async function submitImport() {
  error.value = ''
  if (!importForm.name.trim()) {
    error.value = '请填写知识库名称（name 必填）'
    return
  }
  const fd = new FormData()
  fd.append('name', importForm.name)
  fd.append('summary', importForm.summary ?? '')
  fd.append('doc_version', (importForm.doc_version || '').trim())
  fd.append('keep_source', String(importForm.keep_source))
  if (importForm.mode === 'url') {
    if (!importForm.url.trim()) {
      error.value = '请填写可下载的 URL'
      return
    }
    fd.append('url', importForm.url.trim())
  } else {
    if (!importForm.file) {
      error.value = '请选择要上传的文件'
      return
    }
    fd.append('file', importForm.file)
  }
  importing.value = true
  try {
    const res = await api('/api/kbs/import', { method: 'POST', body: fd })
    setNotice(res.duplicate ? `文档已存在，未重建：${res.kb_id}` : `已提交建库：${res.kb_id}`)
    importForm.name = ''
    importForm.summary = ''
    importForm.doc_version = ''
    importForm.url = ''
    importForm.file = null
    importForm.keep_source = false
    tab.value = 'libraries'
    await refreshLibraries()
    await openKb(res.kb_id)
  } catch (e) {
    error.value = e.message
  } finally {
    importing.value = false
  }
}

async function saveMetadata() {
  if (!selectedId.value) return
  saving.value = true
  error.value = ''
  try {
    detail.value = await api(`/api/kbs/${encodeURIComponent(selectedId.value)}`, {
      method: 'PATCH',
      body: {
        name: editName.value,
        summary: editSummary.value,
        doc_version: editDocVersion.value,
      },
    })
    setNotice('已保存')
    await refreshLibraries(true)
  } catch (e) {
    error.value = e.message
  } finally {
    saving.value = false
  }
}

async function deleteKb(id, name) {
  if (!window.confirm(`确定把「${name || id}」移入回收站吗？`)) return
  error.value = ''
  try {
    await api(`/api/kbs/${encodeURIComponent(id)}`, { method: 'DELETE' })
    if (selectedId.value === id) {
      selectedId.value = null
      detail.value = null
    }
    setNotice('已移入回收站')
    await refreshLibraries()
  } catch (e) {
    error.value = e.message
  }
}

async function restoreKb(id, name) {
  if (!window.confirm(`恢复「${name || id}」？`)) return
  error.value = ''
  try {
    await api(`/api/trash/${encodeURIComponent(id)}/restore`, { method: 'POST' })
    setNotice('已恢复')
    await refreshTrash()
    await refreshLibraries()
  } catch (e) {
    error.value = e.message
  }
}

async function purgeKb(id, name) {
  if (!window.confirm(`彻底删除「${name || id}」？该操作不可恢复。`)) return
  error.value = ''
  try {
    await api(`/api/trash/${encodeURIComponent(id)}`, { method: 'DELETE' })
    setNotice('已彻底删除')
    await refreshTrash()
  } catch (e) {
    error.value = e.message
  }
}

async function runQuery() {
  if (!selectedId.value) return
  if (!queryText.value.trim()) {
    error.value = '请输入检索内容'
    return
  }
  querying.value = true
  error.value = ''
  try {
    const res = await api('/api/query', {
      method: 'POST',
      body: { kb_id: selectedId.value, query: queryText.value.trim(), topk: Number(topk.value) || 5 },
    })
    queryEnvelope.value = res
    queryResults.value = res.results || []
  } catch (e) {
    queryResults.value = []
    queryEnvelope.value = null
    error.value = e.message
  } finally {
    querying.value = false
  }
}

watch(tab, (value) => {
  error.value = ''
  if (value === 'libraries') refreshLibraries()
  if (value === 'trash') refreshTrash()
})

onMounted(() => {
  refreshLibraries()
  timer = window.setInterval(() => {
    if (tab.value === 'libraries') refreshLibraries(true)
    if (tab.value === 'trash') refreshTrash()
  }, 4000)
})

onBeforeUnmount(() => {
  if (timer) window.clearInterval(timer)
})
</script>

<template>
  <div class="app">
    <header class="header">
      <div>
        <h1>本地知识库</h1>
        <div class="subtitle">LanceDB 混合检索 · 两步 find / query · 本地嵌入式服务</div>
      </div>
      <div class="tabs">
        <button class="tab-btn" :class="{ active: tab === 'libraries' }" @click="tab = 'libraries'">知识库</button>
        <button class="tab-btn" :class="{ active: tab === 'import' }" @click="tab = 'import'">新建库</button>
        <button class="tab-btn" :class="{ active: tab === 'trash' }" @click="tab = 'trash'">回收站</button>
        <button class="link-btn" @click="showToken = !showToken">令牌</button>
      </div>
    </header>

    <div v-if="showToken" class="card">
      <div class="form-row">
        <label>访问令牌（Web 认证开启时需要；保存在浏览器 localStorage）</label>
        <input v-model="tokenInput" type="password" placeholder="X-KB-Token" @keyup.enter="saveToken" />
      </div>
      <button class="btn primary" @click="saveToken">保存令牌</button>
      <button class="btn" style="margin-left: 8px" @click="showToken = false">取消</button>
    </div>

    <div v-if="error" class="alert error">{{ error }}</div>
    <div v-if="notice" class="alert notice">{{ notice }}</div>

    <template v-if="tab === 'libraries'">
      <div class="card">
        <div class="toolbar">
          <div class="left">
            <strong>知识库列表</strong>
            <button class="btn small" @click="refreshLibraries()">刷新</button>
          </div>
          <button class="btn primary" @click="tab = 'import'">+ 新建知识库</button>
        </div>
        <div v-if="!libraries.length" class="empty">暂无知识库。点击右上角「新建知识库」导入文档。</div>
        <table v-else>
          <thead>
            <tr>
              <th>状态</th>
              <th>名称</th>
              <th>摘要</th>
              <th>ID</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="item in libraries"
              :key="item.kb_id"
              class="clickable-row"
              :class="{ selected: selectedId === item.kb_id }"
              @click="openKb(item.kb_id)"
            >
              <td><span class="badge" :class="item.status">{{ statusLabel(item.status) }}</span></td>
              <td>{{ item.name }}</td>
              <td class="summary-cell">{{ item.summary || '（空）' }}</td>
              <td class="mono">{{ item.kb_id }}</td>
              <td @click.stop>
                <button class="link-btn" @click="openKb(item.kb_id)">查看</button>
                <button class="link-btn" @click="deleteKb(item.kb_id, item.name)">删除</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="detail" class="card">
        <div class="toolbar">
          <div class="left">
            <h2 style="margin: 0">知识库详情</h2>
          </div>
          <button class="btn small" @click="selectedId = null; detail = null">关闭</button>
        </div>

        <div v-if="detail.error" class="alert error">
          构建失败原因：{{ detail.error }}
        </div>

        <div class="kv">
          <div class="k">kb_id</div><div class="v mono">{{ detail.kb_id }}</div>
          <div class="k">状态</div>
          <div class="v"><span class="badge" :class="detail.status">{{ statusLabel(detail.status) }}</span></div>
          <div class="k">来源</div>
          <div class="v">{{ detail.source_name || detail.source_ref }} <span class="muted">（{{ detail.source_type }} / {{ detail.file_type }}）</span></div>
          <div class="k">文档版本</div><div class="v">{{ detail.doc_version || '—' }}</div>
          <div class="k">导入时间</div><div class="v">{{ detail.imported_at || detail.created_at }}</div>
          <div class="k">最近更新</div><div class="v">{{ detail.kb_updated_at || detail.updated_at }}</div>
          <div class="k">块数</div><div class="v">{{ detail.chunk_count ?? '—' }}</div>
          <div class="k">创建时间</div><div class="v">{{ detail.created_at }}</div>
          <div class="k">完成时间</div><div class="v">{{ detail.completed_at || '—' }}</div>
        </div>

        <div class="grid-2">
          <div class="form-row">
            <label>名称（name）</label>
            <input v-model="editName" type="text" />
          </div>
          <div class="form-row">
            <label>创建状态</label>
            <input :value="statusLabel(detail.status)" type="text" disabled />
          </div>
        </div>
        <div class="form-row">
          <label>摘要（summary）—— 为空时库不计为完成（pending_summary），补上后变 ready</label>
          <textarea v-model="editSummary" class="summary-edit"></textarea>
        </div>
        <div class="form-row">
          <label>文档版本（doc_version，可空；最多 200 字符）</label>
          <input v-model="editDocVersion" type="text" />
        </div>
        <button class="btn primary" :disabled="saving" @click="saveMetadata">{{ saving ? '保存中…' : '保存修改' }}</button>
        <button class="btn danger" style="margin-left: 8px" @click="deleteKb(detail.kb_id, detail.name)">删除（移入回收站）</button>

        <hr style="border: 0; border-top: 1px solid var(--border); margin: 18px 0" />

        <h2>检索测试</h2>
        <div class="toolbar">
          <div class="left" style="flex: 1">
            <input
              v-model="queryText"
              type="text"
              placeholder="输入 query 内容"
              style="flex: 1; min-width: 240px; padding: 7px 9px; border: 1px solid var(--border); border-radius: 6px"
              @keyup.enter="runQuery"
            />
          </div>
          <div class="left">
            <label class="inline-check">topk <input v-model.number="topk" type="number" min="1" max="50" style="width: 64px" /></label>
            <button class="btn primary" :disabled="querying || detail.status !== 'ready'" @click="runQuery">
              {{ querying ? '检索中…' : '查询' }}
            </button>
          </div>
        </div>
        <div v-if="detail.status !== 'ready'" class="hint">知识库状态不是 ready，暂不可检索。</div>
        <div v-if="queryEnvelope" class="result-meta" style="margin-bottom: 8px">
          <span>confidence:</span>
          <span class="badge" :class="queryEnvelope.confidence">{{ queryEnvelope.confidence }}</span>
          <span v-if="queryEnvelope.kb_meta">
            来源 {{ queryEnvelope.kb_meta.source_doc || '—' }} ·
            版本 {{ queryEnvelope.kb_meta.doc_version || '—' }}
          </span>
        </div>
        <div v-if="queryEnvelope && queryEnvelope.confidence === 'none'" class="hint">
          未找到高置信内容{{ queryEnvelope.reason ? `：${queryEnvelope.reason}` : '' }}
        </div>
        <div v-if="queryResults.length">
          <div v-for="(item, idx) in queryResults" :key="idx" class="result-item">
            <div class="result-meta">
              <span>#{{ idx + 1 }}</span>
              <span>chunk_index={{ item.chunk_index }}</span>
              <span>score={{ Number(item.score).toFixed(4) }}</span>
              <span>vector_similarity={{ Number(item.vector_similarity ?? 0).toFixed(4) }}</span>
            </div>
            <div class="result-text">{{ item.text }}</div>
          </div>
        </div>
        <div v-else-if="queryText && !querying && detail.status === 'ready'" class="empty">暂无结果（或尚未查询）</div>
      </div>
    </template>

    <template v-if="tab === 'import'">
      <div class="card">
        <h2>新建知识库（异步建库）</h2>
        <div class="form-row">
          <label>来源</label>
          <div class="left" style="display: flex; gap: 16px">
            <label class="inline-check"><input v-model="importForm.mode" type="radio" value="file" /> 上传文件</label>
            <label class="inline-check"><input v-model="importForm.mode" type="radio" value="url" /> URL</label>
          </div>
        </div>
        <div v-if="importForm.mode === 'file'" class="form-row">
          <label>文件（PDF / HTML / Markdown / TXT）</label>
          <input type="file" @change="importForm.file = $event.target.files[0] || null" />
        </div>
        <div v-else class="form-row">
          <label>可下载的 URL（http/https）</label>
          <input v-model="importForm.url" type="text" placeholder="https://example.com/manual.pdf" />
        </div>
        <div class="grid-2">
          <div class="form-row">
            <label>名称（name，必填）</label>
            <input v-model="importForm.name" type="text" />
          </div>
          <div class="form-row">
            <label>选项</label>
            <label class="inline-check">
              <input v-model="importForm.keep_source" type="checkbox" /> 保存原始文件（keep_source）
            </label>
          </div>
        </div>
        <div class="form-row">
          <label>摘要（summary，字段必填；可先空着，之后在详情里补）</label>
          <textarea v-model="importForm.summary"></textarea>
        </div>
        <div class="form-row">
          <label>文档版本（doc_version，可选；最多 200 字符）</label>
          <input v-model="importForm.doc_version" type="text" />
        </div>
        <button class="btn primary" :disabled="importing" @click="submitImport">
          {{ importing ? '提交中…' : '提交建库' }}
        </button>
        <button class="btn" style="margin-left: 8px" @click="tab = 'libraries'">返回列表</button>
      </div>
    </template>

    <template v-if="tab === 'trash'">
      <div class="card">
        <div class="toolbar">
          <div class="left">
            <strong>回收站</strong>
            <button class="btn small" @click="refreshTrash">刷新</button>
          </div>
        </div>
        <div v-if="!trash.length" class="empty">回收站为空。</div>
        <table v-else>
          <thead>
            <tr>
              <th>状态</th>
              <th>名称</th>
              <th>摘要</th>
              <th>ID</th>
              <th>删除时间</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in trash" :key="item.kb_id">
              <td><span class="badge" :class="item.status">{{ statusLabel(item.status) }}</span></td>
              <td>{{ item.name }}</td>
              <td class="summary-cell">{{ item.summary || '（空）' }}</td>
              <td class="mono">{{ item.kb_id }}</td>
              <td class="muted">{{ item.trashed_at }}</td>
              <td>
                <button class="link-btn" @click="restoreKb(item.kb_id, item.name)">恢复</button>
                <button class="link-btn" style="color: var(--danger)" @click="purgeKb(item.kb_id, item.name)">彻底删除</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </div>
</template>
