<script setup lang="ts">
import {ref,computed,onMounted,onUnmounted} from 'vue'
type Policy={revision:number,enabled:boolean,hour_utc:number,keep:number}
type Copy={id:string,created_at:number,bytes:number,sha256:string,verified:boolean,verification_seconds:number,release:string,kind:string}
type Event={operation_id:string,action:string,status:string,error:string|null,finished_at:number,backup_id?:string,actor?:string,result:{id?:string,seconds?:number}|null}
type Data={host:{status:string,request_id?:string,error?:string,history:Event[],finished_at?:number,action?:string},copies:Copy[],inventory_status:string,policy:Policy|null,request:{request_id:string|null,action:string}|null}
const data=ref<Data|null>(null),draft=ref<Policy|null>(null),dirty=ref(false),busy=ref(false),error=ref(''),notice=ref(''),pending=ref('')
let timer:ReturnType<typeof setTimeout>|null=null,alive=true,fetching=false
const running=computed(()=>!!pending.value||data.value?.host.status==='running'||!!(data.value?.request?.request_id&&data.value.request.request_id!==data.value.host.request_id))
const fmt=(n:number)=>new Date(n*1000).toLocaleString('ru-RU')
const size=(n:number)=>(n/1024**2).toLocaleString('ru-RU',{maximumFractionDigits:2})+' MiB'
const labels:Record<string,string>={idle:'Ожидание',running:'Выполняется',success:'Успешно',failed:'Ошибка',unavailable:'Недоступно'}
const label=(s:string)=>labels[s]||s
function lastCheck(id:string){return data.value?.host.history.slice().reverse().find(e=>e.action==='verify'&&(e.backup_id===id||e.result?.id===id))}
async function api<T>(url:string,method='GET',body?:unknown):Promise<T>{
  const r=await fetch('/api/backups'+url,{method,headers:body===undefined?{}:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)})
  if(!r.ok)throw Error(r.status===409?'Операция уже выполняется или настройки изменились':r.status===507?'Недостаточно места':'Ошибка '+r.status)
  return r.json() as Promise<T>
}
function fail(e:unknown){error.value=e instanceof Error?e.message:'Сервис недоступен'}
async function poll(){
  if(!alive||fetching)return;fetching=true
  try{
    const v=await api<Data>('');if(!alive)return;data.value=v
    if(!dirty.value&&v.policy)draft.value={...v.policy}
    if(pending.value&&v.host.request_id===pending.value&&['success','failed'].includes(v.host.status)){
      pending.value='';notice.value=v.host.status==='success'?'Операция завершена':'Операция завершилась ошибкой: '+(v.host.error||'неизвестно')
    }
  }catch(e){if(alive)fail(e)}finally{fetching=false;if(alive){if(timer)clearTimeout(timer);timer=setTimeout(poll,5000)}}
}
async function request(action:'create'|'verify',id?:string){
  busy.value=true;error.value='';notice.value=''
  try{const r=await api<{id:string}>('/'+action,'POST',id?{id}:undefined);pending.value=r.id;notice.value='Запрос передан независимой службе';await poll()}catch(e){fail(e)}finally{busy.value=false}
}
async function save(){
  if(!draft.value)return;busy.value=true;error.value=''
  try{await api('/policy','PUT',draft.value);dirty.value=false;notice.value='Политика сохранена';await poll()}catch(e){fail(e)}finally{busy.value=false}
}
onMounted(poll);onUnmounted(()=>{alive=false;if(timer)clearTimeout(timer)})
</script>
<template>
  <section class="backup">
    <div class="top"><h1>Резервные копии</h1><button class="primary" :disabled="busy||running" @click="request('create')">{{running?'Операция выполняется…':'Создать резервную копию'}}</button></div>
    <p class="muted">Полные зашифрованные копии. Ключ восстановления хранится отдельно и доступен только владельцу VPS через root. Без ключа скачанный архив не восстановить.</p>
    <p v-if="error" class="err" role="alert">{{error}}</p><p v-if="notice" role="status">{{notice}}</p>
    <template v-if="data">
      <p>Состояние службы: <strong>{{label(data.host.status)}}</strong> <span v-if="data.host.error" class="err">{{data.host.error}}</span></p>
      <p v-if="data.inventory_status!=='available'" class="err">Список копий недоступен. Это не означает, что копий нет.</p>
      <div v-else class="table-wrap"><table><thead><tr><th>Дата</th><th>Размер</th><th>Релиз</th><th>Проверка</th><th>Действия</th></tr></thead><tbody>
      <tr v-for="(c,i) in data.copies" :key="c.id"><td>{{fmt(c.created_at)}}<small v-if="i===0">Последняя созданная</small></td><td>{{size(c.bytes)}}</td><td>{{c.release.slice(0,8)}}</td><td><span>{{c.verified?'Изолированное восстановление успешно':'Не проверено'}}</span><small>{{c.verification_seconds}} с</small><small v-if="lastCheck(c.id)" :class="{err:lastCheck(c.id)?.status==='failed'}">Повторная проверка: {{label(lastCheck(c.id)!.status)}} · {{fmt(lastCheck(c.id)!.finished_at)}} {{lastCheck(c.id)?.error||''}}</small></td><td><button :disabled="busy||running" @click="request('verify',c.id)">Проверить</button> <a :href="'/api/backups/'+c.id+'/download'">Скачать</a><details><summary>SHA-256</summary><code>{{c.sha256}}</code></details></td></tr>
      </tbody></table><p v-if="!data.copies.length">Полных копий пока нет.</p></div>
      <h2>Расписание и хранение</h2><fieldset v-if="draft" :disabled="busy||running" @input="dirty=true"><label><input v-model="draft.enabled" type="checkbox"> Автоматически каждый день</label><label>Час UTC <input v-model.number="draft.hour_utc" type="number" min="0" max="23"></label><label>Хранить копий <input v-model.number="draft.keep" type="number" min="1" max="3"></label><button :disabled="!dirty" @click="save">Сохранить политику</button></fieldset>
      <p class="muted">Ротация удаляет только известные проверенные архивы после проверки целостности и не удаляет последнюю валидную копию. Предрелизные копии защищены отдельно. Локальная копия на том же диске не защищает от потери VPS; скачивайте архив и храните ключ отдельно.</p>
      <h2>Последние операции</h2><div class="table-wrap"><table><thead><tr><th>Время</th><th>Операция</th><th>Результат</th></tr></thead><tbody><tr v-for="e in data.host.history.slice().reverse()" :key="e.operation_id"><td>{{fmt(e.finished_at)}}</td><td>{{e.action==='create'?'Создание':'Проверка'}} · {{e.result?.id?.slice(0,8)||e.operation_id.slice(0,8)}}</td><td>{{label(e.status)}} {{e.error||''}}</td></tr></tbody></table></div>
    </template>
  </section>
</template>
<style scoped>
.backup{max-width:1200px;margin:auto}.top{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}.table-wrap{overflow:auto;background:var(--panel);border:1px solid var(--border)}table{width:100%;border-collapse:collapse;font-size:13px}th,td{text-align:left;padding:9px;border-bottom:1px solid var(--border-subtle);white-space:nowrap}th{background:var(--panel-alt)}small{display:block;color:var(--muted)}fieldset{display:flex;gap:14px;align-items:center;flex-wrap:wrap;border:1px solid var(--border);background:var(--panel);padding:12px}input[type=number]{width:75px}code{overflow-wrap:anywhere;white-space:normal}

.table-wrap,fieldset{border-radius:var(--radius)}
</style>
