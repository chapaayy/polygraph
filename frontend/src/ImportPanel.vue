<script setup lang="ts">
import {ref,onMounted,onUnmounted,computed} from 'vue'
const props=defineProps<{actor:string,canManageSources:boolean,sourcesOnly?:boolean}>()
const emit=defineEmits<{navigate:[tab:string]}>()
type Source={source_id:string,scope_id:string,name:string,scope_key:string,source_at:string|null}
type Job={id:string,actor:string,filename:string,state:string,source_at:string,coverage:string,error_code:string|null,cleanup_pending:boolean,created_at:string,revision:number|null,summary?:{rows:number,products:number,observations:number,counts:Record<string,number>}}
type Proposal={kind:string,date?:string,note?:string,candidates?:string[],reason?:string}
type Plan={proposal:Proposal,initial:boolean,local_plan:{kind:string,date:string|null,note:string|null}|null}
type Preview={token:string,status:string,errors:{code:string,sheet?:number,row?:number,product?:string}[],counts:Record<string,number>,rows:number,orders:number,products:number,observations:number,potential_duplicate_rows:number,requires_shrink_confirmation:boolean,plans:Record<string,Plan>,changes:Record<string,string[]>,details:Record<string,Record<string,{before:unknown[],after:unknown[]}>>,diff:Record<string,string[]>}
const sources=ref<Source[]>([]), history=ref<Job[]>([]), active=ref<Job|null>(null), preview=ref<Preview|null>(null)
const scope=ref(''), name=ref(''), scopeName=ref('Основная выгрузка'), sourceAt=ref(''), version=ref(''), coverage=ref('unknown')
const fileInput=ref<HTMLInputElement|null>(null)
const selected=ref<File|null>(null), error=ref(''), busy=ref(false), shrink=ref(false), choices=ref<Record<string,string>>({})
const offset=ref(0), progress=ref(0)
let timer:ReturnType<typeof setInterval>|undefined, alive=true, polling=false, uploadRequest:XMLHttpRequest|null=null
const pending=['uploading','queued','confirmed','applying']
const labels:Record<string,string>={uploading:'Загрузка',queued:'В очереди',preview:'Предпросмотр',confirmed:'Подтверждён',applying:'Применение',applied:'Принят',noop:'Без изменений',failed:'Ошибка',cancelled:'Отменён',expired:'Истёк'}
const diffs:Record<string,string>={new:'Новые',changed:'Изменились',unchanged:'Без изменений',returned:'Вернулись',missing:'Нет в полной выгрузке'}
const codes:Record<string,string>={preview_changed:'Данные изменились. Откройте свежий предпросмотр.',older:'Выгрузка старше принятой.',version_conflict:'Конфликт версии выгрузки.',import_busy:'Обработка занята. Повторите действие.',invalid_or_unsupported_xlsx:'Некорректная или неподдерживаемая книга Excel.',insufficient_storage:'Недостаточно места.',critical_mapping_conflict:'Конфликт исходных данных.',queue_full:'Очередь заполнена.',preview_expired:'Истёк срок предпросмотра.',upload_aborted:'Загрузка прервана.',confirm_plan_year:'Подтвердите неполные даты.',confirm_empty_or_shrunk:'Подтвердите уменьшение полной выгрузки.'}
function explain(code:string){return codes[code]||`Не удалось обработать выгрузку (код: ${code}).`}
function valueLabel(value:unknown):string{
  if(value===null||typeof value!=='object')return value===null?'—':String(value)
  const v=value as {kind?:string,value?:unknown,expression?:string}
  return v.value!==undefined?String(v.value):v.expression||'—'
}
function valuesLabel(values:unknown[]){return values.map(valueLabel).join(' · ')}
class ApiError extends Error{constructor(public code:string){super(explain(code))}}
async function api<T>(path:string,method='GET',body?:unknown):Promise<T>{
  const r=await fetch('/api/imports'+path,{method,headers:body===undefined?{}:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)})
  if(!r.ok){const v=await r.json().catch(()=>({detail:'HTTP '+r.status}));throw new ApiError(typeof v.detail==='string'?v.detail:'Проверьте параметры')}
  return r.json() as Promise<T>
}
function fail(e:unknown){error.value=e instanceof Error?e.message:'Сервис недоступен'}
async function loadSources(){sources.value=await api<Source[]>('/sources');if(!sources.value.some(s=>s.scope_id===scope.value))scope.value=sources.value[0]?.scope_id||''}
async function loadHistory(){history.value=await api<Job[]>('?limit=30&offset='+offset.value)}
async function createSource(){busy.value=true;error.value='';try{const s=await api<{scope_id:string}>('/sources','POST',{name:name.value,scope_key:scopeName.value});await loadSources();scope.value=s.scope_id;name.value=''}catch(e){fail(e)}finally{busy.value=false}}
function chooseFile(e:Event){selected.value=(e.target as HTMLInputElement).files?.[0]||null}
async function upload(){
  const file=selected.value,s=sources.value.find(x=>x.scope_id===scope.value)
  if(!file||!s||!sourceAt.value)return
  if(file.size>20*1024*1024||!file.size){error.value='Допустимый размер файла: до 20 MiB';return}
  busy.value=true;error.value='';progress.value=0;preview.value=null;active.value=null
  try{
    const query=new URLSearchParams({source:s.source_id,scope:s.scope_id,filename:file.name,source_at:sourceAt.value+':00+04:00',coverage:coverage.value})
    if(version.value)query.set('source_version',version.value)
    const result=await new Promise<Job>((resolve,reject)=>{
      const x=new XMLHttpRequest();uploadRequest=x
      x.open('POST','/api/imports/upload?'+query);x.setRequestHeader('Content-Type','application/octet-stream')
      x.upload.onprogress=e=>{if(e.lengthComputable)progress.value=Math.round(e.loaded*100/e.total)}
      x.onload=()=>{try{const v=JSON.parse(x.responseText);if(x.status===202)resolve(v);else reject(Error(explain(typeof v.detail==='string'?v.detail:'Ошибка загрузки')))}catch{reject(Error('HTTP '+x.status))}}
      x.onerror=()=>reject(Error('Связь потеряна'));x.onabort=()=>reject(Error('Загрузка отменена'));x.send(file)
    })
    active.value=result;selected.value=null;if(fileInput.value)fileInput.value.value='';await loadHistory()
  }catch(e){fail(e)}finally{uploadRequest=null;busy.value=false}
}
async function openJob(id:string){busy.value=true;error.value='';preview.value=null;choices.value={};shrink.value=false;try{active.value=await api<Job>('/'+id);if(active.value.state==='preview')await loadPreview()}catch(e){fail(e)}finally{busy.value=false}}
async function loadPreview(){
  if(!active.value)return
  const id=active.value.id
  for(let i=0;i<12;i++){
    if(!alive||active.value?.id!==id||active.value.state!=='preview')return
    try{
      const p=await api<Preview>('/'+id+'/preview')
      if(alive&&active.value?.id===id&&active.value.state==='preview'){preview.value=p;choices.value={};shrink.value=false;error.value=''}
      return
    }catch(e){
      if(!(e instanceof ApiError)||e.code!=='import_busy'||i===11)throw e
      await new Promise(resolve=>setTimeout(resolve,500))
    }
  }
}
async function poll(){
  if(!alive||polling||busy.value)return
  polling=true
  try{
    if(active.value&&pending.includes(active.value.state)){
      const old=active.value.state;active.value=await api<Job>('/'+active.value.id)
      if(active.value.state==='preview'&&old!=='preview'){await loadHistory();try{await loadPreview()}catch(e){fail(e)}}
      if(!pending.includes(active.value.state)){await loadHistory();await loadSources()}
    }else if(active.value?.cleanup_pending){
      const previous=active.value.state;active.value=await api<Job>('/'+active.value.id)
      if(previous==='preview'&&active.value.state!=='preview'){preview.value=null;await loadHistory()}
    }
  }catch(e){fail(e)}finally{polling=false}
}
const canConfirm=computed(()=>!!preview.value&&['apply','noop'].includes(preview.value.status)&&!preview.value.errors.length&&(!preview.value.requires_shrink_confirmation||shrink.value||preview.value.status==='noop'))
async function confirm(){if(!active.value||!preview.value||!canConfirm.value)return;busy.value=true;error.value='';try{active.value=await api<Job>('/'+active.value.id+'/confirm','POST',{token:preview.value.token,allow_shrink:shrink.value,choices:choices.value});preview.value=null;await loadHistory()}catch(e){fail(e)}finally{busy.value=false}}
async function cancel(){if(!active.value)return;busy.value=true;try{active.value=await api<Job>('/'+active.value.id+'/cancel','POST',{});preview.value=null;await loadHistory()}catch(e){fail(e)}finally{busy.value=false}}
async function page(delta:number){offset.value=Math.max(0,offset.value+delta);try{await loadHistory()}catch(e){fail(e)}}
function localDate(s:string){return new Date(s).toLocaleString('ru-RU',{timeZone:'Europe/Samara'})}
onMounted(async()=>{try{await loadSources();await loadHistory()}catch(e){fail(e)}if(alive)timer=setInterval(poll,2000)})
onUnmounted(()=>{alive=false;if(timer)clearInterval(timer);uploadRequest?.abort()})
</script>
<template>
  <section class="import-panel">
    <h1>{{props.sourcesOnly?'Источники выгрузок':'Импорт выгрузки 1С'}}</h1>
    <p v-if="error" role="alert" class="err">{{error}}</p>
    <details v-if="props.sourcesOnly&&props.canManageSources&&!sources.length" open><summary>Создать источник данных</summary>
      <form class="import-form" @submit.prevent="createSource"><label>Название<input v-model="name" required maxlength="200"></label><label>Набор выгрузки<input v-model="scopeName" required maxlength="200"></label><button :disabled="busy">Создать</button></form>
    </details>
    <details v-else-if="props.sourcesOnly&&props.canManageSources"><summary>Добавить источник</summary><form class="import-form" @submit.prevent="createSource"><label>Название<input v-model="name" required maxlength="200"></label><label>Набор<input v-model="scopeName" required maxlength="200"></label><button :disabled="busy">Создать</button></form></details>
    <div v-if="props.sourcesOnly" class="table-wrap"><table><thead><tr><th>Источник</th><th>Набор</th></tr></thead><tbody><tr v-for="s in sources" :key="s.scope_id"><td>{{s.name}}</td><td>{{s.scope_key}}</td></tr></tbody></table></div>
    <template v-else>
    <p v-if="!sources.length&&props.canManageSources"><button @click="emit('navigate','sources')">Настроить источник</button></p>
    <form class="import-form" @submit.prevent="upload">
      <label>Источник<select id="import-source" aria-label="Источник" v-model="scope" required><option value="" disabled>Выберите источник</option><option v-for="s in sources" :key="s.scope_id" :value="s.scope_id">{{s.name}} — {{s.scope_key}}</option></select></label>
      <label>Дата и время выгрузки (Самара)<input type="datetime-local" v-model="sourceAt" required step="60"></label>
      <label>Версия источника (необязательно)<input v-model="version" maxlength="200"></label>
      <label>Охват<select id="import-coverage" aria-label="Охват" v-model="coverage"><option value="unknown">Неизвестный</option><option value="partial">Частичный</option><option value="complete">Полный — отмечать отсутствие</option></select></label>
      <label>Файл Excel<input ref="fileInput" type="file" accept=".xlsx" @change="chooseFile" required></label>
      <button :disabled="busy||!selected||!scope">Загрузить</button>
    </form>
    <p class="hint">Дата выгрузки не равна дате загрузки. Отсутствие продукции не означает выполнение.</p>
    <div v-if="uploadRequest||busy&&progress>0" role="status">Загрузка {{progress}}% <button type="button" @click="uploadRequest?.abort()">Отменить передачу</button></div>
    <section v-if="active" class="job">
      <h2>{{active.filename}} — {{labels[active.state]||active.state}}</h2>
      <p v-if="active.error_code" role="alert">{{explain(active.error_code)}}</p>
      <p v-if="active.cleanup_pending&&['applied','noop','failed','cancelled','expired'].includes(active.state)">Очистка временных данных ожидает завершения.</p>
      <div class="actions"><button v-if="active.state==='preview'" :disabled="busy" @click="openJob(active.id)">Обновить предпросмотр</button><button v-if="['queued','preview','confirmed'].includes(active.state)" :disabled="busy" @click="cancel">Отменить импорт</button></div>
      <template v-if="preview">
        <p>Строк: {{preview.rows}} · Заявок: {{preview.orders}} · Продукции: {{preview.products}} · Наблюдений: {{preview.observations}} · Возможных дублей: {{preview.potential_duplicate_rows}}</p>
        <p v-if="preview.status!=='apply'" role="status">{{preview.status==='noop'?'Совпадает с принятой выгрузкой':explain(preview.status)}}</p>
        <details v-for="(n,k) in preview.counts" :key="k"><summary>{{diffs[String(k)]||k}}: {{n}}</summary><ul class="compact"><li v-for="id in preview.diff[String(k)]" :key="id">{{id}} <span v-if="preview.changes[id]">— {{preview.changes[id].join(', ')}}</span><details v-if="preview.details[id]"><summary>Значения до / после</summary><table><tbody><tr v-for="(d,field) in preview.details[id]" :key="field"><th>{{field}}</th><td>{{valuesLabel(d.before)}}</td><td>{{valuesLabel(d.after)}}</td></tr></tbody></table><small>Детали ограничены по объёму; исходные наблюдения сохраняются полностью.</small></details></li></ul></details>
        <ul v-if="preview.errors.length" class="err"><li v-for="(e,i) in preview.errors" :key="i">{{explain(e.code)}} {{e.product||''}} {{e.row?'строка '+e.row:''}}</li></ul>
        <details><summary>Сроки из Excel (уточнение после импорта)</summary><div class="table-wrap"><table><thead><tr><th>Номер</th><th>Из Excel</th><th>Текущий план</th></tr></thead><tbody><tr v-for="(p,k) in preview.plans" :key="k"><td>{{k}}</td><td>{{p.proposal.date||p.proposal.note||p.proposal.candidates?.join(' / ')||'Не определён'}}</td><td>{{p.local_plan?.date||p.local_plan?.note||(p.initial?'Уточнить в планировании':'Сохранить текущий')}}</td></tr></tbody></table></div></details>
        <label v-if="preview.requires_shrink_confirmation"><input type="checkbox" v-model="shrink"> Подтверждаю пустую или резко уменьшившуюся полную выгрузку.</label>
        <button :disabled="busy||!canConfirm" @click="confirm">Подтвердить импорт</button>
      </template>
      <div v-if="['applied','noop'].includes(active.state)" class="actions"><button @click="emit('navigate','production')">К заявкам</button><button @click="emit('navigate','planning')">К планированию</button></div>
    </section>
    <h2>История загрузок</h2><button @click="loadHistory().catch(fail)">Обновить</button>
    <div class="table-wrap"><table><thead><tr><th>Файл</th><th>Автор</th><th>Дата выгрузки</th><th>Охват</th><th>Состояние</th><th>Строки / позиции</th><th>Ревизия</th></tr></thead><tbody><tr v-for="j in history" :key="j.id"><td><button v-if="props.canManageSources||j.actor===props.actor" class="link" @click="openJob(j.id)">{{j.filename}}</button><span v-else>{{j.filename}}</span></td><td>{{j.actor}}</td><td>{{localDate(j.source_at)}}</td><td>{{({unknown:'Неизвестный',partial:'Частичный',complete:'Полный'} as Record<string,string>)[j.coverage]||'Неизвестный'}}</td><td>{{labels[j.state]||j.state}}<small v-if="j.error_code"> · {{explain(j.error_code)}}</small></td><td>{{j.summary?j.summary.rows+' / '+j.summary.products:'—'}}</td><td>{{j.revision??'—'}}</td></tr></tbody></table></div>
    <p v-if="!history.length">Загрузок пока нет.</p><div class="actions"><button :disabled="offset===0" @click="page(-30)">Назад</button><button :disabled="history.length<30" @click="page(30)">Далее</button></div>
    </template>
  </section>
</template>
<style scoped>
.import-panel,.job,.table-wrap,.compact,details{min-width:0;max-width:100%}.import-panel h2,.compact li{overflow-wrap:anywhere}.compact details{overflow:auto}.import-form label{min-width:0}.table-wrap{width:100%}
.import-panel h2{font-size:17px;margin:20px 0 8px}.import-form{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px;align-items:end;margin:12px 0}.import-form label{display:grid;gap:4px;font-size:13px}.import-form input,.import-form select{min-width:0;width:100%}.hint{color:var(--muted);font-size:13px}.err{color:var(--danger)}.job{border:1px solid var(--border);background:var(--panel);padding:12px;margin:16px 0}.actions{display:flex;gap:8px;flex-wrap:wrap;margin:8px 0}.table-wrap{overflow:auto;max-height:430px}table{border-collapse:collapse;width:100%;font-size:13px}th,td{text-align:left;padding:7px 9px;border-bottom:1px solid var(--border-subtle)}th{position:sticky;top:0;background:var(--panel-alt)}.link{border:0;background:none;color:var(--text);padding:0;text-align:left}.compact{max-height:180px;overflow:auto}details{margin:8px 0}summary{cursor:pointer}small{color:var(--muted)}
@media(max-width:600px){.import-form{grid-template-columns:minmax(0,1fr)}.job{padding:8px}.import-panel button{max-width:100%;white-space:normal}.import-form input[type=datetime-local]{min-inline-size:0;max-inline-size:100%}.import-form input[type=file]{min-inline-size:0;max-inline-size:100%}}

.job,.table-wrap{border-radius:var(--radius)}.table-wrap{background:var(--panel)}
</style>
