<script setup lang="ts">
import {ref,computed,onMounted} from 'vue'
import ExportPanel from './ExportPanel.vue'
import OrderOperations from './OrderOperations.vue'
const props=defineProps<{canPlan:boolean,canExport:boolean,isAdmin:boolean,mode?:'orders'|'planning'|'export'}>()
type Column={key:string,label:string,width:number,visible:boolean}
type Scope={scope_id:string,name:string,scope_key:string,revision:number|null,source_at:string|null}
type Row={product_id:string,last_projection_id:string,number:string,order_key:string,presence:string,plan_kind:string,plan_date:string|null,plan_note:string|null,agreed_date:string|null,actual_date:string|null,completion:string,is_new:boolean,overdue:boolean|null,priority:number|null,first_seen:string,last_seen:string,local_revision:number,observed_source_at:string,observed_coverage:string,fields:Record<string,string[]>,operation_count:number,sample_count:number,group_key:string|null}
type OrderCard={order_id:string,order_key:string,products:number,completed:number,unknown:number,due:string|null,client:string|null,template:string|null,overdue:boolean|null,working:boolean,waiting:boolean,planned:boolean,state:string}
type Result={total:number,rows:Row[],orders?:OrderCard[],columns:{key:string,label:string}[],current:{revision:number,source_at:string,coverage:string}|null}
type Preferences={revision:number,settings:{columns:{key:string,width:number,visible:boolean}[],sort:string,direction:string,group:string,scope:string|null}|null}
type Cell={kind:string,value?:unknown,expression?:string,cached?:Cell,number_format?:string,excel_serial?:string}
type Observation={sheet:string,row:number,fields:{index:number,label:string,cell:Cell}[]}
type Observations={projection:string,total:number,offset:number,observations:Observation[]}
type EventItem={id:string,kind:string,before_value:{projection?:string,fields?:string[],presence?:string}|null,after_value:{projection?:string,fields?:string[],presence?:string}|null,detected_at:string,source_at:string,actor:string}
type History={events:EventItem[],local:{revision:number,actor:string,state:Record<string,unknown>,changed_at:string}[],comments:{id:string,actor:string,body:string,created_at:string}[]}
type Section={id:string,name:string,color:string,operations:string[]}
const tableMode=ref(false)
const cardsMode=computed(()=>props.mode==='orders'&&!tableMode.value)
const cards=ref<OrderCard[]>([]),expanded=ref<Record<string,boolean>>({}),children=ref<Record<string,{rows:Row[],total:number,busy:boolean,error:string}>>({}),openProducts=ref<Record<string,boolean>>({})
const sections=ref<Section[]>([]),section=ref(''),order=ref(''),collapsedOrders=ref<Record<string,boolean>>({})
const scope=ref(''),scopes=ref<Scope[]>([]), rows=ref<Row[]>([]), columns=ref<Column[]>([]), total=ref(0),offset=ref(0),limit=ref(30)
const search=ref(''),presence=ref('present'),plan=ref(props.mode==='planning'?'unplanned':'all'),deadline=ref('all'),manager=ref(''),client=ref(''),operation=ref(''),status=ref('')
const category=ref('all'),cardStatus=ref('all'),cardDue=ref('all')
const sort=ref('plan'),direction=ref('asc'),group=ref(props.mode==='orders'?'order':'none'),revision=ref(0),saved=ref<Preferences['settings']>(null)
const exportOpen=ref(false)
const exportMode=ref<'view'|'selected'|'custom'>('view')
const exportFilters=computed(()=>({search:search.value,presence:presence.value,plan:plan.value,deadline:deadline.value,manager:manager.value,client:client.value,operation:operation.value,status:status.value,category:category.value,section:section.value,order:order.value,sort:sort.value,direction:direction.value,group:group.value,...(cardsMode.value?{card_state:cardStatus.value,card_due:cardDue.value}:{})}))
function openExport(mode:'view'|'selected'|'custom'){exportMode.value=mode;exportOpen.value=true}
const initializing=ref(true)
const current=ref<Result['current']>(null),loading=ref(false),error=ref(''),notice=ref(''),settingsOpen=ref(false)
const selected=ref<Record<string,number>>({}),editing=ref<{product_id:string,revision:number}[]>([]),editKind=ref('date'),editStage=ref('preliminary'),editDate=ref(''),editNote=ref(''),planDialog=ref<HTMLDialogElement|null>(null)
const detailDialog=ref<HTMLDialogElement|null>(null),detailRow=ref<Row|null>(null),detailTab=ref('observations'),obs=ref<Observations|null>(null),hist=ref<History|null>(null),obsOffset=ref(0),histOffset=ref(0),detailError=ref(''),comment=ref('')
const detailLoading=ref(false),saving=ref(false)
let requestGeneration=0
const canSelect=computed(()=>props.canPlan||props.canExport)
const visible=computed(()=>columns.value.filter(c=>c.visible))
const selectionCount=computed(()=>Object.keys(selected.value).length)
const allSelected=computed(()=>rows.value.length>0&&rows.value.every(r=>Object.hasOwn(selected.value,r.product_id)))
const planningOptions=[['unplanned','Без назначенного срока'],['planned','Запланированные'],['agreed','Согласованные'],['actual','С фактической датой']]
const dateOptions=[['all','Все'],['today','Сегодня'],['tomorrow','Завтра'],['overdue','Просрочено'],['none','Нет точной даты']]
const groupOptions=[['none','Без группировки'],['order','Заявка'],['plan','Ручной план'],['deadline','Срок 1С'],['manager','Менеджер'],['operation','Операция'],['presence','Присутствие']]
const eventNames:Record<string,string>={first_seen:'Появление позиции',returned:'Возвращение в выгрузку',missing:'Нет в полной выгрузке',observations_changed:'Изменение данных 1С'}
async function api<T>(url:string,method='GET',body?:unknown):Promise<T>{
  const r=await fetch('/api'+url,{method,headers:body===undefined?{}:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)})
  if(!r.ok){const v=await r.json().catch(()=>({detail:'HTTP '+r.status}));throw Error(r.status===409?'Данные изменились. Обновите таблицу и повторите действие.':typeof v.detail==='string'?v.detail:'Проверьте параметры')}
  return r.json() as Promise<T>
}
function fail(e:unknown){error.value=e instanceof Error?e.message:'Сервис недоступен'}
function defaultWidth(key:string){if(key==='completion')return 235;return ['client','template','order'].includes(key)?210:['operation','next_operation','manager','operation_status'].includes(key)?155:120}
function mergeColumns(incoming:Result['columns']){
  const previous=columns.value.length?columns.value:saved.value?.columns||[]
  const labels=new Map(incoming.map(x=>[x.key,x.label]))
  const merged:Column[]=previous.filter(c=>labels.has(c.key)).map(c=>({...c,label:labels.get(c.key)!}))
  for(const c of incoming)if(!merged.some(x=>x.key===c.key))merged.push({...c,width:defaultWidth(c.key),visible:!['first_seen','last_seen'].includes(c.key)})
  columns.value=merged
}
async function load(reset=false){
  if(reset){offset.value=0;selected.value={};expanded.value={};openProducts.value={}}
  children.value={}
  if(!scope.value){rows.value=[];cards.value=[];total.value=0;current.value=null;return}
  const seq=++requestGeneration;loading.value=true;error.value=''
  try{
    const q=new URLSearchParams({scope:scope.value,search:search.value,presence:presence.value,plan:plan.value,deadline:deadline.value,manager:manager.value,client:client.value,operation:operation.value,status:status.value,category:category.value,section:section.value,order:order.value,sort:sort.value,direction:direction.value,group:group.value,limit:String(limit.value),offset:String(offset.value),card_state:cardsMode.value?cardStatus.value:'all',card_due:cardsMode.value?cardDue.value:'all'})
    const r=await api<Result>((cardsMode.value?'/production/orders?':'/production?')+q)
    if(seq!==requestGeneration)return
    rows.value=r.rows;cards.value=r.orders||[];total.value=r.total;current.value=r.current;mergeColumns(r.columns)
    if(cardsMode.value)for(const card of cards.value)if(expanded.value[card.order_id])void loadProducts(card)
    if(!(cardsMode.value?cards.value.length:r.rows.length)&&offset.value>0&&r.total>0){offset.value=Math.floor((r.total-1)/limit.value)*limit.value;await load()}
  }catch(e){if(seq===requestGeneration)fail(e)}finally{if(seq===requestGeneration)loading.value=false}
}
async function init(){
  try{
    const p=await api<Preferences>('/preferences');saved.value=p.settings;revision.value=p.revision
    if(p.settings){sort.value=p.settings.sort;direction.value=p.settings.direction;group.value=p.settings.group}
    scopes.value=await api<Scope[]>('/production/scopes')
    scope.value=scopes.value.find(s=>s.scope_id===p.settings?.scope)?.scope_id||scopes.value[0]?.scope_id||''
    sections.value=(await api<{sections:Section[]}>('/production/sections')).sections
    await load()
  }catch(e){fail(e)}finally{initializing.value=false}
}
function dateDisplay(v:string|null|undefined){if(!v)return '—';const m=/^(\d{4})-(\d{2})-(\d{2})(?:T(.*))?$/.exec(v);return m?m[3]+'.'+m[2]+'.'+m[1]+(m[4]&&m[4]!=='00:00:00'?' '+m[4]:''):v}
function cellValue(r:Row,k:string):string{
  if(k==='number')return r.number;if(k==='order')return r.order_key
  if(k==='plan')return r.plan_kind==='date'?dateDisplay(r.plan_date):r.plan_kind==='note'?r.plan_note||'—':r.plan_kind==='cleared'?'Не назначен (очищен)':'Не назначен'
  if(k==='agreed_date'||k==='actual_date')return dateDisplay(r[k]);if(k==='completion')return r.completion==='completed'?'Выполнено':r.fields.operation_status?.length===1&&r.fields.operation_status[0]==='В работе'?'В работе':r.fields.operation_status?.length===1&&r.fields.operation_status[0]==='В работу'?'Ожидает':r.completion==='incomplete'?'Невыполнено':'Требует уточнения'
  if(k==='presence')return r.presence==='absent'?'Нет в полной выгрузке':'В выгрузке'
  if(k==='priority')return r.priority===null?'—':String(r.priority)
  if(k==='first_seen'||k==='last_seen')return new Date(r[k]).toLocaleString('ru-RU',{timeZone:'Europe/Samara'})
  const values=r.fields[k]||[]
  return values.length?values.map(v=>['source_date','deadline','production_since'].includes(k)?dateDisplay(v):v).join(' · '):'—'
}
function groupLabel(r:Row){if(!r.group_key)return 'Без значения';if(group.value==='presence')return r.group_key==='absent'?'Нет в полной выгрузке':'В выгрузке';if(group.value==='plan'||group.value==='deadline')return dateDisplay(r.group_key);return r.group_key}
const cardLabels:Record<string,string>={completed:'Выполнено',overdue:'Просрочено',working:'В работе',planned:'Запланировано',waiting:'Ожидает выполнения',unknown:'Требует уточнения',incomplete:'Невыполнено'}
function cardState(c:OrderCard){return {kind:c.state,label:cardLabels[c.state]||'Требует уточнения'}}
function productDue(r:Row){return r.agreed_date||r.plan_date||(r.fields.deadline||[]).filter(v=>/^\d{4}-\d{2}-\d{2}/.test(v)).sort()[0]?.slice(0,10)||null}
async function loadProducts(c:OrderCard,more=false){
  const key=c.order_id,gen=requestGeneration,source=scope.value
  const old=children.value[key],offset=more?(old?.rows.length||0):0
  if(old?.busy)return
  children.value[key]={rows:more?old?.rows||[]:[],total:c.products,busy:true,error:''}
  try{
    const q=new URLSearchParams({scope:source,order:c.order_key,presence:'all',sort:'number',direction:'asc',group:'none',limit:'50',offset:String(offset)})
    const r=await api<Result>('/production?'+q)
    if(gen!==requestGeneration||scope.value!==source)return
    if(r.current?.revision!==current.value?.revision){children.value[key]={rows:[],total:0,busy:false,error:'Данные изменились. Обновите заявки.'};return}
    const existing=more?old?.rows||[]:[]
    children.value[key]={rows:[...existing,...r.rows.filter(row=>!existing.some(x=>x.product_id===row.product_id))],total:r.total,busy:false,error:''}
  }catch(e){if(gen===requestGeneration)children.value[key]={rows:old?.rows||[],total:c.products,busy:false,error:e instanceof Error?e.message:'Не удалось загрузить продукцию'}}
}
function toggleCard(c:OrderCard){expanded.value[c.order_id]=!expanded.value[c.order_id];if(expanded.value[c.order_id]&&!children.value[c.order_id])void loadProducts(c)}
function switchTable(){tableMode.value=!tableMode.value;group.value=tableMode.value?(saved.value?.group||'order'):'order';settingsOpen.value=false;category.value='all';presence.value='present';plan.value='all';deadline.value='all';manager.value='';client.value='';operation.value='';status.value='';order.value='';cardStatus.value='all';cardDue.value='all';void load(true)}
function sortBy(k:string){if(sort.value===k)direction.value=direction.value==='asc'?'desc':'asc';else{sort.value=k;direction.value='asc'}void load(true)}
function toggle(r:Row){if(Object.hasOwn(selected.value,r.product_id)){delete selected.value[r.product_id];return}if(selectionCount.value>=100){notice.value='Можно выбрать не более 100 позиций';return}selected.value[r.product_id]=r.local_revision}
function toggleAll(){if(allSelected.value){for(const r of rows.value)delete selected.value[r.product_id]}else for(const r of rows.value)if(!Object.hasOwn(selected.value,r.product_id)&&selectionCount.value<100)selected.value[r.product_id]=r.local_revision}
function page(delta:number){offset.value=Math.max(0,offset.value+delta);void load()}
function move(i:number,delta:number){const j=i+delta;if(j<0||j>=columns.value.length)return;const [c]=columns.value.splice(i,1);columns.value.splice(j,0,c)}
function resize(e:PointerEvent,c:Column){
  e.preventDefault();e.stopPropagation();const start=e.clientX,width=c.width
  const onmove=(ev:PointerEvent)=>{c.width=Math.max(70,Math.min(600,Math.round(width+ev.clientX-start)))}
  const end=()=>{window.removeEventListener('pointermove',onmove);window.removeEventListener('pointerup',end);window.removeEventListener('pointercancel',end)}
  window.addEventListener('pointermove',onmove);window.addEventListener('pointerup',end);window.addEventListener('pointercancel',end)
}
async function saveSettings(){
  try{
    const settings={columns:columns.value.map(c=>({key:c.key,width:Math.max(70,Math.min(600,Math.round(c.width||120))),visible:c.visible})),sort:sort.value,direction:direction.value,group:group.value,scope:scope.value||null}
    const p=await api<Preferences>('/preferences','PUT',{revision:revision.value,settings});revision.value=p.revision;saved.value=p.settings;notice.value='Настройки сохранены';settingsOpen.value=false
  }catch(e){fail(e)}
}
function openPlan(r?:Row,stage='preliminary'){
  editStage.value=stage;
  editing.value=r?[{product_id:r.product_id,revision:r.local_revision}]:Object.entries(selected.value).map(([product_id,revision])=>({product_id,revision}))
  if(!editing.value.length)return
  editKind.value=stage==='preliminary'&&r?.plan_kind==='note'?'note':'date';editDate.value=(stage==='agreed'?r?.agreed_date||r?.plan_date:stage==='actual'?r?.actual_date:r?.plan_date)||'';editNote.value=stage==='preliminary'?r?.plan_note||'':''
  planDialog.value?.showModal()
}
async function submitPlan(){
  saving.value=true;error.value=''
  try{
    await api('/production/plans','POST',{items:editing.value,kind:editKind.value,stage:editStage.value,plan_date:editKind.value==='date'?editDate.value:null,note:editKind.value==='note'?editNote.value:null})
    planDialog.value?.close();selected.value={};notice.value='План сохранён';await load()
  }catch(e){fail(e);planDialog.value?.close();selected.value={};await load();error.value='Не удалось сохранить: данные могли измениться. Проверьте актуальные редакции.'}finally{saving.value=false}
}
async function openDetail(r:Row){detailRow.value=r;detailTab.value='observations';obsOffset.value=0;histOffset.value=0;obs.value=null;hist.value=null;detailError.value='';comment.value='';detailDialog.value?.showModal();await loadObs()}
async function loadObs(projection?:string,delta=0){
  if(!detailRow.value)return;detailLoading.value=true;detailError.value=''
  try{obsOffset.value=Math.max(0,obsOffset.value+delta);const q=new URLSearchParams({scope:scope.value,offset:String(obsOffset.value),limit:'5',section:section.value});if(projection)q.set('projection',projection);obs.value=await api<Observations>('/production/'+detailRow.value.product_id+'/observations?'+q);detailTab.value='observations'}catch(e){detailError.value=e instanceof Error?e.message:'Ошибка'}finally{detailLoading.value=false}
}
async function loadHistory(delta=0){
  if(!detailRow.value)return;detailTab.value='history';detailLoading.value=true;detailError.value=''
  try{histOffset.value=Math.max(0,histOffset.value+delta);hist.value=await api<History>('/production/'+detailRow.value.product_id+'/history?'+new URLSearchParams({scope:scope.value,offset:String(histOffset.value),limit:'20'}))}catch(e){detailError.value=e instanceof Error?e.message:'Ошибка'}finally{detailLoading.value=false}
}
async function addComment(){if(!detailRow.value||!comment.value.trim())return;try{await api('/production/'+detailRow.value.product_id+'/comments','POST',{body:comment.value});comment.value='';histOffset.value=0;await loadHistory()}catch(e){detailError.value=e instanceof Error?e.message:'Ошибка'}}
function switchSection(id:string){section.value=id;order.value='';collapsedOrders.value={};void load(true)}
function toggleOrder(key:string){collapsedOrders.value[key]=!collapsedOrders.value[key]}
function showOrder(key:string){order.value=key;section.value='';search.value='';presence.value='all';plan.value='all';deadline.value='all';manager.value='';client.value='';operation.value='';status.value='';category.value='all';collapsedOrders.value={};void load(true)}
async function selectOrder(key:string){
  try{const q=new URLSearchParams({scope:scope.value,order:key,presence:'all',sort:'number',direction:'asc',group:'none',limit:'50',offset:'0'});const first=await api<Result>('/production?'+q);if(first.total>100){notice.value='В заявке более 100 позиций. Выберите позиции частями.';return}const all=[...first.rows];if(first.total>50){q.set('offset','50');const next=await api<Result>('/production?'+q);if(next.current?.revision!==first.current?.revision||next.total!==first.total)throw Error('Состав заявки изменился. Повторите выбор.');all.push(...next.rows)}if(new Set(all.map(r=>r.product_id)).size!==first.total||scope.value!==q.get('scope'))throw Error('Состав заявки изменился. Повторите выбор.');selected.value=Object.fromEntries(all.map(r=>[r.product_id,r.local_revision]));openPlan()}catch(e){fail(e)}
}
function rawValue(v:Cell):string{if(v.kind==='formula')return (v.expression||'')+' (кэш: '+(v.cached?rawValue(v.cached):'нет')+')';return v.value===undefined?v.kind==='missing'?'Отсутствует':'—':String(v.value)}
function showProjection(projection:string){obsOffset.value=0;void loadObs(projection)}
onMounted(init)
</script>
<template>
  <section class="production">
    <div class="heading"><h1>{{props.mode==='planning'?'Планирование':props.mode==='export'?'Экспорт':'Заявки'}}</h1><button v-if="props.mode==='orders'" class="ghost small" @click="switchTable">{{tableMode?'Карточки заявок':'Подробная таблица'}}</button></div>
    <p v-if="props.mode==='planning'" class="muted">Назначайте сроки после импорта. Исходные сроки 1С не изменяются; исходный ручной срок доступен в деталях позиции.</p><p v-if="error" class="err" role="alert">{{error}}</p><p v-if="notice" role="status" class="muted">{{notice}}</p>
    <nav v-if="props.mode!=='export'" class="section-tabs" aria-label="Производственные участки"><button :aria-pressed="!section" @click="switchSection('')">Общий список</button><button v-for="s in sections" :key="s.id" :aria-pressed="section===s.id" @click="switchSection(s.id)"><span class="section-dot" :style="{background:s.color}"></span>{{s.name}}</button></nav>
    <div v-if="order" class="selection-bar">{{order}} <button @click="order='';load(true)">Все заявки</button></div>
    <form v-if="cardsMode" class="card-toolbar" @submit.prevent="load(true)">
      <label v-if="scopes.length>1">Источник<select v-model="scope" aria-label="Источник" @change="load(true)"><option v-for="s in scopes" :key="s.scope_id" :value="s.scope_id">{{s.name}} — {{s.scope_key}}</option></select></label>
      <input v-model="search" aria-label="Поиск продукции" placeholder="Номер, заявка, клиент, продукция…" maxlength="200">
      <button type="submit">Найти</button>
      <label>Состояние<select v-model="cardStatus" aria-label="Состояние выполнения" @change="load(true)"><option value="all">Все</option><option v-for="(label,key) in cardLabels" :key="key" :value="key">{{label}}</option></select></label>
      <label>Срок<select v-model="cardDue" aria-label="Срок сдачи" @change="load(true)"><option v-for="d in dateOptions" :key="d[0]" :value="d[0]">{{d[1]}}</option></select></label>
      <button v-if="props.canExport" type="button" :disabled="!scope||initializing" @click="openExport('view')">Экспорт Excel</button>
      <button type="button" class="ghost" @click="load()">Обновить</button>
    </form>
    <form v-else class="toolbar" @submit.prevent="load(true)">
      <label class="sr-only" for="prod-scope">Источник</label><select id="prod-scope" :disabled="initializing" aria-label="Источник" v-model="scope" @change="load(true)"><option value="" disabled>Источник</option><option v-for="s in scopes" :key="s.scope_id" :value="s.scope_id">{{s.name}} — {{s.scope_key}}</option></select>
      <input v-model="search" aria-label="Поиск продукции" placeholder="Номер, заявка, клиент…" maxlength="200">
      <button type="submit" :disabled="initializing">Найти</button>
      <label>Присутствие<select v-model="presence" aria-label="Присутствие" @change="load(true)"><option value="present">В выгрузке</option><option value="absent">Нет в полной</option><option value="all">Все</option></select></label>
      <label>Ручной план<select v-model="plan" aria-label="Фильтр ручного плана" @change="load(true)"><option v-for="d in planningOptions" :key="d[0]" :value="d[0]">{{d[1]}}</option><option v-for="d in dateOptions" :key="d[0]" :value="d[0]">{{d[1]}}</option><option value="note">Пометка / месяц</option></select></label>
      <label>Срок 1С<select v-model="deadline" aria-label="Фильтр срока 1С" @change="load(true)"><option v-for="d in dateOptions" :key="d[0]" :value="d[0]">{{d[1]}}</option></select></label>
      <label>Состояние<select v-model="category" aria-label="Состояние выполнения" @change="load(true)"><option value="all">Все</option><option value="new">Новые</option><option value="completed">Выполнено</option><option value="incomplete">Невыполнено</option><option value="unknown">Неизвестно</option></select></label>
      <label>Группировка<select v-model="group" aria-label="Группировка" @change="load(true)"><option v-for="g in groupOptions" :key="g[0]" :value="g[0]">{{g[1]}}</option></select></label>
      <button type="button" @click="settingsOpen=!settingsOpen">Колонки и вид</button>
      <button v-if="props.canExport" type="button" :disabled="!scope||initializing" @click="openExport(props.mode==='export'?'custom':'view')">Экспорт Excel</button>
      <button type="button" @click="load()">Обновить</button>
      <details class="filters"><summary>Дополнительные фильтры</summary><div class="filter-grid"><input v-model="manager" aria-label="Менеджер" placeholder="Менеджер" maxlength="200"><input v-model="client" aria-label="Контрагент" placeholder="Контрагент" maxlength="200"><input v-model="operation" aria-label="Операция" placeholder="Операция" maxlength="200"><input v-model="status" aria-label="Статус операции" placeholder="Статус операции" maxlength="200"><button type="submit">Применить фильтры</button></div></details>
    </form>
    <section v-if="settingsOpen&&!cardsMode" class="settings">
      <h2>Настройки таблицы</h2><div class="settings-sort"><label>Сортировка<select v-model="sort" aria-label="Сортировка" @change="load(true)"><option v-for="c in columns" :key="c.key" :value="c.key">{{c.label}}</option></select></label><select v-model="direction" aria-label="Направление сортировки" @change="load(true)"><option value="asc">По возрастанию</option><option value="desc">По убыванию</option></select></div>
      <div class="column-list"><div v-for="(c,i) in columns" :key="c.key" class="column-setting"><label><input type="checkbox" v-model="c.visible"> {{c.label}}</label><input type="number" v-model.number="c.width" min="70" max="600" :aria-label="'Ширина '+c.label"><button :disabled="i===0" @click="move(i,-1)" :aria-label="'Выше '+c.label">↑</button><button :disabled="i===columns.length-1" @click="move(i,1)" :aria-label="'Ниже '+c.label">↓</button></div></div>
      <button class="primary" :disabled="!visible.length" @click="saveSettings">Сохранить настройки</button><small class="muted">Ширину также можно менять перетаскиванием края заголовка.</small>
    </section>
    <div class="selection-bar" v-if="canSelect&&selectionCount"><span>Выбрано: {{selectionCount}}</span><button v-if="props.canPlan" class="primary" @click="openPlan()">Назначить план</button><button v-if="props.canExport" @click="openExport('selected')">Выгрузить выбранные</button><button @click="selected={}">Снять выбор</button></div>
    <p v-if="loading" role="status" class="muted">Загрузка…</p>
    <p v-if="!scopes.length&&!loading">Пока нет нарядов. Загрузите Excel в разделе «Импорт».</p>
    <p v-else-if="!(cardsMode?cards.length:rows.length)&&!loading">Нет заявок по выбранным условиям.</p>
    <div v-if="cardsMode&&!loading" class="order-list">
      <article v-for="c in cards" :key="c.order_id" class="order-card" :class="cardState(c).kind">
        <button class="order-summary" :aria-expanded="!!expanded[c.order_id]" :aria-label="'Заявка '+c.order_key" @click="toggleCard(c)">
          <span class="order-ident"><strong>{{c.order_key}}</strong><span>{{c.client||c.template||'Без названия'}}</span><small>{{c.products}} поз. <template v-if="!c.unknown"> · выполнено {{c.completed}} из {{c.products}}</template></small></span>
          <span class="order-date"><small>Ближайший срок</small><strong>{{dateDisplay(c.due)}}</strong></span>
          <span class="order-state">{{cardState(c).label}}<small v-if="c.overdue&&c.unknown"> · выполнение не подтверждено</small></span><span class="chevron" aria-hidden="true">{{expanded[c.order_id]?'⌃':'⌄'}}</span>
        </button>
        <div v-if="expanded[c.order_id]" class="order-content">
          <div class="order-actions"><span class="muted">Продукция заявки</span><button v-if="props.canPlan" class="small" @click="selectOrder(c.order_key)">Назначить всей заявке</button></div>
          <p v-if="children[c.order_id]?.error" role="alert" class="err">{{children[c.order_id].error}}</p>
          <div v-for="r in children[c.order_id]?.rows||[]" :key="r.product_id" class="product-card">
            <div class="product-summary">
              <input v-if="canSelect" type="checkbox" :checked="Object.hasOwn(selected,r.product_id)" @change="toggle(r)" :aria-label="'Выбрать '+r.number">
              <button class="product-name link" :aria-expanded="!!openProducts[r.product_id]" @click="openProducts[r.product_id]=!openProducts[r.product_id]"><strong>{{r.number}}</strong><span>{{cellValue(r,'template')}}</span></button>
              <span class="product-date">{{dateDisplay(productDue(r))}}</span>
              <span class="state-chip" :class="r.completion">{{cellValue(r,'completion')}}</span>
              <button v-if="props.canPlan" class="small" @click="openPlan(r)">Срок</button>
            </div>
            <div v-if="openProducts[r.product_id]" class="product-details">
              <OrderOperations :key="r.product_id+':'+r.last_projection_id" :scope="scope" :product="r.product_id" :projection="r.last_projection_id"/>
              <div class="dates"><span>Исходный: {{cellValue(r,'deadline')}}</span><span>Предварительный: {{cellValue(r,'plan')}}</span><span>Согласованный: {{cellValue(r,'agreed_date')}}</span><span>Фактический: {{cellValue(r,'actual_date')}}</span></div>
              <button class="small" @click="openDetail(r)">Операции и история</button>
            </div>
          </div>
          <p v-if="children[c.order_id]?.busy" role="status" class="muted">Загрузка продукции…</p>
          <button v-if="children[c.order_id]&&!children[c.order_id].busy&&children[c.order_id].rows.length<children[c.order_id].total&&!children[c.order_id].error" class="small" @click="loadProducts(c,true)">Показать ещё позиции</button>
        </div>
      </article>
    </div>
    <div v-if="!cardsMode&&rows.length" class="desktop-table"><table :style="{width:(visible.reduce((sum,c)=>sum+c.width,0)+110)+'px'}"><colgroup><col v-if="canSelect" style="width:32px"><col v-for="c in visible" :key="c.key" :style="{width:c.width+'px'}"><col style="width:78px"></colgroup>
      <thead><tr><th v-if="canSelect"><input type="checkbox" :checked="allSelected" @change="toggleAll" aria-label="Выбрать страницу"></th><th v-for="c in visible" :key="c.key"><button class="sort-head" @click="sortBy(c.key)">{{c.label}} <span v-if="sort===c.key">{{direction==='asc'?'↑':'↓'}}</span></button><span class="resize" @pointerdown="resize($event,c)"></span></th><th>Действия</th></tr></thead>
      <tbody><template v-for="(r,i) in rows" :key="r.product_id"><tr v-if="group!=='none'&&(i===0||rows[i-1].group_key!==r.group_key)" class="group-row"><td :colspan="visible.length+(canSelect?2:1)"><template v-if="group==='order'"><button class="link" :aria-expanded="!collapsedOrders[r.order_key]" @click="toggleOrder(r.order_key)">{{collapsedOrders[r.order_key]?'▸':'▾'}} {{r.order_key}}</button> <button class="small" @click="showOrder(r.order_key)">Вся заявка</button> <button v-if="props.canPlan" class="small" @click="selectOrder(r.order_key)">Назначить всей заявке</button></template><template v-else>{{groupLabel(r)}}</template></td></tr><tr v-show="group!=='order'||!collapsedOrders[r.order_key]" :class="{absent:r.presence==='absent',chosen:Object.hasOwn(selected,r.product_id)}"><td v-if="canSelect"><input type="checkbox" :checked="Object.hasOwn(selected,r.product_id)" @change="toggle(r)" :aria-label="'Выбрать '+r.number"></td><td v-for="c in visible" :key="c.key" :title="cellValue(r,c.key)"><button v-if="c.key==='number'" class="link" @click="openDetail(r)">{{r.number}}</button><button v-else-if="['plan','agreed_date','actual_date'].includes(c.key)&&props.canPlan" class="link" @click="openPlan(r,c.key==='agreed_date'?'agreed':c.key==='actual_date'?'actual':'preliminary')">{{cellValue(r,c.key)}}</button><span v-else-if="c.key==='completion'" class="state-chip" :class="[r.completion,cellValue(r,c.key)==='В работе'?'working':cellValue(r,c.key)==='Ожидает'?'waiting':'']">{{cellValue(r,c.key)}}</span><span v-else>{{cellValue(r,c.key)}}</span><small v-if="c.key==='completion'&&r.is_new" class="state-chip new">Новая</small><small v-if="c.key==='completion'&&r.overdue&&r.completion!=='completed'" class="state-chip overdue">Просрочка</small><small v-if="c.key==='operation'&&r.operation_count>1"> · {{r.operation_count}} набл.</small></td><td><button class="small" @click="openDetail(r)" :aria-label="'Операции и история '+r.number">Открыть</button></td></tr></template></tbody>
    </table></div>
    <div class="mobile-list" v-if="!cardsMode&&rows.length"><template v-for="(r,i) in rows" :key="r.product_id"><div v-if="group!=='none'&&(i===0||rows[i-1].group_key!==r.group_key)" class="mobile-group">{{groupLabel(r)}}</div><article :class="{absent:r.presence==='absent'}"><div class="mobile-top"><input v-if="canSelect" type="checkbox" :checked="Object.hasOwn(selected,r.product_id)" @change="toggle(r)" :aria-label="'Выбрать '+r.number"><button class="link" @click="openDetail(r)">{{r.number}}</button><span class="muted">{{cellValue(r,'presence')}}</span><button class="small" @click="openDetail(r)">Открыть</button></div><div class="mobile-dates"><div><small>Ручной план</small><button v-if="props.canPlan" class="link" @click="openPlan(r)">{{cellValue(r,'plan')}}</button><span v-else>{{cellValue(r,'plan')}}</span></div><div><small>Срок 1С</small>{{cellValue(r,'deadline')}}</div></div><div class="mobile-dates-extra"><div><small>Согласованный</small><button v-if="props.canPlan" class="link" @click="openPlan(r,'agreed')">{{cellValue(r,'agreed_date')}}</button><span v-else>{{cellValue(r,'agreed_date')}}</span></div><div><small>Фактический</small><button v-if="props.canPlan" class="link" @click="openPlan(r,'actual')">{{cellValue(r,'actual_date')}}</button><span v-else>{{cellValue(r,'actual_date')}}</span></div></div><div>{{cellValue(r,'client')}} · {{cellValue(r,'template')}}</div><div class="muted">{{cellValue(r,'operation')}} · {{r.operation_count}} наблюд.</div><details><summary>Колонки</summary><dl><template v-for="c in visible.filter(x=>!['number','plan','deadline'].includes(x.key))" :key="c.key"><dt>{{c.label}}</dt><dd>{{cellValue(r,c.key)}}</dd></template></dl></details></article></template></div>
    <div class="pagination"><span>{{total?offset+1:0}}–{{Math.min(offset+limit,total)}} из {{total}}</span><button :disabled="offset===0||loading" @click="page(-limit)">Назад</button><button :disabled="offset+limit>=total||loading" @click="page(limit)">Далее</button><label>На странице<select v-model.number="limit" @change="load(true)" :aria-label="cardsMode?'Заявок на странице':'Строк на странице'"><option :value="20">20</option><option :value="30">30</option><option :value="50">50</option></select></label></div>
    <ExportPanel v-if="exportOpen" :scope="scope" :is-admin="props.isAdmin" :mode="exportMode" :view-filters="exportFilters" :view-columns="visible" :selected="Object.keys(selected)" @close="exportOpen=false"/>
    <dialog ref="planDialog"><form class="dialog-form" @submit.prevent="submitPlan"><h2>Срок сдачи · {{editing.length}} поз.</h2><label>Вид срока<select v-model="editStage" aria-label="Вид срока" @change="editKind='date';if(editStage==='actual')editDate=''"><option value="preliminary">Предварительный</option><option value="agreed">Согласованный</option><option value="actual">Фактическое выполнение</option></select></label><label>Тип<select v-model="editKind" aria-label="Тип ручного плана"><option value="date">Дата</option><option v-if="editStage==='preliminary'" value="note">Пометка</option><option value="cleared">Очистить</option></select></label><label v-if="editKind==='date'">Дата сдачи<input type="date" v-model="editDate" required></label><label v-if="editKind==='note'">Пометка<input v-model="editNote" maxlength="2000" required></label><p class="muted">Срок 1С не изменится.</p><div class="dialog-actions"><button type="button" @click="planDialog?.close()">Отмена</button><button class="primary" :disabled="saving">Сохранить план</button></div></form></dialog>
    <dialog ref="detailDialog" class="detail-dialog"><div v-if="detailRow"><div class="detail-heading"><h2>{{detailRow.number}} · {{detailRow.order_key}}</h2><button @click="detailDialog?.close()">Закрыть</button></div><div class="muted">Наблюдения из {{new Date(detailRow.observed_source_at).toLocaleString('ru-RU',{timeZone:'Europe/Samara'})}} · {{detailRow.observed_coverage}}. Отсутствие не означает выполнение.</div><div class="dialog-actions"><button @click="obsOffset=0;loadObs()">Текущие операции</button><button @click="histOffset=0;loadHistory()">История</button></div><p v-if="detailError" class="err" role="alert">{{detailError}}</p><p v-if="detailLoading">Загрузка…</p>
      <template v-if="detailTab==='observations'&&obs"><p>Наблюдений: {{obs.total}} · Проекция {{obs.projection.slice(0,8)}}</p><details v-for="o in obs.observations" :key="o.sheet+o.row" open><summary>{{o.sheet}} · строка {{o.row}}</summary><dl class="raw-fields"><template v-for="field in o.fields" :key="field.index"><dt>{{field.label}}</dt><dd>{{rawValue(field.cell)}}</dd></template></dl></details><div class="dialog-actions"><button :disabled="obsOffset===0" @click="loadObs(obs.projection,-5)">Назад</button><button :disabled="obsOffset+5>=obs.total" @click="loadObs(obs.projection,5)">Далее</button></div></template>
      <template v-if="detailTab==='history'&&hist"><h3>Изменения 1С</h3><div v-for="e in hist.events" :key="e.id" class="event"><strong>{{eventNames[e.kind]||e.kind}}</strong> · {{new Date(e.detected_at).toLocaleString('ru-RU')}}<div>{{e.actor}} · {{e.after_value?.fields?.join(', ')}}</div><button v-if="e.before_value?.projection" @click="showProjection(e.before_value.projection)">До</button><button v-if="e.after_value?.projection" @click="showProjection(e.after_value.projection)">После</button></div><p v-if="!hist.events.length">Нет событий.</p><h3>Ручной план и локальные данные</h3><div v-for="h in hist.local" :key="h.revision" class="event">Ред. {{h.revision}} · {{h.actor}} · {{new Date(h.changed_at).toLocaleString('ru-RU')}}<div>Предварительный: {{h.state.plan_date||h.state.plan_note||'—'}} · Согласованный: {{h.state.agreed_date||'—'}} · Фактический: {{h.state.actual_date||'—'}}</div></div><h3>Комментарии</h3><div v-for="c in hist.comments" :key="c.id" class="event"><strong>{{c.actor}}</strong> · {{new Date(c.created_at).toLocaleString('ru-RU')}}<p>{{c.body}}</p></div><form v-if="props.canPlan" @submit.prevent="addComment"><textarea v-model="comment" aria-label="Комментарий" maxlength="4000" required></textarea><button>Добавить комментарий</button></form><div class="dialog-actions"><button :disabled="histOffset===0" @click="loadHistory(-20)">Назад</button><button :disabled="Math.max(hist.events.length,hist.local.length,hist.comments.length)<20" @click="loadHistory(20)">Далее</button></div></template>
    </div></dialog>
  </section>
</template>
<style scoped>
.state-chip.working{background:var(--info-bg);color:var(--info)}.state-chip.waiting{background:var(--panel-alt);color:var(--muted)}
.section-tabs{display:flex;gap:6px;flex-wrap:wrap;margin:0 0 12px}.section-tabs [aria-pressed=true]{background:var(--accent);color:var(--on-accent)}.section-dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px}.state-chip{display:inline-block;border-radius:5px;padding:1px 5px;margin-right:3px;background:var(--panel-alt)}.state-chip.completed{color:var(--success);background:var(--success-bg)}.state-chip.incomplete{color:var(--info);background:var(--info-bg)}.state-chip.unknown{color:var(--warning);background:var(--warning-bg)}.state-chip.new{color:var(--info);background:var(--info-bg)}.state-chip.overdue{color:var(--danger);background:var(--danger-bg)}.mobile-dates-extra{display:grid;grid-template-columns:1fr 1fr;gap:8px}.mobile-dates-extra div{display:grid;gap:3px}

.heading,.toolbar,.selection-bar,.pagination,.settings-sort,.dialog-actions,.detail-heading{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.heading{justify-content:space-between}.toolbar{background:var(--panel);border:1px solid var(--border);padding:8px;margin-bottom:8px}.toolbar label{font-size:12px;display:flex;gap:4px;align-items:center}.toolbar input{max-width:240px}.filters{flex:1 0 100%;font-size:13px}.filter-grid{display:flex;flex-wrap:wrap;gap:6px;padding-top:8px}.settings{background:var(--panel);border:1px solid var(--border);padding:12px;margin:8px 0}.column-list{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:5px;margin:8px 0;max-height:300px;overflow:auto}.column-setting{display:flex;align-items:center;gap:5px;font-size:12px}.column-setting label{flex:1}.column-setting input[type=number]{width:70px}.column-setting button{padding:4px 8px}.selection-bar{padding:8px;background:var(--accent-bg);margin-bottom:8px}.desktop-table{overflow:auto;max-height:calc(100vh - 230px);min-height:180px;border:1px solid var(--border);background:var(--panel)}table{border-collapse:separate;border-spacing:0;table-layout:fixed;font-size:12px}th,td{text-align:left;padding:5px 7px;border-right:1px solid var(--border-subtle);border-bottom:1px solid var(--border-subtle);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;line-height:20px}th{position:sticky;top:0;background:var(--panel-alt);z-index:2;position:sticky;vertical-align:middle}.sort-head{padding:0;background:none;border:0;font-size:12px;font-weight:600;white-space:nowrap;text-align:left;width:100%;overflow:hidden;text-overflow:ellipsis}.resize{position:absolute;right:0;top:0;bottom:0;width:6px;cursor:col-resize;touch-action:none}.resize:hover{background:var(--accent)}tbody tr:nth-child(even){background:var(--page)}tbody tr:hover{background:var(--accent-bg)}.group-row td{background:var(--panel-alt);font-weight:600}.absent{color:var(--muted);background:var(--panel-alt)!important}.chosen{background:var(--accent-bg)!important}.link{border:0;background:none;padding:0;color:var(--text);font:inherit;cursor:pointer;text-align:left;overflow:hidden;text-overflow:ellipsis;max-width:100%}.small{padding:2px 6px;font-size:12px}.pagination{margin-top:8px;font-size:13px}.pagination label{margin-left:auto}.mobile-list{display:none}.sr-only{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}dialog{border:1px solid var(--border);border-radius:var(--radius);width:min(95vw,440px);padding:16px;max-height:90vh;overflow:auto}dialog::backdrop{background:var(--overlay)}.dialog-form{display:grid;gap:10px}.dialog-form label{display:grid;gap:5px}.detail-dialog{width:min(95vw,900px)}.detail-heading{justify-content:space-between}.raw-fields,dl{display:grid;grid-template-columns:minmax(100px,1fr) 2fr;gap:4px 10px;font-size:13px}.raw-fields dt,dt{font-weight:600}.raw-fields dd,dd{margin:0;overflow-wrap:anywhere}.event{border-bottom:1px solid var(--border-subtle);padding:8px 0;overflow-wrap:anywhere}.event p{white-space:pre-wrap}.detail-dialog textarea{display:block;width:100%;min-height:70px;margin:8px 0}@media(max-width:700px){.desktop-table{display:none}.mobile-list{display:block}.toolbar{align-items:stretch}.toolbar>select,.toolbar>input{flex:1;max-width:100%;min-width:140px}.toolbar label{flex:1 1 45%;display:grid}.mobile-list article{background:var(--panel);border:1px solid var(--border);padding:8px;margin-bottom:6px;overflow-wrap:anywhere;font-size:13px}.mobile-top{display:flex;align-items:center;gap:8px}.mobile-top .muted{margin-left:auto}.mobile-dates{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin:8px 0}.mobile-dates div{display:grid;gap:3px}.mobile-dates small{color:var(--muted)}.mobile-group{background:var(--panel-alt);padding:6px;font-weight:600}.pagination label{margin-left:0}.column-list{grid-template-columns:1fr}.settings-sort{align-items:stretch}}

.toolbar,.settings,.desktop-table,.selection-bar,.mobile-list article{border-radius:var(--radius)}dialog{background:var(--panel);color:var(--text);box-shadow:var(--shadow)}.mobile-group{border-radius:var(--radius-sm)}.toolbar label:has(input[type=checkbox]){min-width:0}
 
.card-toolbar{display:flex;align-items:end;gap:8px;flex-wrap:wrap;margin:0 0 16px}.card-toolbar>input{flex:1;min-width:170px;width:auto}.card-toolbar label{display:grid;gap:4px;font-size:12px;color:var(--muted);min-width:0}.order-list{display:grid;gap:10px;min-width:0}.order-card{border:1px solid var(--border);border-left:4px solid var(--border);border-radius:var(--radius);background:var(--panel);overflow:hidden;min-width:0}.order-card.completed{border-color:var(--success)}.order-card.overdue{border-color:var(--danger)}.order-card.working{border-color:var(--warning)}.order-card.planned{border-color:var(--info)}.order-summary{display:grid;grid-template-columns:minmax(0,1fr) minmax(110px,auto) minmax(110px,auto) 18px;gap:16px;align-items:center;text-align:left;width:100%;border:0;background:transparent;padding:16px;white-space:normal}.order-summary:hover{background:var(--panel-alt)}.order-ident,.order-date{display:grid;gap:4px;min-width:0}.order-ident strong{font-size:15px}.order-ident span,.order-ident small,.order-date small{font-size:12px;color:var(--muted);overflow-wrap:anywhere}.order-date strong{font-size:21px;font-variant-numeric:tabular-nums;white-space:nowrap}.order-state{font-size:12px;color:var(--muted);font-weight:600}.completed .order-state{color:var(--success)}.overdue .order-state,.overdue .order-date strong{color:var(--danger)}.working .order-state{color:var(--warning)}.planned .order-state{color:var(--info)}.chevron{color:var(--muted);font-size:20px;text-align:right}.order-content{border-top:1px solid var(--border-subtle);padding:12px;display:grid;gap:8px}.order-actions{display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap}.product-card{border:1px solid var(--border-subtle);border-radius:var(--radius-sm);padding:10px;background:var(--page);min-width:0}.product-summary{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.product-name{flex:1;min-width:110px;display:grid;gap:3px;white-space:normal;overflow-wrap:anywhere}.product-name span{font-size:12px;color:var(--muted)}.product-date{font-variant-numeric:tabular-nums}.product-details{border-top:1px solid var(--border-subtle);margin-top:8px;padding-top:10px}.product-details small{color:var(--muted)}.dates{display:flex;gap:10px;flex-wrap:wrap;color:var(--muted);font-size:12px;margin:6px 0 10px}.order-card .state-chip{white-space:normal}
@media(max-width:700px){.card-toolbar>input{flex:1 1 70%;min-width:0}.card-toolbar label{flex:1 1 40%}.order-summary{grid-template-columns:minmax(0,1fr) auto 15px;gap:8px;padding:12px}.order-ident{grid-column:1}.order-date{grid-column:2;grid-row:1}.order-date strong{font-size:18px}.order-state{grid-column:1/3;grid-row:2}.chevron{grid-column:3;grid-row:1}.product-summary{gap:6px}.product-name{flex:1 1 55%}}
</style>
