<script setup lang="ts">
import {ref,computed,onMounted,onUnmounted} from 'vue'
type FS={device:number,total:number,used:number,free:number,available:number,reserved_blocks_bytes:number,inode_total:number,inode_available:number,fs_type:string,reserve?:number,inode_reserve?:number,infrastructure_headroom?:number,allowed?:boolean,warning?:boolean}
type Amount={allocated:number,logical:number,inodes:number}
type Device={device:number,filesystem:FS,categories:Record<string,Amount>,project_allocated:number|null,known_allocated_estimate:number,system_other:number|null,discrepancy:number|null,status:string,before_after_equal:boolean}
type Audit={devices:Device[],coverage:{category:string,status:string,device?:number}[],errors:{category:string,error:string}[],entries:number,excluded_mounts:number,symlinks:number,cross_category_inodes:number,external_hardlinks:number,changed_inodes:number,measured_at:number,consistency:string}
type Policy={reserve_gib:number,temp_pool_mib:number,log_mib:number,log_files:number}
type Detail<T>={status:string,value?:T,error?:string}
type Host={status:string,allowed:boolean,measured_at?:number,details_at?:number,filesystems?:Record<string,FS>,policy?:Policy,policy_id?:string,policy_error?:string,policy_request_id?:string,refresh_id?:string,refresh_state?:string,history_status?:string,watcher?:{status:string,watch_count?:number,overflow_count?:number,event_count?:number,generation?:number},details?:{project_audit?:Detail<Audit>,pgdata?:Detail<Amount>,wal?:Detail<Amount>,postgres_sql?:Detail<Record<string,number>>,postgres_temp?:Detail<Amount>,journald?:Detail<Record<string,Detail<Amount>>>,caddy?:Detail<Amount>,layer_inventory?:Detail<Record<string,unknown>>,deleted_open?:Detail<{devices:Record<string,Amount>,status:string,permission_denied:number}>,log_settings?:Detail<{driver:string,max_size:string,max_file:string}[]>,docker_logs?:Detail<unknown>}}
type Group={category:string,state:string,n:number,allocated:number|null,logical:number|null,reserved_bytes:number|null,reserved_inodes:number|null}
type Obj={id:string,category:string,state:string,logical_bytes:number,allocated_bytes:number,remaining_bytes:number,remaining_inodes:number,updated_at:string,expires_at:string,error_code:string|null}
type HistoryPoint={at:number,filesystems:{device:number,total:number,used:number,available:number,inode_available:number,project:number|null,project_estimate:number|null,reserve:number,status:string}[]}
type Registry={groups:Group[],objects:Obj[],reserved_bytes:number,reserved_inodes:number,measured_at:number,control:{refresh_id:string|null,policy_id:string|null,policy_config:Policy|null},cleanup_history:{id:string,actor:string,category:string,created_at:string,result:Record<string,unknown>}[]}
type Data={host_guard:Host,registry_status:string,filesystem:FS|null,registry:Registry|null,history:{hourly:HistoryPoint[],daily:HistoryPoint[]}|null,history_status:string}
type Cleanup={category:string,status:string,count?:number,estimated_allocated?:number,items?:{id:string,state:string,reason:string}[],token:string|null}
type Recon=Record<string,{status:string,logical?:number,allocated?:number,unknown?:number,missing?:number,changed?:number,unknown_allocated?:number,unexplained?:number,examples?:string[],error?:string}>
const data=ref<Data|null>(null),reconcile=ref<Recon|null>(null),cleanup=ref<Cleanup|null>(null),cleanupResult=ref<Record<string,unknown>|null>(null)
const loading=ref(true),busy=ref(false),error=ref(''),notice=ref(''),policyNotice=ref(''),refreshId=ref(''),policyId=ref(''),selected=ref('uploads'),historyDevice=ref<number|null>(null),historyPeriod=ref<'hourly'|'daily'>('hourly')
const draft=ref<Policy|null>(null),dirty=ref(false),detailsOpen=ref(true)
let timer:ReturnType<typeof setTimeout>|null=null,alive=true,fetching=false
const labels:Record<string,string>={os:'Системный диск',storage:'Диск данных',deployment:'Развёртывание',docker:'Docker',containerd:'containerd',postgres:'PostgreSQL (PGDATA)',caddy:'Caddy / TLS',uploads:'Загрузки',import:'Импорт / staging',exports:'Экспорт',updater:'Обновление',cache:'Кэш',attachments:'Вложения',scheduled:'Плановые резервные копии',pre_update:'Предрелизные копии',logs:'Журналы проекта',system:'Служебные данные',structure:'Структура каталогов',config:'Конфигурация',releases:'Релизы',docker_logs:'Журналы Docker',shared_project:'Общие inode внутри проекта',unknown_storage:'Неизвестные данные',external_hardlinks:'Hardlinks вне границ проекта',unstable:'Изменившиеся inode'}
const states:Record<string,string>={measured:'Измерено',unverified_live:'Живой замер, сопоставимость не доказана',changed_during_scan:'Изменилось во время замера',incomplete:'Неполное покрытие',unavailable:'Недоступно',stale:'Устарело',busy:'Занято',error:'Ошибка',partial:'Частично',not_measured:'Не измерено',reserve_refused:'Недостаточный резерв',available:'Доступно',reserved:'Резервация',staging:'Запись',committed:'Временный объект',deleting:'Удаление',cleanup_pending:'Ожидает очистки'}
const name=(k:string)=>labels[k]||k
const state=(k:string)=>states[k]||k
function bytes(v:number|null|undefined){if(v===null||v===undefined||!Number.isFinite(v))return 'Не измерено';const abs=Math.abs(v);const units=['Б','KiB','MiB','GiB','TiB'];let i=0,n=abs;while(n>=1024&&i<units.length-1){n/=1024;i++}return (v<0?'−':'')+n.toLocaleString('ru-RU',{maximumFractionDigits:i===0?0:2})+' '+units[i]}
function num(v:number|null|undefined){return v===null||v===undefined?'—':Number(v).toLocaleString('ru-RU')}
function date(v:number|string|undefined){return v===undefined?'—':new Date(typeof v==='number'?v*1000:v).toLocaleString('ru-RU')}
const host=computed(()=>data.value?.host_guard)
const audit=computed(()=>host.value?.details?.project_audit?.value)
const reg=computed(()=>data.value?.registry)
const filesystems=computed(()=>{
  const by=new Map<number,{fs:FS,names:string[],audit:Device|null}>()
  for(const [k,v] of Object.entries(host.value?.filesystems||{})){
    const old=by.get(v.device);if(old){old.names.push(name(k));continue}
    by.set(v.device,{fs:v,names:[name(k)],audit:audit.value?.devices.find(x=>x.device===v.device)||null})
  }
  const live=data.value?.filesystem
  if(live){const old=by.get(live.device);if(old)old.fs={...old.fs,...live};else by.set(live.device,{fs:live,names:['Диск данных'],audit:null})}
  return [...by.values()]
})
const refreshing=computed(()=>!!refreshId.value&&!(host.value?.refresh_id===refreshId.value&&['complete','error'].includes(host.value.refresh_state||'')))
const pendingPolicy=computed(()=>!!policyId.value&&host.value?.policy_id!==policyId.value)
const policyFailed=computed(()=>pendingPolicy.value&&host.value?.policy_request_id===policyId.value&&!!host.value?.policy_error)
const historyRows=computed(()=>data.value?.history?.[historyPeriod.value]||[])
const chartRows=computed(()=>historyRows.value.flatMap(p=>{const f=p.filesystems.find(x=>x.device===historyDevice.value);return f?[{at:p.at,...f}]:[]}))
const chartPaths=computed(()=>{
  const rows=chartRows.value;if(!rows.length)return {used:'',free:'',project:''}
  const min=rows[0].at,max=rows[rows.length-1].at
  const path=(key:'used'|'available'|'project')=>{
    let result='',drawing=false
    for(const r of rows){const val=r[key];if(val===null||!r.total){drawing=false;continue}
      const x=12+(max===min?.5:(r.at-min)/(max-min))*576,y=116-100*val/r.total
      result+=(drawing?' L':' M')+x.toFixed(2)+' '+y.toFixed(2);drawing=true
    }return result
  };return {used:path('used'),free:path('available'),project:path('project')}
})
async function api<T>(url:string,method='GET',body?:unknown):Promise<T>{
  const r=await fetch('/api/storage'+url,{method,headers:body===undefined?{}:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)})
  if(!r.ok){const v=await r.json().catch(()=>({detail:'HTTP '+r.status}));throw Error(r.status===507?'Недостаточно места для безопасной операции':r.status===409?'Состояние изменилось или операция занята. Обновите данные.':typeof v.detail==='string'?v.detail:'Сервис недоступен')}
  return r.json() as Promise<T>
}
function fail(e:unknown){error.value=e instanceof Error?e.message:'Сервис недоступен'}
async function poll(){
  if(fetching||!alive)return;fetching=true
  try{
    const v=await api<Data>('/live')
    if(!alive)return
    data.value=v;const h=v.host_guard
    if(!dirty.value&&h.policy)draft.value={...h.policy}
    const c=v.registry?.control
    if(!policyId.value&&c?.policy_id&&c.policy_id!==h.policy_id){policyId.value=c.policy_id;if(c.policy_config)draft.value={...c.policy_config};dirty.value=true}
    if(c?.refresh_id&&(c.refresh_id!==h.refresh_id||h.refresh_state==='running'))refreshId.value=c.refresh_id
    if(historyDevice.value===null)historyDevice.value=v.filesystem?.device??filesystems.value[0]?.fs.device??null
    if(policyId.value&&h.policy_id===policyId.value&&h.policy){policyId.value='';dirty.value=false;draft.value={...h.policy!};policyNotice.value='Политика хоста применена'}
    if(refreshId.value&&h.refresh_id===refreshId.value&&['complete','error'].includes(h.refresh_state||'')){
      refreshId.value='';notice.value=h.refresh_state==='complete'?'Независимый замер завершён':'Замер завершён с ошибкой. Проверьте диагностику.'
      try{reconcile.value=await api<Recon>('/reconcile')}catch(e){fail(e)}
    }
  }catch(e){if(alive)fail(e)}finally{fetching=false;loading.value=false;if(alive){if(timer)clearTimeout(timer);timer=setTimeout(poll,5000)}}
}
async function refresh(){
  busy.value=true;error.value='';notice.value=''
  try{const r=await api<{id:string}>('/refresh','POST');refreshId.value=r.id;await poll()}catch(e){fail(e)}finally{busy.value=false}
}
async function savePolicy(){
  if(!draft.value||!host.value?.policy_id)return;busy.value=true;error.value='';policyNotice.value=''
  try{const r=await api<{id:string,unchanged?:boolean}>('/policy','POST',{config:draft.value,expected:host.value.policy_id,replace_pending:policyFailed.value?policyId.value:null});policyId.value=r.unchanged?'':r.id;if(r.unchanged)dirty.value=false;policyNotice.value=r.unchanged?'Настройки не изменились':'Запрос передан независимому Storage Guard';await poll()}catch(e){fail(e)}finally{busy.value=false}
}
async function previewCleanup(){
  busy.value=true;error.value='';cleanupResult.value=null
  try{cleanup.value=await api<Cleanup>('/cleanup?'+new URLSearchParams({category:selected.value}))}catch(e){fail(e)}finally{busy.value=false}
}
async function applyCleanup(){
  if(!cleanup.value?.token)return;busy.value=true;error.value=''
  try{cleanupResult.value=await api('/cleanup','POST',{category:cleanup.value.category,token:cleanup.value.token});cleanup.value=null;reconcile.value=await api<Recon>('/reconcile');await poll()}catch(e){cleanup.value=null;fail(e)}finally{busy.value=false}
}
async function runReconcile(){busy.value=true;error.value='';try{reconcile.value=await api<Recon>('/reconcile')}catch(e){fail(e)}finally{busy.value=false}}
function pct(v:number,total:number){return total>0?100*v/total:0}
onMounted(poll)
onUnmounted(()=>{alive=false;if(timer)clearTimeout(timer)})
</script>
<template>
  <section class="storage-panel">
    <div class="top"><div><h1>Хранилище</h1><p class="muted">Общий учёт проекта и VPS. Личных дисковых квот нет.</p></div><button class="primary" :disabled="busy||refreshing" @click="refresh">{{refreshing?'Обновление данных…':'Обновить показатели'}}</button></div>
    <p v-if="loading" role="status">Загрузка показателей…</p><p v-if="error" class="err" role="alert">{{error}}</p><p v-if="notice" role="status">{{notice}}</p><p v-if="policyNotice" role="status">{{policyNotice}}</p>
    <template v-if="data">
      <p class="guard" :class="{warn:!host?.allowed}"><strong>{{host?.allowed?'Защитный резерв доступен':'Новые тяжёлые записи ограничены'}}</strong> · {{state(host?.status||'unavailable')}} · замер {{date(host?.measured_at)}}. <span v-if="host?.policy_error">Ошибка применения настроек: {{host.policy_error}}</span></p>
      <article v-for="d in filesystems" :key="d.fs.device" class="fs">
        <div class="top"><strong>{{d.names.join(' / ')}}</strong><span class="muted">{{d.fs.fs_type}} · {{bytes(d.fs.total)}}</span></div>
        <div class="bar" v-if="d.audit?.project_allocated!==null&&d.audit?.project_allocated!==undefined&&d.audit.system_other!==null&&d.audit.discrepancy===null">
          <div class="system" :style="{width:pct(d.audit.system_other,d.audit.filesystem.total)+'%'}"></div><div class="project" :style="{width:pct(d.audit.project_allocated,d.audit.filesystem.total)+'%'}"></div><div class="free" :style="{width:pct(d.audit.filesystem.available,d.audit.filesystem.total)+'%'}"></div>
        </div>
        <div class="bar" v-else><div class="unknown" :style="{width:pct(d.fs.total-d.fs.available,d.fs.total)+'%'}"></div><div class="free" :style="{width:pct(d.fs.available,d.fs.total)+'%'}"></div></div>
        <div class="legend"><span><i class="system"></i>Система / прочее <b>{{bytes(d.audit?.system_other)}}</b></span><span><i class="project"></i>Полиграфия <b>{{bytes(d.audit?.project_allocated)}}</b></span><span><i class="free"></i>Свободно <b>{{bytes(d.audit?.project_allocated!=null&&d.audit.system_other!=null?d.audit.filesystem.available:d.fs.available)}}</b></span></div>
        <p class="muted" v-if="d.audit?.project_allocated==null||d.audit?.system_other==null">Серый штрихованный участок — занятое и недоступное место без доказанного разделения. Известная оценка проекта: {{bytes(d.audit?.known_allocated_estimate)}}.</p>
        <p class="muted" v-else>Оценочная полоса по независимому замеру {{date(audit?.measured_at)}}; {{state(d.audit.status)}}. Системная часть включает недоступные резервные блоки ФС.</p>
        <dl class="metrics"><div><dt>Свободно сейчас</dt><dd>{{bytes(d.fs.available)}}</dd></div><div><dt>Защитный резерв</dt><dd>{{bytes(d.fs.reserve)}}</dd></div><div><dt>Доступные inode</dt><dd>{{num(d.fs.inode_available)}} / {{num(d.fs.inode_total)}}</dd></div><div><dt>Резерв inode</dt><dd>{{num(d.fs.inode_reserve)}}</dd></div><div><dt>Недоступные блоки ФС</dt><dd>{{bytes(d.fs.reserved_blocks_bytes)}}</dd></div><div><dt>Запас PostgreSQL</dt><dd>{{bytes(d.fs.infrastructure_headroom)}}</dd></div></dl>
        <p v-if="d.audit?.discrepancy!=null" class="err">Расхождение: {{bytes(d.audit.discrepancy)}}. Разделение не подтверждено.</p>
      </article>
      <p v-if="!filesystems.length">Показатели файловых систем недоступны.</p>
      <details :open="detailsOpen" @toggle="detailsOpen=($event.target as HTMLDetailsElement).open"><summary>Подробная разбивка расходов</summary>
        <p class="muted">Физический замер {{date(audit?.measured_at)}}. Логический объём не складывается с физическим. PostgreSQL уже включает WAL и индексы.</p>
        <div v-for="d in audit?.devices||[]" :key="d.device" class="table-wrap"><table><thead><tr><th>Категория · ФС {{d.device}}</th><th>Выделено блоков</th><th>Логический размер</th><th>Inode</th></tr></thead><tbody><tr v-for="(v,k) in d.categories" :key="k"><td>{{name(String(k))}}</td><td>{{bytes(v.allocated)}}</td><td>{{bytes(v.logical)}}</td><td>{{num(v.inodes)}}</td></tr></tbody></table></div>
        <h3>PostgreSQL — внутри PGDATA, не прибавлять повторно</h3><dl class="metrics"><div><dt>PGDATA (физически)</dt><dd>{{bytes(host?.details?.pgdata?.value?.allocated)}}</dd></div><div><dt>WAL (физически)</dt><dd>{{bytes(host?.details?.wal?.value?.allocated)}}</dd></div><div><dt>База (SQL)</dt><dd>{{bytes(host?.details?.postgres_sql?.value?.database_bytes)}}</dd></div><div><dt>Индексы (SQL)</dt><dd>{{bytes(host?.details?.postgres_sql?.value?.index_bytes)}}</dd></div><div><dt>Temp сейчас (физически)</dt><dd>{{bytes(host?.details?.postgres_temp?.value?.allocated)}}</dd></div><div><dt>Temp с момента сброса статистики</dt><dd>{{bytes(host?.details?.postgres_sql?.value?.temp_bytes_since_reset)}}</dd></div><div><dt>WAL с момента сброса статистики</dt><dd>{{bytes(host?.details?.postgres_sql?.value?.wal_bytes_since_reset)}}</dd></div></dl>
        <h3>Системные журналы (весь хост, не прибавлять к проекту)</h3><dl class="metrics"><div><dt>Постоянный journald</dt><dd>{{bytes(host?.details?.journald?.value?.persistent?.value?.allocated)}}</dd></div><div><dt>Runtime journald</dt><dd>{{bytes(host?.details?.journald?.value?.runtime?.value?.allocated)}}</dd></div></dl>
        <h3>Docker / общие слои</h3><p class="muted">Размер общих слоёв не приписывается целиком проекту. Идентификаторы слоёв и логические размеры writable layers — диагностика, не физические байты.</p>
        <pre v-if="host?.details?.layer_inventory">{{host.details.layer_inventory}}</pre>
      </details>
      <details open><summary>Активные резервации и временные объекты</summary>
        <p>Обещанный рост: <b>{{bytes(reg?.reserved_bytes)}}</b> · inode: <b>{{num(reg?.reserved_inodes)}}</b> · {{state(data.registry_status)}} · {{date(reg?.measured_at)}}.</p>
        <p class="muted">Это ещё не записанные байты. Фактически выделенные блоки уже входят в использование диска. Наличие lease в БД не доказывает активного читателя — блокировка проверяется отдельно.</p>
        <div class="table-wrap"><table><thead><tr><th>Категория</th><th>Состояние</th><th>Объекты</th><th>Физически</th><th>Логически</th><th>Резерв</th><th>Inode</th></tr></thead><tbody><tr v-for="g in reg?.groups||[]" :key="g.category+g.state"><td>{{name(g.category)}}</td><td>{{state(g.state)}}</td><td>{{g.n}}</td><td>{{bytes(g.allocated)}}</td><td>{{bytes(g.logical)}}</td><td>{{bytes(g.reserved_bytes)}}</td><td>{{num(g.reserved_inodes)}}</td></tr></tbody></table></div>
        <details><summary>Последние 100 записей реестра</summary><div class="table-wrap"><table><thead><tr><th>ID</th><th>Категория</th><th>Состояние</th><th>Резерв</th><th>Истекает</th></tr></thead><tbody><tr v-for="o in reg?.objects||[]" :key="o.id"><td>{{o.id.slice(0,8)}}</td><td>{{name(o.category)}}</td><td>{{state(o.state)}} {{o.error_code||''}}</td><td>{{bytes(o.remaining_bytes)}}</td><td>{{date(o.expires_at)}}</td></tr></tbody></table></div></details>
      </details>
      <details open><summary>История использования</summary><p class="muted">{{state(data.history_status)}}. До 168 почасовых и 30 дневных снимков; пропуски не заполняются выдуманными значениями.</p>
        <div class="actions"><select v-model="historyDevice" aria-label="Диск истории"><option v-for="d in filesystems" :key="d.fs.device" :value="d.fs.device">{{d.names.join(' / ')}}</option></select><select v-model="historyPeriod" aria-label="Период истории"><option value="hourly">По часам</option><option value="daily">По дням</option></select></div>
        <svg v-if="chartRows.length" class="history-chart" viewBox="0 0 600 128" role="img" aria-label="История занятых, свободных и относимых к проекту блоков"><line v-for="y in [16,41,66,91,116]" :key="y" x1="12" :y1="y" x2="588" :y2="y" stroke="#ddd"/><path :d="chartPaths.used" stroke="#727983" fill="none" stroke-width="2"/><path :d="chartPaths.free" stroke="#269456" fill="none" stroke-width="2"/><path :d="chartPaths.project" stroke="#346ccb" fill="none" stroke-width="2"/></svg><p v-else>История пока не накоплена.</p>
        <p v-if="chartRows.length" class="muted">{{date(chartRows[0].at)}} — {{date(chartRows[chartRows.length-1].at)}} · {{chartRows.length}} замеров. Серый — занято, синий — относимый проект, зелёный — доступно.</p>
        <details><summary>Точные значения истории</summary><div class="table-wrap"><table><thead><tr><th>Время</th><th>Занято</th><th>Полиграфия</th><th>Свободно</th><th>Inode</th></tr></thead><tbody><tr v-for="r in chartRows.slice().reverse()" :key="r.at"><td>{{date(r.at)}}</td><td>{{bytes(r.used)}}</td><td>{{bytes(r.project)}}</td><td>{{bytes(r.available)}}</td><td>{{num(r.inode_available)}}</td></tr></tbody></table></div></details>
      </details>
      <details open><summary>Лимиты и защитный резерв</summary>
        <fieldset v-if="draft" :disabled="busy||(pendingPolicy&&!policyFailed)" @input="dirty=true"><div class="fields"><label>Резерв, GiB<input v-model.number="draft.reserve_gib" type="number" min="5" max="1024" aria-label="Защитный резерв"></label><label>Временный пул, MiB<input v-model.number="draft.temp_pool_mib" type="number" min="32" max="512" aria-label="Временный пул"></label><label>Журнал, MiB на файл<input v-model.number="draft.log_mib" type="number" min="1" max="10" aria-label="Размер журнала"></label><label>Файлов на контейнер<input v-model.number="draft.log_files" type="number" min="1" max="3" aria-label="Число журналов"></label></div><p class="muted">Резерв не ниже 10% ёмкости. Уменьшение пула блокирует новые записи, не удаляет действующие. Журналы применяются при следующем контролируемом пересоздании контейнеров, без автоматического перезапуска.</p><button @click="savePolicy" :disabled="!dirty">Сохранить лимиты</button></fieldset>
        <p v-if="pendingPolicy" role="status">{{policyFailed?'Не удалось применить запрос. Измените настройки и сохраните снова.':'Ожидается применение политики хоста…'}}</p><p>Действующая политика: {{host?.policy?JSON.stringify(host.policy):'Не измерено'}}</p>
        <p>Фактические настройки журналов (по контейнерам):</p><div v-if="host?.details?.log_settings?.value" class="table-wrap"><table><thead><tr><th>Драйвер</th><th>Размер</th><th>Количество</th></tr></thead><tbody><tr v-for="(l,i) in host.details.log_settings.value" :key="i"><td>{{l.driver}}</td><td>{{l.max_size||'—'}}</td><td>{{l.max_file||'—'}}</td></tr></tbody></table></div><p v-else class="muted">Не измерено.</p>
      </details>
      <details open><summary>Безопасная очистка</summary><p class="muted">Только известные просроченные объекты и незавершённые intents без активной блокировки. БД, резервные копии, релизы и неизвестные файлы не удаляются этим действием.</p><div class="actions"><select v-model="selected" aria-label="Категория очистки" @change="cleanup=null;cleanupResult=null"><option v-for="k in ['uploads','import','exports','cache']" :key="k" :value="k">{{name(k)}}</option></select><button :disabled="busy" @click="previewCleanup">Предпросмотр очистки</button></div>
        <div v-if="cleanup"><p v-if="cleanup.status==='busy'">Категория занята — очистка невозможна.</p><template v-else><p>Объектов: {{cleanup.count}} · оценка: {{bytes(cleanup.estimated_allocated)}}.</p><div class="table-wrap"><table><tbody><tr v-for="i in cleanup.items" :key="i.id"><td>{{i.id.slice(0,8)}}</td><td>{{state(i.state)}}</td><td>{{i.reason==='expired'?'Истёк TTL':'Незавершённая операция'}}</td></tr></tbody></table></div><button :disabled="busy||!cleanup.count" @click="applyCleanup">Подтвердить очистку</button></template></div>
        <div v-if="cleanupResult" role="status">Удалено: {{cleanupResult.deleted}} · ошибок: {{cleanupResult.errors}} · изменение доступного места: {{bytes(Number(cleanupResult.available_delta))}}. Это изменение ФС за операцию, не гарантированно только результат удаления.</div>
        <details><summary>История ручной очистки</summary><p v-for="e in reg?.cleanup_history||[]" :key="e.id">{{date(e.created_at)}} · {{e.actor}} · {{name(e.category)}} · {{e.result}}</p></details>
      </details>
      <details><summary>Диагностика и независимая сверка</summary>
        <p>Проверено записей: {{num(audit?.entries)}} · вложенных точек монтирования исключено: {{num(audit?.excluded_mounts)}} · общих inode: {{num(audit?.cross_category_inodes)}} · внешних hardlinks: {{num(audit?.external_hardlinks)}} · изменившихся inode: {{num(audit?.changed_inodes)}}.</p>
        <p v-for="(e,i) in audit?.errors||[]" :key="i" class="err">{{name(e.category)}}: {{e.error}}</p>
        <button :disabled="busy" @click="runReconcile">Сверить реестр с каталогами</button><div v-if="reconcile" class="table-wrap"><table><thead><tr><th>Категория</th><th>Состояние</th><th>Неизвестные</th><th>Отсутствуют</th><th>Изменены</th><th>Расхождение</th></tr></thead><tbody><tr v-for="(r,k) in reconcile" :key="k"><td>{{name(String(k))}}</td><td>{{state(r.status)}}</td><td>{{num(r.unknown)}}</td><td>{{num(r.missing)}}</td><td>{{num(r.changed)}}</td><td>{{bytes(r.unexplained)}}</td></tr></tbody></table></div>
        <h3>Удалённые, но открытые файлы (весь хост)</h3><p class="muted">Не прибавлять к использованию ФС повторно.</p><pre>{{host?.details?.deleted_open||'Не измерено'}}</pre>
        <h3>Watcher</h3><p>{{state(host?.watcher?.status||'unavailable')}} · наблюдений: {{num(host?.watcher?.watch_count)}} · событий: {{num(host?.watcher?.event_count)}} · переполнений очереди: {{num(host?.watcher?.overflow_count)}}. Watcher — сигнал к независимой сверке, не счётчик байтов.</p>
        <h3>Покрытие замера</h3><pre>{{audit?.coverage||'Не измерено'}}</pre>
      </details>
    </template>
  </section>
</template>
<style scoped>
.storage-panel{max-width:1250px;margin:auto}.top,.actions{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}.top h1{margin:0}.top p{margin:3px 0}.guard{padding:9px 12px;background:var(--success-bg);border:1px solid var(--success)}.guard.warn{background:var(--warning-bg);border-color:var(--warning)}.fs{padding:14px;background:var(--panel);border:1px solid var(--border);margin:10px 0}.bar{height:20px;display:flex;overflow:hidden;border-radius:4px;margin:12px 0 9px;background:var(--panel-alt)}.system{background:#9299a3}.project{background:#346ccb}.free{background:#269456}.unknown{background:repeating-linear-gradient(45deg,#aeb3ba,#aeb3ba 5px,#d2d5d9 5px,#d2d5d9 10px)}.legend{display:flex;gap:20px;flex-wrap:wrap;font-size:13px}.legend span{display:flex;align-items:center;gap:6px}.legend i{width:11px;height:11px;border-radius:2px}.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:12px 0}.metrics dt{font-size:12px;color:var(--muted)}.metrics dd{font-weight:600;margin:3px 0}.storage-panel details{border:1px solid var(--border);padding:12px;background:var(--panel);margin:10px 0}.storage-panel details details{padding:8px;margin:8px 0}.storage-panel summary{font-weight:600;cursor:pointer}.table-wrap{overflow:auto;margin:8px 0}table{border-collapse:collapse;width:100%;font-size:13px;white-space:nowrap}th,td{padding:6px 9px;text-align:left;border-bottom:1px solid var(--border-subtle)}th{background:var(--panel-alt);color:var(--muted)}.fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}.fields label{display:grid;gap:4px;font-size:13px}.fields input{width:100%}fieldset{border:0;padding:8px 0;margin:0;min-width:0}.history-chart{display:block;width:100%;max-height:180px}.actions{justify-content:flex-start}.storage-panel pre{font-size:12px;background:var(--panel-alt);padding:8px;max-height:220px;overflow:auto}@media(max-width:600px){.legend{display:grid;gap:6px}.fs{padding:10px}.metrics{grid-template-columns:1fr 1fr}.storage-panel details{padding:9px}.fields{grid-template-columns:1fr 1fr}}

.guard,.fs,.storage-panel details,.storage-panel pre{border-radius:var(--radius)}
</style>
