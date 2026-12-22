<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import {
  Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import { toast } from '@/components/ui/toast'
import {
  applyPreset, createAiModel, createPreset, deleteAiModel, deletePreset,
  fetchProviderModels, getRateSettings, listAiModels, listPresets,
  reorderAiModels, resetBuiltinPresets, updateAiModel, updatePreset,
  updateRateSettings,
  type AiModel, type RatePreset, type RateSettings,
} from '@/api/aiRate'

const settings = ref<RateSettings | null>(null)
const presets = ref<RatePreset[]>([])
const models = ref<AiModel[]>([])
const selectedPresetId = ref<string>('')
const editingPreset = ref<RatePreset | null>(null)
const editingModel = ref<Record<string, any> | null>(null)
const fetchedModels = ref<string[]>([])
const busy = ref(false)

const rateFields = [
  { key: 'rpm', label: 'RPM（每分钟请求，0=不限）' },
  { key: 'tpm', label: 'TPM（每分钟输入 token，0=不限）' },
  { key: 'concurrency', label: '全局并发' },
  { key: 'max_images', label: '单次最多图片数' },
  { key: 'daily_limit', label: '每日请求上限（0=不限）' },
  { key: 'retry_base_delay', label: '重试退避基数（秒）' },
] as const

async function load() {
  try {
    settings.value = await getRateSettings()
    presets.value = await listPresets()
    models.value = await listAiModels()
  } catch (e: any) {
    toast({ title: '加载限速设置失败', description: e.message, variant: 'destructive' })
  }
}
onMounted(load)

async function run(action: () => Promise<void>, okMsg: string) {
  busy.value = true
  try {
    await action()
    toast({ title: okMsg })
    await load()
  } catch (e: any) {
    toast({ title: '操作失败', description: e.message, variant: 'destructive' })
  } finally {
    busy.value = false
  }
}

const saveSettings = () => run(async () => {
  if (settings.value) await updateRateSettings(settings.value)
}, '限速参数已保存')

const applySelectedPreset = () => run(async () => {
  if (selectedPresetId.value) await applyPreset(Number(selectedPresetId.value))
}, '预设已应用')

function editPreset(preset: RatePreset) {
  editingPreset.value = { ...preset }
}
const savePreset = () => run(async () => {
  if (!editingPreset.value) return
  const { id, is_builtin, ...data } = editingPreset.value
  if (id > 0) await updatePreset(id, data)
  else await createPreset(data)
  editingPreset.value = null
}, '预设已保存')

function newPreset() {
  editingPreset.value = {
    id: -1, name: '', rpm: 0, tpm: 0, concurrency: 1,
    max_images: 10, retry_base_delay: 5, daily_limit: 0, is_builtin: false,
  }
}

function newModel() {
  editingModel.value = {
    id: -1, name: '', base_url: '', api_key: '', model: '',
    preset_id: null, enabled: true,
  }
  fetchedModels.value = []
}
function editModel(model: AiModel) {
  editingModel.value = { ...model, api_key: '' }
  fetchedModels.value = []
}
const saveModel = () => run(async () => {
  if (!editingModel.value) return
  const { id, ...data } = editingModel.value
  if (id > 0) await updateAiModel(id, data)
  else await createAiModel(data)
  editingModel.value = null
}, '模型已保存')

const fetchModels = () => run(async () => {
  if (!editingModel.value) return
  fetchedModels.value = await fetchProviderModels(
    editingModel.value.base_url, editingModel.value.api_key || '',
  )
}, '已获取模型列表')

async function moveModel(index: number, delta: number) {
  const next = index + delta
  if (next < 0 || next >= models.value.length) return
  const ids = models.value.map((m) => m.id)
  const current = ids[index]!
  ids[index] = ids[next]!
  ids[next] = current
  await run(async () => { await reorderAiModels(ids) }, '顺序已更新')
}
</script>

<template>
  <Card class="mt-4">
    <CardHeader>
      <CardTitle>AI 全局限速与多模型</CardTitle>
      <CardDescription>
        所有任务共享限额；多模型按优先级调用，限额/503 自动切换。
        未配置模型时使用上方 .env 单模型。今日已调用 {{ settings?.today_count ?? 0 }} 次（env 模型）。
      </CardDescription>
    </CardHeader>
    <CardContent v-if="settings" class="space-y-6">
      <section class="space-y-3">
        <div class="flex flex-wrap items-end gap-2">
          <div class="grid gap-1">
            <Label>平台预设（一键适配）</Label>
            <select v-model="selectedPresetId" class="h-9 rounded-md border px-2 text-sm">
              <option value="">选择预设</option>
              <option v-for="p in presets" :key="p.id" :value="String(p.id)">
                {{ p.name }}{{ p.is_builtin ? '（内置）' : '' }}
              </option>
            </select>
          </div>
          <Button variant="outline" :disabled="busy || !selectedPresetId" @click="applySelectedPreset">应用预设</Button>
          <Button variant="outline" :disabled="busy" @click="newPreset">新增预设</Button>
          <Button variant="outline" :disabled="busy"
            @click="run(async () => { await resetBuiltinPresets() }, '内置预设已恢复默认')">
            恢复内置默认
          </Button>
        </div>
        <div v-for="p in presets" :key="p.id"
          class="flex flex-wrap items-center gap-2 rounded border px-3 py-2 text-sm">
          <span class="font-medium">{{ p.name }}{{ p.is_builtin ? '（内置）' : '' }}</span>
          <span class="text-gray-500">
            RPM {{ p.rpm || '不限' }} · TPM {{ p.tpm || '不限' }} · 并发 {{ p.concurrency }}
            · 图片 {{ p.max_images }} · 日上限 {{ p.daily_limit || '不限' }}
          </span>
          <span class="ml-auto flex gap-2">
            <button class="text-blue-600" :disabled="busy"
              @click="run(async () => { await applyPreset(p.id) }, '预设已应用')">应用</button>
            <button class="text-blue-600" @click="editPreset(p)">编辑</button>
            <button v-if="!p.is_builtin" class="text-red-600"
              @click="run(async () => { await deletePreset(p.id) }, '预设已删除')">删除</button>
          </span>
        </div>

        <Dialog :open="!!editingPreset"
          @update:open="(open: boolean) => { if (!open) editingPreset = null }">
          <DialogContent v-if="editingPreset" class="sm:max-w-[560px] max-h-[85vh] overflow-y-auto">
            <DialogHeader>
              <DialogTitle>{{ editingPreset.id > 0 ? '编辑预设' : '新增预设' }}</DialogTitle>
            </DialogHeader>
            <div class="grid gap-3 md:grid-cols-2">
              <div class="grid gap-1 md:col-span-2">
                <Label>预设名称</Label><Input v-model="editingPreset.name" />
              </div>
              <div v-for="f in rateFields" :key="f.key" class="grid gap-1">
                <Label>{{ f.label }}</Label>
                <Input v-model.number="(editingPreset as any)[f.key]" type="number" />
              </div>
            </div>
            <DialogFooter>
              <Button variant="outline" @click="editingPreset = null">取消</Button>
              <Button :disabled="busy" @click="savePreset">保存预设</Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      </section>

      <section class="space-y-3">
        <h3 class="font-semibold">当前生效参数</h3>
        <div class="grid gap-3 md:grid-cols-3">
          <div v-for="f in rateFields" :key="f.key" class="grid gap-1">
            <Label>{{ f.label }}</Label>
            <Input v-model.number="(settings as any)[f.key]" type="number" />
          </div>
          <div class="grid gap-1">
            <Label>排队超时（秒）</Label>
            <Input v-model.number="settings.queue_timeout_seconds" type="number" />
          </div>
          <div class="flex items-center justify-between rounded border px-3 py-2 md:col-span-2">
            <div>
              <Label class="block">多模型全不可用时回退到 .env 默认模型</Label>
              <span class="text-xs text-gray-500">关闭时仅使用下方已启用的多模型；开启后全部限流或冷却时兜底调用 .env 模型</span>
            </div>
            <Switch
              :checked="Boolean(settings.fallback_to_env)"
              @update:checked="(v: boolean) => { if (settings) settings.fallback_to_env = v }"
            />
          </div>
        </div>
        <Button :disabled="busy" @click="saveSettings">保存限速参数</Button>
      </section>

      <section class="space-y-3">
        <div class="flex items-center justify-between">
          <h3 class="font-semibold">模型列表（按优先级从上到下）</h3>
          <Button variant="outline" :disabled="busy" @click="newModel">新增模型</Button>
        </div>
        <p v-if="!models.length" class="text-sm text-gray-500">
          未配置多模型，当前使用 .env 单模型。
        </p>
        <div v-for="(model, index) in models" :key="model.id"
          class="flex flex-wrap items-center gap-2 rounded border px-3 py-2 text-sm">
          <span class="font-medium">{{ index + 1 }}. {{ model.name }}</span>
          <span class="text-gray-500">{{ model.model }}</span>
          <span class="text-gray-500">今日 {{ model.today_count ?? 0 }} 次</span>
          <span v-if="model.cooldown_until * 1000 > Date.now()" class="text-amber-600">冷却中</span>
          <Switch :checked="model.enabled"
            @update:checked="(v: boolean) => run(async () => { await updateAiModel(model.id, { enabled: v }) }, '已更新')" />
          <button class="text-blue-600" @click="moveModel(index, -1)">上移</button>
          <button class="text-blue-600" @click="moveModel(index, 1)">下移</button>
          <button class="text-blue-600" @click="editModel(model)">编辑</button>
          <button class="text-red-600"
            @click="run(async () => { await deleteAiModel(model.id) }, '模型已删除')">删除</button>
        </div>

        <div v-if="editingModel" class="grid gap-3 rounded border p-3 md:grid-cols-2">
          <div class="grid gap-1"><Label>名称</Label><Input v-model="editingModel.name" /></div>
          <div class="grid gap-1">
            <Label>绑定限速预设</Label>
            <select v-model="editingModel.preset_id" class="h-9 rounded-md border px-2 text-sm">
              <option :value="null">使用全局参数</option>
              <option v-for="p in presets" :key="p.id" :value="p.id">{{ p.name }}</option>
            </select>
          </div>
          <div class="grid gap-1">
            <Label>Base URL</Label>
            <Input v-model="editingModel.base_url" placeholder="https://open.bigmodel.cn/api/paas/v4" />
          </div>
          <div class="grid gap-1">
            <Label>API Key{{ editingModel.id > 0 ? '（留空不修改）' : '' }}</Label>
            <Input v-model="editingModel.api_key" type="password" />
          </div>
          <div class="grid gap-1">
            <Label>模型 ID</Label>
            <div class="flex gap-2">
              <Input v-model="editingModel.model" placeholder="glm-4.6v-flash" list="fetched-models" />
              <Button variant="outline" :disabled="busy" @click="fetchModels">获取模型</Button>
            </div>
            <datalist id="fetched-models">
              <option v-for="m in fetchedModels" :key="m" :value="m" />
            </datalist>
            <select v-if="fetchedModels.length" v-model="editingModel.model"
              class="h-9 rounded-md border px-2 text-sm">
              <option v-for="m in fetchedModels" :key="m" :value="m">{{ m }}</option>
            </select>
          </div>
          <div class="flex items-end gap-2">
            <Button :disabled="busy" @click="saveModel">保存模型</Button>
            <Button variant="outline" @click="editingModel = null">取消</Button>
          </div>
        </div>
      </section>
    </CardContent>
    <CardContent v-else class="py-8 text-sm text-gray-500">加载中…</CardContent>
  </Card>
</template>
