<script setup lang="ts">
import {ref,computed,onMounted,onUnmounted,watch} from 'vue'
type Column={key:string,label:string,width:number,format:string}
type Config={unit:string,filters:Record<string,string>,categories:string[],selected:string[]|null,columns:Column[],sorts:{key:string,direction:string}[],groups:string[],current_view:boolean}
type Preset={id:string,name:string,config:Config,builtin?:boolean,shared?:boolean,actor?:string,revision?:number}
type Options={columns:Record<string,string>,categories:Record<string,string>,policy:string,presets:Preset[]}
type Cell={kind:string,value?:string|boolean,expression?:string,cached?:Cell}
type Preview={total:number,token:string,policy:string,current:{revision?:number,source_at?:string},rows:{id:string,cells:Record<string,Cell>}[],warning:string}
const props=defineProps<{scope:string,isAdmin:boolean,mode:'view'|'selected'|'custom',viewFilters:Record<string,string>,viewColumns:{key:string,label:string,width:number}[],selected:string[]}>()
const emit=defineEmits<{close:[]}>()
const dialog=ref<HTMLDialogElement|null>(null),opts=ref<Options|null>(null),cfg=ref<Config|null>(null),preview=ref<Preview|null>(null)
const busy=ref(false),error=ref(''),notice=ref(''),presetName=ref(''),shared=ref(false),presetId=ref(''),presetRevision=ref(0)
let request:AbortController|null=null
const filters=[['search','Номер, заявка, клиент'],['manager','Менеджер'],['client','Контрагент'],['operation','Операция'],['status','Статус операции']]
const ranges=[['new_from','Новые с'],['new_to','Новые по'],['plan_from','Ручной план с'],['plan_to','Ручной план по'],['deadline_from','Срок 1С с'],['deadline_to','Срок 1С по']]
const days=[['all','Все'],['today','Сегодня'],['tomorrow','Завтра'],['overdue','Просрочено'],['none','Нет даты']]
const planningDays=[...days,['unplanned','Без назначенного срока'],['planned','Запланированные'],['agreed','Согласованные'],['actual','Фактические']]
const allFields=computed(()=>Object.entries(opts.value?.columns||{}))
const canEditPreset=computed(()=>!presetId.value||props.isAdmin||!shared.value)
const remaining=computed(()=>allFields.value.filter(([k])=>!cfg.value?.columns.some(c=>c.key===k)))
const selectedCount=computed(()=>cfg.value?.selected?.length??0)
function clone<T>(v:T):T{return JSON.parse(JSON.stringify(v))}
function detail(e:unknown){error.value=e instanceof Error?e.message:'Сервис недоступен'}
async function api<T>(path:string,method='GET',body?:unknown):Promise<T>{
  const r=await fetch('/api/exports'+path,{method,signal:request?.signal,headers:body===undefined?{}:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)})
  if(!r.ok){const v=await r.json().catch(()=>({detail:'HTTP '+r.status}));throw Error(r.status===409?'Данные изменились или экспорт занят. Обновите предпросмотр.':r.status===413?'Выгрузка слишком большая. Уточните фильтры.':typeof v.detail==='string'?v.detail:'Проверьте параметры')}
  return r.json() as Promise<T>
}
function start(){busy.value=true;error.value='';notice.value='';request=new AbortController()}
function end(){busy.value=false;request=null}
function fromView(){
  cfg.value={unit:'product',filters:{...props.viewFilters},categories:[],selected:props.mode==='selected'?[...props.selected]:null,
    columns:props.viewColumns.map(c=>({key:c.key,label:c.label,width:Math.max(5,Math.min(100,Math.round(c.width/7))),format:'auto'})),
    sorts:[],groups:[],current_view:true}
  presetId.value='';presetRevision.value=0;presetName.value='';shared.value=false
}
async function reloadOptions(){opts.value=await api<Options>('/options?'+new URLSearchParams({scope:props.scope}))}
async function init(){
  dialog.value?.showModal();start()
  try{await reloadOptions();fromView();if(!cfg.value!.columns.length&&opts.value)cfg.value=clone(opts.value.presets[0].config)}catch(e){detail(e)}finally{end()}
}
function usePreset(p:Preset){
  cfg.value=clone(p.config)
  cfg.value.filters={presence:'all',plan:'all',deadline:'all',category:'all',...cfg.value.filters}
  presetId.value=p.builtin?'':p.id;presetRevision.value=p.revision||0;presetName.value=p.builtin?'':p.name;shared.value=p.shared||false
  void showPreview()
}
function move<T>(items:T[],i:number,delta:number){const j=i+delta;if(j<0||j>=items.length)return;const [v]=items.splice(i,1);items.splice(j,0,v)}
let dragIndex=-1
function dropColumn(i:number){if(cfg.value&&dragIndex>=0&&dragIndex<cfg.value.columns.length){const [c]=cfg.value.columns.splice(dragIndex,1);cfg.value.columns.splice(i,0,c)}dragIndex=-1}
function addColumn(key:string){if(!cfg.value||!opts.value||cfg.value.columns.some(c=>c.key===key))return;cfg.value.columns.push({key,label:opts.value.columns[key],width:20,format:'auto'})}
function allColumns(){for(const [key] of remaining.value)addColumn(key)}
function addSort(){if(!cfg.value)return;const k=allFields.value.find(([key])=>!cfg.value!.sorts.some(s=>s.key===key))?.[0];if(k)cfg.value.sorts.push({key:k,direction:'asc'})}
function addGroup(){if(!cfg.value)return;const k=allFields.value.find(([key])=>!cfg.value!.groups.includes(key))?.[0];if(k)cfg.value.groups.push(k)}
function payload(){const c=clone(cfg.value!);for(const [k,v] of Object.entries(c.filters))if(!v&&(k.endsWith('_from')||k.endsWith('_to')))delete c.filters[k];return c}
async function showPreview(){
  if(!cfg.value||!cfg.value.columns.length||busy.value)return
  start();preview.value=null
  try{const c=payload();preview.value=await api<Preview>('/preview','POST',{scope:props.scope,config:c})}catch(e){detail(e)}finally{end()}
}
async function download(){
  if(!cfg.value||!preview.value||busy.value)return
  start()
  try{
    const r=await fetch('/api/exports/download',{method:'POST',signal:request!.signal,headers:{'Content-Type':'application/json'},body:JSON.stringify({scope:props.scope,config:payload(),token:preview.value.token})})
    if(!r.ok){const v=await r.json().catch(()=>({detail:'HTTP '+r.status}));throw Error(r.status===409?'Предпросмотр устарел или экспорт занят. Обновите его.':String(v.detail))}
    const blob=await r.blob();const url=URL.createObjectURL(blob)
    try{const a=document.createElement('a');a.href=url;a.download='production.xlsx';document.body.appendChild(a);a.click();a.remove()}finally{setTimeout(()=>URL.revokeObjectURL(url),1000)}
    notice.value='Файл сформирован'
  }catch(e){detail(e)}finally{end()}
}
async function savePreset(asNew=false){
  if(!cfg.value||!presetName.value.trim()||busy.value)return
  start()
  try{
    const r=await api<{id:string,revision:number}>('/presets','POST',{scope:props.scope,name:presetName.value,shared:shared.value,config:payload(),id:asNew?null:presetId.value||null,revision:asNew?0:presetRevision.value})
    presetId.value=r.id;presetRevision.value=r.revision;await reloadOptions();notice.value='Шаблон сохранён (без разового выделения)'
  }catch(e){detail(e)}finally{end()}
}
async function removePreset(){
  if(!presetId.value||busy.value)return
  start()
  try{await api('/presets/'+presetId.value+'?'+new URLSearchParams({scope:props.scope,revision:String(presetRevision.value)}),'DELETE');presetId.value='';presetRevision.value=0;presetName.value='';await reloadOptions();notice.value='Шаблон удалён'}catch(e){detail(e)}finally{end()}
}
function display(c?:Cell):string{if(!c||['blank','missing'].includes(c.kind))return '';if(c.kind==='formula')return c.cached?display(c.cached):c.expression||'';return String(c.value??'')}
watch(cfg,()=>{preview.value=null},{deep:true})
onMounted(init)
onUnmounted(()=>request?.abort())
</script>
<template>
  <dialog ref="dialog" class="export-dialog" @cancel.prevent="emit('close')">
    <div class="top"><h2>Экспорт Excel</h2><button @click="emit('close')">Закрыть</button></div>
    <p v-if="error" role="alert" class="err">{{error}}</p><p v-if="notice" role="status">{{notice}}</p>
    <p v-if="busy" role="status">Обработка… <button @click="request?.abort()">Отменить</button></p>
    <template v-if="cfg&&opts">
      <div class="presets"><button @click="fromView" :disabled="busy">Текущий вид</button><button v-for="p in opts.presets" :key="p.id" @click="usePreset(p)" :disabled="busy">{{p.name}}{{p.shared?' (общий)':''}}</button></div>
      <fieldset :disabled="busy">
        <legend>Позиции</legend>
        <div class="fields">
          <label>Единица строки<select v-model="cfg.unit" aria-label="Единица строки"><option value="order">Заявка</option><option value="product">Продукция</option><option value="observation">Операция / наблюдение</option></select></label>
          <label>Присутствие<select v-model="cfg.filters.presence" aria-label="Присутствие"><option value="all">Все</option><option value="present">В выгрузке</option><option value="absent">Нет в полной выгрузке</option></select></label>
          <label v-if="cfg.filters.card_state!==undefined">Состояние заявки<select v-model="cfg.filters.card_state"><option value="all">Все</option><option value="completed">Выполнено</option><option value="overdue">Просрочено</option><option value="working">В работе</option><option value="planned">Запланировано</option><option value="waiting">Ожидает выполнения</option><option value="unknown">Требует уточнения</option><option value="incomplete">Невыполнено</option></select></label>
          <label v-if="cfg.filters.card_due!==undefined">Срок заявки<select v-model="cfg.filters.card_due"><option v-for="d in days" :key="d[0]" :value="d[0]">{{d[1]}}</option></select></label>
          <label>Состояние текущего вида<select v-model="cfg.filters.category"><option value="all">Все</option><option value="new">Новые</option><option value="completed">Выполнено</option><option value="incomplete">Невыполнено</option><option value="unknown">Неизвестно</option></select></label>
          <label>Ручной план<select v-model="cfg.filters.plan" aria-label="Ручной план"><option v-for="d in planningDays" :key="d[0]" :value="d[0]">{{d[1]}}</option><option value="note">Пометка</option></select></label>
          <label>Срок 1С<select v-model="cfg.filters.deadline" aria-label="Срок 1С"><option v-for="d in days" :key="d[0]" :value="d[0]">{{d[1]}}</option></select></label>
        </div>
        <label v-if="props.selected.length"><input type="checkbox" :checked="cfg.selected!==null" @change="cfg.selected=cfg.selected===null?[...props.selected]:null"> Только выбранные ({{props.selected.length}})</label>
        <p v-if="cfg.selected!==null" class="muted">Выбрано {{selectedCount}} позиций. Остальные фильтры применяются к выделению.</p>
        <div class="categories"><label v-for="(label,key) in opts.categories" :key="key"><input type="checkbox" v-model="cfg.categories" :value="key"> {{label}}</label></div>
        <p class="muted">Категории объединяются без дублей. Если ни одна не выбрана, применяются только фильтры. Неизвестный статус не означает выполнение или невыполнение.</p>
        <details><summary>Дополнительные фильтры и диапазоны</summary><div class="fields"><label v-for="f in filters" :key="f[0]">{{f[1]}}<input v-model="cfg.filters[f[0]]" :aria-label="f[1]" maxlength="200"></label><label v-for="f in ranges" :key="f[0]">{{f[1]}}<input type="date" v-model="cfg.filters[f[0]]"></label></div></details>
      </fieldset>
      <fieldset :disabled="busy">
        <legend>Колонки</legend>
        <div class="actions"><button @click="allColumns">Выбрать все</button><button @click="cfg.columns=[]">Снять все</button><select aria-label="Добавить колонку" @change="addColumn(($event.target as HTMLSelectElement).value);($event.target as HTMLSelectElement).value=''"><option value="">Добавить колонку…</option><option v-for="c in remaining" :key="c[0]" :value="c[0]">{{c[1]}}</option></select></div>
        <div class="columns"><div v-for="(c,i) in cfg.columns" :key="c.key" class="column" draggable="true" @dragstart="dragIndex=i" @dragover.prevent @drop.prevent="dropColumn(i)"><span>{{opts.columns[c.key]||c.key}}</span><input v-model="c.label" :aria-label="'Заголовок '+c.key" maxlength="256" placeholder="Заголовок"><input type="number" v-model.number="c.width" :aria-label="'Ширина '+c.key" min="5" max="100"><select v-model="c.format" :aria-label="'Формат '+c.key"><option value="auto">Авто</option><option value="text">Текст</option><option value="date">Дата</option><option value="number">Число</option></select><button :disabled="i===0" @click="move(cfg.columns,i,-1)" :aria-label="'Выше '+c.key">↑</button><button :disabled="i===cfg.columns.length-1" @click="move(cfg.columns,i,1)" :aria-label="'Ниже '+c.key">↓</button><button @click="cfg.columns.splice(i,1)" :aria-label="'Убрать '+c.key">×</button></div></div>
      </fieldset>
      <fieldset :disabled="busy"><legend>Сортировка и группировка</legend>
        <p class="muted">Без дополнительных уровней используется порядок серверной таблицы. Группы сортируются перед остальными уровнями.</p>
        <div v-for="(s,i) in cfg.sorts" :key="i" class="actions"><select v-model="s.key" :aria-label="'Сортировка '+(i+1)"><option v-for="c in allFields" :key="c[0]" :value="c[0]">{{c[1]}}</option></select><select v-model="s.direction" :aria-label="'Направление '+(i+1)"><option value="asc">Возрастание</option><option value="desc">Убывание</option></select><button @click="move(cfg.sorts,i,-1)" :disabled="i===0">↑</button><button @click="cfg.sorts.splice(i,1)">×</button></div>
        <button @click="addSort" :disabled="cfg.sorts.length>=5">Добавить сортировку</button>
        <div v-for="(g,i) in cfg.groups" :key="i" class="actions"><select v-model="cfg.groups[i]" :aria-label="'Группа '+(i+1)"><option v-for="c in allFields" :key="c[0]" :value="c[0]">{{c[1]}}</option></select><button @click="move(cfg.groups,i,-1)" :disabled="i===0">↑</button><button @click="cfg.groups.splice(i,1)">×</button></div>
        <button @click="addGroup" :disabled="cfg.groups.length>=3">Добавить группировку</button>
      </fieldset>
      <fieldset :disabled="busy"><legend>Шаблон</legend><div class="actions"><input v-model="presetName" maxlength="200" aria-label="Название шаблона" placeholder="Название шаблона"><label v-if="props.isAdmin"><input type="checkbox" v-model="shared"> Общий</label><button @click="savePreset()" :disabled="!presetName.trim()||!canEditPreset">Сохранить</button><button v-if="presetId" @click="savePreset(true)" :disabled="!presetName.trim()">Сохранить копию</button><button v-if="presetId&&canEditPreset" @click="removePreset">Удалить шаблон</button></div></fieldset>
      <div class="actions"><button class="primary" :disabled="busy||!cfg.columns.length" @click="showPreview">Предпросмотр</button><button class="primary" :disabled="busy||!preview" @click="download">Скачать XLSX</button></div>
      <section v-if="preview"><h3>Строк: {{preview.total}}</h3><p class="muted">Ревизия {{preview.current.revision??'—'}} · {{preview.policy}}. {{preview.warning}}</p><div class="preview-table"><table><thead><tr><th v-for="c in cfg.columns" :key="c.key">{{c.label}}</th></tr></thead><tbody><tr v-for="r in preview.rows" :key="r.id"><td v-for="c in cfg.columns" :key="c.key">{{display(r.cells[c.key])}}</td></tr></tbody></table></div><small>Первые {{preview.rows.length}} строк. Тиражи не суммируются; для точной связи полей операции выберите единицу «Операция / наблюдение».</small></section>
    </template>
  </dialog>
</template>
<style scoped>
.export-dialog{width:min(96vw,1050px);max-height:92vh;overflow:auto;border:1px solid var(--border);border-radius:6px;padding:14px}.export-dialog::backdrop{background:var(--overlay)}.top,.actions,.presets{display:flex;align-items:center;gap:7px;flex-wrap:wrap}.top{justify-content:space-between}.presets{margin-bottom:10px}fieldset{border:1px solid var(--border);margin:9px 0;padding:9px;min-width:0}legend{font-weight:600}.fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:7px}.fields label{display:grid;gap:3px;font-size:12px}.categories{display:grid;grid-template-columns:repeat(auto-fit,minmax(245px,1fr));gap:5px;margin:9px 0;font-size:13px}.columns{max-height:260px;overflow:auto;margin-top:8px}.column{display:grid;grid-template-columns:minmax(120px,1fr) minmax(110px,1fr) 70px 95px repeat(3,34px);gap:4px;align-items:center;padding:3px 0;font-size:12px}.column input,.column select{width:100%;min-width:0}.column button{padding:5px}.actions{margin:6px 0}.preview-table{overflow:auto;max-height:300px}table{border-collapse:collapse;font-size:12px;white-space:nowrap}th,td{border:1px solid var(--border-subtle);padding:5px 8px}th{background:var(--panel-alt)}@media(max-width:700px){.column{grid-template-columns:minmax(80px,1fr) minmax(80px,1fr) 65px repeat(3,30px)}.column select{grid-column:2/4}.column button{grid-row:auto}.fields{grid-template-columns:1fr 1fr}.export-dialog{padding:8px}.categories{grid-template-columns:1fr}}

.export-dialog{border-radius:16px;background:var(--panel);color:var(--text);box-shadow:var(--shadow)}.preview-table{border-radius:var(--radius-sm)}
</style>
