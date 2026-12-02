<script setup lang="ts">
import {ref,onMounted,onUnmounted,computed} from 'vue'
const props=defineProps<{actor:string,isAdmin:boolean}>()
const emit=defineEmits<{navigate:[tab:string]}>()
type Job={id:string,actor:string,filename:string,order_name:string|null,state:string,source_at:string,error_code:string|null,cleanup_pending:boolean,created_at:string,summary?:{orders:number,order_counts?:{new:number,changed:number,unchanged:number}}}
const history=ref<Job[]>([]),active=ref<Job|null>(null),file=ref<File|null>(null),name=ref(''),day=ref(today()),input=ref<HTMLInputElement|null>(null)
const busy=ref(false),error=ref(''),progress=ref(0),drag=ref(false),offset=ref(0)
let alive=true,polling=false,timer:ReturnType<typeof setInterval>|undefined,uploadRequest:XMLHttpRequest|null=null
const pending=['uploading','queued','confirmed','applying']
const running=computed(()=>!!active.value&&pending.includes(active.value.state))
const successful=computed(()=>!!active.value&&['applied','noop'].includes(active.value.state))
const labels:Record<string,string>={uploading:'Загрузка',queued:'Обработка',preview:'Ожидает отмены старого импорта',confirmed:'Обработка',applying:'Обработка',applied:'Принят',noop:'Без изменений',failed:'Ошибка',cancelled:'Отменён',expired:'Истёк'}
const codes:Record<string,string>={older:'Наряд старше последнего принятого. Проверьте дату.',version_conflict:'Конфликт данных наряда. Повторите загрузку.',ambiguous_import_source:'В системе несколько независимых источников. Администратору необходимо определить единый источник перед импортом.',invalid_or_unsupported_xlsx:'Файл Excel повреждён или имеет неподдерживаемый формат.',insufficient_storage:'Недостаточно места для импорта.',critical_mapping_conflict:'В Excel обнаружены противоречивые номера продукции или заявок.',queue_full:'Очередь заполнена. Повторите позже.',import_busy:'Обработка занята. Повторите действие.',upload_aborted:'Загрузка прервана.',retry_limit:'Не удалось обработать наряд после повторных попыток.',restore_interrupted:'Обработка была прервана восстановлением. Загрузите файл заново.',upload_size:'Допустимый размер файла — до 20 МиБ.'}
function explain(code:string){return codes[code]||'Не удалось обработать наряд. Проверьте файл и повторите загрузку.'}
function today(){const parts=new Intl.DateTimeFormat('en-CA',{timeZone:'Europe/Samara',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date());return ['year','month','day'].map(k=>parts.find(p=>p.type===k)?.value).join('-')}
function dateLabel(s:string){return new Date(s).toLocaleDateString('ru-RU',{timeZone:'Europe/Samara'})}
function timeLabel(s:string){return new Date(s).toLocaleString('ru-RU',{timeZone:'Europe/Samara'})}
function jobName(j:Job){return j.order_name||j.filename}
async function api<T>(path:string,method='GET'):Promise<T>{
  const r=await fetch('/api/imports'+path,{method})
  if(!r.ok){const v=await r.json().catch(()=>({}));throw Error(explain(typeof v.detail==='string'?v.detail:''))}
  return r.json() as Promise<T>
}
function fail(e:unknown){error.value=e instanceof Error?e.message:'Сервис недоступен'}
async function loadHistory(){history.value=await api<Job[]>('?limit=30&offset='+offset.value)}
function select(f:File|null){error.value='';if(!f)return;if(!/\.xlsx$/i.test(f.name)||!f.size||f.size>20*1024*1024){error.value='Выберите файл XLSX размером до 20 МиБ.';return}file.value=f;if(!name.value.trim())name.value=f.name.replace(/\.xlsx$/i,'')}
function drop(e:DragEvent){drag.value=false;if(!busy.value&&!running.value)select(e.dataTransfer?.files[0]||null)}
async function upload(){
  const f=file.value;if(!f||!name.value.trim()||!day.value||busy.value||running.value)return
  busy.value=true;error.value='';progress.value=0;active.value=null
  try{
    const query=new URLSearchParams({filename:f.name,order_name:name.value.trim(),order_date:day.value})
    active.value=await new Promise<Job>((resolve,reject)=>{
      const x=new XMLHttpRequest();uploadRequest=x;x.open('POST','/api/imports/upload?'+query);x.setRequestHeader('Content-Type','application/octet-stream')
      x.upload.onprogress=e=>{if(e.lengthComputable)progress.value=Math.round(e.loaded*100/e.total)}
      x.onload=()=>{try{const v=JSON.parse(x.responseText);if(x.status===202)resolve(v);else reject(Error(explain(typeof v.detail==='string'?v.detail:'')))}catch{reject(Error('Не удалось загрузить файл'))}}
      x.onerror=()=>reject(Error('Связь потеряна'));x.onabort=()=>reject(Error('Загрузка отменена'));x.send(f)
    })
    file.value=null;if(input.value)input.value.value='';name.value='';offset.value=0;await loadHistory()
  }catch(e){if(alive)fail(e)}finally{uploadRequest=null;busy.value=false}
}
async function poll(){
  if(!alive||polling||busy.value)return;polling=true
  try{
    if(active.value&&(running.value||active.value.cleanup_pending)){const id=active.value.id;const job=await api<Job>('/'+id);if(alive&&active.value?.id===id)active.value=job}
    if(history.value.some(j=>pending.includes(j.state))||active.value)await loadHistory()
  }catch(e){if(alive)fail(e)}finally{polling=false}
}
async function openJob(j:Job){if(busy.value||running.value||(!props.isAdmin&&j.actor!==props.actor))return;try{active.value=await api<Job>('/'+j.id);error.value=''}catch(e){fail(e)}}
async function cancel(){if(!active.value||busy.value)return;busy.value=true;try{active.value=await api<Job>('/'+active.value.id+'/cancel','POST');await loadHistory()}catch(e){fail(e)}finally{busy.value=false}}
async function page(delta:number){offset.value=Math.max(0,offset.value+delta);try{await loadHistory()}catch(e){fail(e)}}
onMounted(async()=>{try{await loadHistory();const current=history.value.find(j=>j.actor===props.actor&&pending.includes(j.state));if(current)await openJob(current)}catch(e){fail(e)}if(alive)timer=setInterval(poll,2000)})
onUnmounted(()=>{alive=false;if(timer)clearInterval(timer);uploadRequest?.abort()})
</script>
<template>
  <section class="import-panel">
    <h1>Импорт нарядов</h1>
    <p class="muted">Загрузите Excel, укажите название и дату наряда.</p>
    <p v-if="error" role="alert" class="shell-alert">{{error}}</p>
    <form class="import-form" @submit.prevent="upload">
      <label class="drop" :class="{drag}" @dragover.prevent="drag=true" @dragleave.prevent="drag=false" @drop.prevent="drop">
        <input ref="input" type="file" accept=".xlsx" aria-label="Файл Excel" :disabled="busy||running" @change="select(($event.target as HTMLInputElement).files?.[0]||null)">
        <strong>{{file?.name||'Выберите или перетащите Excel-файл'}}</strong><span>Формат XLSX · до 20 МиБ</span>
      </label>
      <label>Название наряда<input v-model="name" maxlength="200" required placeholder="Например, Наряд на печать" :disabled="busy||running"></label>
      <label>Дата наряда<input v-model="day" type="date" required :disabled="busy||running"></label>
      <button class="primary" :disabled="busy||running||!file||!name.trim()||!day">Импортировать</button>
    </form>
    <div v-if="busy&&progress>0" class="job" role="status">Загрузка {{progress}}% <button type="button" @click="uploadRequest?.abort()">Отменить передачу</button></div>
    <section v-if="active" class="job" aria-live="polite">
      <h2>{{jobName(active)}} — {{labels[active.state]||'Обработка'}}</h2>
      <p v-if="running"><span class="btn-spinner" aria-hidden="true"></span> Проверяем и сохраняем наряд.</p>
      <p v-if="active.error_code" role="alert" class="err">{{explain(active.error_code)}}</p>
      <div v-if="successful&&active.summary" class="counts">
        <span v-for="[key,label] in ([['new','Добавлено'],['changed','Обновлено'],['unchanged','Без изменений']] as const)" :key="key"><strong>{{active.summary.order_counts?.[key]??'—'}}</strong>{{label}}</span>
      </div>
      <p v-if="successful&&active.summary" class="muted">Заявок в наряде: {{active.summary.orders}}</p>
      <div class="actions">
        <button v-if="successful" class="primary" @click="emit('navigate','production')">К заявкам</button>
        <button v-if="['queued','preview','confirmed'].includes(active.state)" :disabled="busy" @click="cancel">Отменить импорт</button>
      </div>
    </section>
    <div class="heading"><h2>История нарядов</h2><button class="small" @click="loadHistory().catch(fail)">Обновить</button></div>
    <div class="table-wrap">
      <table><thead><tr><th>Название</th><th>Дата наряда</th><th>Время загрузки</th><th>Сотрудник</th><th>Заявок</th><th>Результат</th></tr></thead>
      <tbody><tr v-for="j in history" :key="j.id"><td><button v-if="props.isAdmin||j.actor===props.actor" class="link" :disabled="busy||running" @click="openJob(j)">{{jobName(j)}}</button><span v-else>{{jobName(j)}}</span></td><td>{{dateLabel(j.source_at)}}</td><td>{{timeLabel(j.created_at)}}</td><td>{{j.actor}}</td><td>{{j.summary?.orders??'—'}}</td><td>{{labels[j.state]||'Обработка'}}</td></tr></tbody></table>
      <p v-if="!history.length" class="empty">Наряды пока не загружены.</p>
    </div>
    <div v-if="offset||history.length===30" class="actions"><button :disabled="offset===0" @click="page(-30)">Назад</button><button :disabled="history.length<30" @click="page(30)">Далее</button></div>
  </section>
</template>
<style scoped>
.import-panel{max-width:100%;min-width:0}.import-form,.job,.table-wrap{border:1px solid var(--border);border-radius:var(--radius);background:var(--panel)}.import-form{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,1fr) auto;gap:14px;padding:20px;align-items:end;margin:16px 0}.import-form label{display:grid;gap:6px;min-width:0;font-size:13px}.import-form input{width:100%;min-width:0}.drop{position:relative;grid-column:1/-1;text-align:center;padding:32px 12px;border:1px dashed var(--border);border-radius:var(--radius);background:var(--panel-alt);cursor:pointer;overflow-wrap:anywhere}.drop:hover,.drop.drag,.drop:focus-within{border-color:var(--accent)}.drop input{position:absolute;inset:0;opacity:0;cursor:pointer;height:100%}.drop span{color:var(--muted);font-size:12px}.job{padding:20px;margin:16px 0}.job h2{overflow-wrap:anywhere}.counts{display:flex;flex-wrap:wrap;gap:24px;margin:12px 0}.counts span{display:grid;color:var(--muted);font-size:12px}.counts strong{font-size:24px;color:var(--text)}.actions,.heading{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:12px 0}.heading{justify-content:space-between}.heading h2{margin:0}.table-wrap{overflow:auto;max-height:520px;max-width:100%}table{width:100%;border-collapse:collapse;font-size:13px}th,td{text-align:left;padding:10px 12px;border-bottom:1px solid var(--border-subtle);white-space:nowrap}th{position:sticky;top:0;background:var(--panel-alt)}.link{border:0;background:none;color:var(--text);padding:0;text-align:left;white-space:normal}.empty{padding:32px;text-align:center;color:var(--muted);margin:0}
@media(max-width:700px){.import-form{grid-template-columns:minmax(0,1fr);padding:14px}.job{padding:14px}.drop{padding:24px 12px}}
</style>
