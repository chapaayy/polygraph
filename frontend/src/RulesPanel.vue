<script setup lang="ts">
import {ref,onMounted,onUnmounted} from 'vue'
type Scope={scope_id:string,name:string,scope_key:string,revision:number|null}
type Rule={name:string,normalization_version:string,matching_version:string,status_version:string}
type Config={new_days:number,completed_statuses:string[],incomplete_statuses:string[]}
type Saved={id:string,name:string,config:Config,actor:string,created_at:string}
type Inventory={current:(Rule&{revision:number,snapshot_id:string,projection_id:string,source_at:string})|null,
  versions:(Rule&{id:string,projections:number,latest:string})[],available_adapters:{id:string,rule:Rule,status_policy:string}[],saved:Saved[],active_settings:string|null,history:{id:string,before_id:string|null,after_id:string|null,actor:string,created_at:string,revision:number}[],default:Config}
type Conflict={code:string,sheet?:number,row?:number,projection?:string}
type Preview={revision:number,snapshot:string,adapter:string,token:string,blocked:boolean,counts:Record<string,number>,errors:Conflict[],
  projections:{projection:string,snapshot:string,counts:Record<string,number>,details:Conflict[]}[],local_positions:number,read_only:boolean,settings_id:string|null,active_settings:string|null,status_changes:Record<string,number>,newness:{before:number,after:number,added:number,removed:number},before:Config,after:Config}
const scopes=ref<Scope[]>([]),scope=ref(''),inventory=ref<Inventory|null>(null),adapter=ref(''),preview=ref<Preview|null>(null),busy=ref(false),error=ref('')
const target=ref(''),name=ref(''),days=ref(0),completed=ref(''),incomplete=ref(''),notice=ref('')
let abort:AbortController|null=null
const labels:Record<string,string>={unchanged:'Без изменений',labels_changed:'Изменение наблюдаемых полей',identity_changed:'Изменение идентичности',added:'Новые сопоставления',removed:'Потерянные сопоставления',merge:'Неоднозначные слияния',split:'Неоднозначные разделения'}
async function api<T>(url:string,method='GET',body?:unknown):Promise<T>{
  const r=await fetch('/api'+url,{method,signal:abort?.signal,headers:body===undefined?{}:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)})
  if(!r.ok){const v=await r.json().catch(()=>({detail:'HTTP '+r.status}));throw Error(r.status===409?'Экспорт или проверка уже выполняется.':typeof v.detail==='string'?v.detail:'Сервис недоступен')}
  return r.json() as Promise<T>
}
function start(){busy.value=true;error.value='';abort=new AbortController()}
function end(){busy.value=false;abort=null}
function fail(e:unknown){error.value=e instanceof Error?e.message:'Сервис недоступен'}
async function loadInventory(){
  if(!scope.value)return
  inventory.value=await api<Inventory>('/rules?'+new URLSearchParams({scope:scope.value}))
  adapter.value=inventory.value.available_adapters[0]?.id||''
  target.value=inventory.value.active_settings||''
  const c=inventory.value.saved.find(s=>s.id===target.value)?.config||inventory.value.default
  days.value=c.new_days;completed.value=c.completed_statuses.join('\n');incomplete.value=c.incomplete_statuses.join('\n')
}
async function init(){
  start()
  try{scopes.value=await api<Scope[]>('/production/scopes');scope.value=scopes.value.find(s=>s.revision!==null)?.scope_id||scopes.value[0]?.scope_id||'';await loadInventory()}catch(e){fail(e)}finally{end()}
}
async function changeScope(){start();preview.value=null;inventory.value=null;try{await loadInventory()}catch(e){fail(e)}finally{end()}}
async function dryRun(){
  if(!scope.value||!adapter.value||busy.value)return
  start();preview.value=null
  try{preview.value=await api<Preview>('/rules/preview','POST',{scope:scope.value,adapter:adapter.value,settings_id:target.value||null})}catch(e){fail(e)}finally{end()}
}
async function saveVersion(){
  if(!name.value.trim()||busy.value)return
  start();preview.value=null;notice.value=''
  try{
    const split=(s:string)=>s.split('\n').map(x=>x.trim()).filter(Boolean)
    const result=await api<{id:string,reused:boolean}>('/rules/versions','POST',{scope:scope.value,name:name.value.trim(),config:{new_days:days.value,completed_statuses:split(completed.value),incomplete_statuses:split(incomplete.value)}})
    await loadInventory();target.value=result.id;notice.value=result.reused?'Такая версия уже сохранена':'Версия сохранена. Проверьте последствия перед применением.'
  }catch(e){fail(e)}finally{end()}
}
async function applyVersion(){
  if(!preview.value||preview.value.blocked||busy.value)return
  const p=preview.value
  start();notice.value=''
  try{
    const result=await api<{revision:number,unchanged:boolean}>('/rules/apply','POST',{scope:scope.value,adapter:adapter.value,settings_id:p.settings_id,token:p.token})
    await loadInventory();preview.value=null;notice.value=result.unchanged?'Эта версия уже действует':'Правила применены. Ревизия '+result.revision
  }catch(e){preview.value=null;fail(e)}finally{end()}
}
function versionName(id:string|null){return inventory.value?.saved.find(s=>s.id===id)?.name||'Исходные правила'}
onMounted(init)
onUnmounted(()=>abort?.abort())
</script>
<template>
  <section class="rules">
    <h1>Правила обработки</h1>
    <p class="muted">Предварительные правила. Исчезновение из выгрузки не означает выполнение. Проверка читает принятые исходные данные, ничего не изменяя.</p>
    <div class="toolbar"><label>Источник <select v-model="scope" aria-label="Источник правил" :disabled="busy" @change="changeScope"><option value="" disabled>Выберите источник</option><option v-for="s in scopes" :key="s.scope_id" :value="s.scope_id">{{s.name}} — {{s.scope_key}}</option></select></label><button :disabled="busy||!scope" @click="changeScope">Обновить</button></div>
    <p v-if="error" class="err" role="alert">{{error}}</p><p v-if="busy" role="status">Проверка данных… <button @click="abort?.abort()">Отменить запрос</button></p>
    <p v-if="inventory&&!inventory.current">Для источника ещё нет принятой выгрузки.</p>
    <template v-if="inventory?.current">
      <h2>Текущая версия</h2>
      <dl><dt>Правило</dt><dd>{{inventory.current.name}}</dd><dt>Нормализация</dt><dd>{{inventory.current.normalization_version}}</dd><dt>Сопоставление</dt><dd>{{inventory.current.matching_version}}</dd><dt>Статус</dt><dd>{{inventory.current.status_version}}</dd><dt>Ревизия источника</dt><dd>{{inventory.current.revision}}</dd><dt>Снимок</dt><dd>{{inventory.current.snapshot_id}}</dd><dt>Проекция</dt><dd>{{inventory.current.projection_id}}</dd></dl>
      <h2>Сохранённые версии</h2>
      <div class="table-wrap"><table><thead><tr><th>Правило</th><th>Нормализация</th><th>Сопоставление</th><th>Статус</th><th>Проекций</th></tr></thead><tbody><tr v-for="r in inventory.versions" :key="r.id"><td>{{r.name}}</td><td>{{r.normalization_version}}</td><td>{{r.matching_version}}</td><td>{{r.status_version}}</td><td>{{r.projections}}</td></tr></tbody></table></div>
      <h2>Новая версия настроек</h2>
      <fieldset :disabled="busy"><div class="toolbar"><label>Название <input v-model="name" aria-label="Название версии" maxlength="100"></label><label>Период новизны (дней) <input v-model.number="days" aria-label="Период новизны" type="number" min="0" max="30"></label></div>
      <p class="muted">0 — текущий принятый снимок. 1–30 — календарные дни до даты текущей выгрузки включительно. Указывайте только подтверждённые ручные статусы, каждый с новой строки. Пустой список оставляет выполнение неизвестным.</p>
      <div class="toolbar"><label>Выполнено <textarea v-model="completed" aria-label="Выполненные статусы" rows="3"></textarea></label><label>Невыполнено <textarea v-model="incomplete" aria-label="Невыполненные статусы" rows="3"></textarea></label></div>
      <button @click="saveVersion" :disabled="!name.trim()">Сохранить версию</button></fieldset>
      <p v-if="notice" role="status">{{notice}}</p>
      <h2>Проверка повторной обработки</h2>
      <p>Действует: {{versionName(inventory.active_settings)}}</p>
      <label>Целевая версия <select v-model="target" aria-label="Целевая версия" :disabled="busy" @change="preview=null"><option value="">Исходные правила</option><option v-for="s in inventory.saved" :key="s.id" :value="s.id">{{s.name}}</option></select></label>
      <div class="toolbar"><select v-model="adapter" aria-label="Версия адаптера" :disabled="busy" @change="preview=null"><option v-for="a in inventory.available_adapters" :key="a.id" :value="a.id">{{a.id}} · {{a.status_policy}}</option></select><button class="primary" :disabled="busy||!adapter" @click="dryRun">Проверить без применения</button></div>
      <p class="muted">Проверяются также прежние снимки, которые продолжают использоваться после частичной выгрузки. Для возврата выберите предыдущую версию и выполните новый предпросмотр. Исходные данные и ручные изменения сохраняются.</p>
      <div v-if="preview" class="result"><p role="status"><strong>{{preview.blocked?'Обнаружены блокирующие конфликты':'Проверка завершена, конфликтов идентичности нет'}}</strong></p><p>Ревизия {{preview.revision}} · {{preview.projections.length}} проекций · {{preview.local_positions}} позиций. Данные не изменены.</p>
        <p>Период новизны: {{preview.before.new_days}} → {{preview.after.new_days}} дней. Новые позиции: {{preview.newness.before}} → {{preview.newness.after}} (+{{preview.newness.added}}, −{{preview.newness.removed}}).</p>
        <dl v-if="Object.keys(preview.status_changes).length"><template v-for="(n,k) in preview.status_changes" :key="k"><dt>{{k}}</dt><dd>{{n}}</dd></template></dl>
        <button class="primary" :disabled="busy||preview.blocked" @click="applyVersion">Применить проверенную версию</button>
        <dl><template v-for="(n,k) in preview.counts" :key="k"><dt>{{labels[String(k)]||k}}</dt><dd>{{n}}</dd></template></dl>
        <details v-for="p in preview.projections" :key="p.projection"><summary>Снимок {{p.snapshot.slice(0,8)}} · проекция {{p.projection.slice(0,8)}}</summary><dl><template v-for="(n,k) in p.counts" :key="k"><dt>{{labels[String(k)]||k}}</dt><dd>{{n}}</dd></template></dl><p v-for="(d,i) in p.details" :key="i">{{labels[d.code]||d.code}} · лист {{d.sheet}}, строка {{d.row}}</p></details>
        <p v-for="(e,i) in preview.errors" :key="i" class="err">{{e.code}} · лист {{e.sheet}}, строка {{e.row}}</p>
      </div>
      <h2>История применения</h2><div class="table-wrap"><table><thead><tr><th>Время</th><th>Автор</th><th>Было</th><th>Стало</th><th>Ревизия</th></tr></thead><tbody><tr v-for="h in inventory.history" :key="h.id"><td>{{new Date(h.created_at).toLocaleString('ru-RU')}}</td><td>{{h.actor}}</td><td>{{versionName(h.before_id)}}</td><td>{{versionName(h.after_id)}}</td><td>{{h.revision}}</td></tr></tbody></table></div>
    </template>
  </section>
</template>
<style scoped>
.rules{max-width:1100px}.toolbar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:8px 0}.toolbar select{max-width:min(420px,90vw)}dl{display:grid;grid-template-columns:minmax(135px,240px) minmax(0,1fr);gap:5px 12px;background:var(--panel);border:1px solid var(--border);padding:10px;font-size:13px}dt{font-weight:600}dd{margin:0;overflow-wrap:anywhere}.table-wrap{overflow:auto}table{border-collapse:collapse;background:var(--panel);width:100%;font-size:13px}td,th{padding:7px;text-align:left;border-bottom:1px solid var(--border-subtle)}th{background:var(--panel-alt)}.result{border:1px solid var(--border);background:var(--panel);padding:10px}details{margin:8px 0}

dl,.result,.table-wrap{border-radius:var(--radius)}.table-wrap{border:1px solid var(--border)}
</style>
