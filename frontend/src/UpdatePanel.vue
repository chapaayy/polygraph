<script setup lang="ts">
import {ref,computed,onMounted,onUnmounted} from 'vue'
type Offer={sha:string,checked_at:number,published_at:string|null,update:boolean,reason?:string}
type Receipt={operation_id:string,old:string|null,target:string|null,phase:string,error:string|null,finished_at:number,backup:string|null,writes_opened:boolean}
type Host={phase:string,current?:string,previous?:string,target?:string,available?:Offer|null,request_id?:string,error?:string,backup?:string,writes_opened?:boolean,updated_at?:number,history:Receipt[]}
type Data={host:Host,current:string|null,request:{request_id:string|null,action:string}|null}
const data=ref<Data|null>(null),pending=ref(''),busy=ref(false),error=ref(''),notice=ref(''),offline=ref(false),confirmed=ref(false)
const terminal=['idle','checked','success','rolled_back','failed','forward_required','recovery_required']
const labels:Record<string,string>={idle:'Ожидание',checking:'Проверка обновлений',checked:'Версия проверена',preparing:'Подготовка релиза',building:'Сборка образов',closing:'Завершение активных операций',backup:'Защищённая резервная копия',cloning:'Изолированная копия БД',migrating:'Миграции',swapping:'Переключение базы и релиза',starting:'Запуск и проверка сервисов',validated:'Проверки пройдены',opening:'Открытие записи',success:'Успешно',rolled_back:'Безопасный возврат',failed:'Ошибка',forward_required:'Требуется восстановление вперёд',recovery_required:'Требуется ручная диагностика',unavailable:'Служба недоступна'}
const label=(s:string)=>labels[s]||s
const running=computed(()=>!!pending.value||!!data.value&&!terminal.includes(data.value.host.phase)||!!(data.value?.request?.request_id&&data.value.request.request_id!==data.value.host.request_id))
const blocked=computed(()=>running.value||busy.value||offline.value||['forward_required','recovery_required','unavailable'].includes(data.value?.host.phase||'unavailable'))
let timer:ReturnType<typeof setTimeout>|null=null,alive=true,fetching=false
const fmt=(n:number|undefined)=>n?new Date(n*1000).toLocaleString('ru-RU'):'—'
const short=(v:string|null|undefined)=>v?v.slice(0,12):'—'
async function api<T>(url:string,method='GET',body?:unknown):Promise<T>{
  const r=await fetch('/api/updates'+url,{method,headers:body===undefined?{}:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)})
  if(!r.ok)throw Error(r.status===409?'Версия изменилась или служба занята':r.status===507?'Недостаточно места':'Ошибка '+r.status)
  return r.json() as Promise<T>
}
function fail(e:unknown){error.value=e instanceof Error?e.message:'Сервис недоступен'}
async function poll(){
  if(!alive||fetching)return;fetching=true
  try{
    const v=await api<Data>('');if(!alive)return;data.value=v;offline.value=false
    if(pending.value&&v.host.request_id===pending.value&&terminal.includes(v.host.phase)){
      pending.value='';notice.value=label(v.host.phase)
    }
  }catch(e){if(alive){offline.value=true;if(!running.value)fail(e)}}finally{fetching=false;if(alive){if(timer)clearTimeout(timer);timer=setTimeout(poll,5000)}}
}
async function request(action:'check'|'apply'){
  if(action==='apply'&&(!confirmed.value||!data.value?.host.available?.sha))return
  busy.value=true;error.value='';notice.value=''
  try{
    const r=await api<{id:string}>('/'+action,'POST',action==='apply'?{release:data.value!.host.available!.sha}:undefined)
    pending.value=r.id;confirmed.value=false;notice.value='Запрос передан независимой службе';await poll()
  }catch(e){fail(e)}finally{busy.value=false}
}
onMounted(poll);onUnmounted(()=>{alive=false;if(timer)clearTimeout(timer)})
</script>
<template>
  <section class="updates">
    <div class="top"><h1>Обновления</h1><button :disabled="blocked" @click="request('check')">Проверить обновления</button></div>
    <p class="muted">Updater работает на хосте независимо от сайта. Во время переключения связь может временно пропасть; статус продолжит обновляться после восстановления связи.</p>
    <p v-if="error" class="err" role="alert">{{error}}</p><p v-if="notice" role="status">{{notice}}</p>
    <p v-if="offline" role="status">Связь с приложением отсутствует. Последний подтверждённый этап показан ниже, это не означает завершение обновления.</p>
    <template v-if="data">
      <dl class="facts"><div><dt>Установленная версия</dt><dd><code>{{short(data.host.current||data.current)}}</code></dd></div><div><dt>Доступная версия</dt><dd><code>{{data.host.available?.reason==='no_release'||data.host.available?.reason==='installed_ahead'?'—':short(data.host.available?.sha)}}</code></dd></div><div><dt>Последняя проверка</dt><dd>{{fmt(data.host.available?.checked_at)}}</dd></div><div><dt>Предыдущая версия</dt><dd><code>{{short(data.host.previous)}}</code></dd></div></dl>
      <p class="phase" role="status"><strong>{{label(data.host.phase)}}</strong> · {{fmt(data.host.updated_at)}} <span v-if="data.host.error" class="err">{{data.host.error}}</span></p>
      <p v-if="data.host.backup">Защищённая предрелизная копия: <code>{{data.host.backup}}</code></p>
      <p v-if="data.host.writes_opened" class="muted">Запись разрешена или граница открытия пройдена. Автоматический откат БД запрещён.</p>
      <div v-if="data.host.available?.update&&data.host.available.sha!==data.host.current" class="install"><label><input v-model="confirmed" type="checkbox" :disabled="blocked"> Подтверждаю установку проверенного релиза и временный режим обслуживания</label><button class="primary" :disabled="blocked||!confirmed" @click="request('apply')">Установить обновление</button></div>
      <p v-else-if="data.host.available?.reason==='no_release'">Нет опубликованного проверенного релиза.</p>
      <p v-else-if="data.host.available?.reason==='installed_ahead'">Установленная версия новее опубликованного релиза; понижение версии недоступно.</p>
      <p v-else-if="data.host.available&&!data.host.available.update">Установлена актуальная версия.</p>
      <p v-if="['forward_required','recovery_required'].includes(data.host.phase)" class="err">Автоматические повторные попытки остановлены. Нужна диагностика владельцем VPS через независимый CLI. Не восстанавливайте старую БД поверх новых данных.</p>
      <h2>История обновлений</h2><div class="table-wrap"><table><thead><tr><th>Время</th><th>Версия</th><th>Состояние</th><th>Ошибка</th></tr></thead><tbody><tr v-for="e in data.host.history.slice().reverse()" :key="e.operation_id"><td>{{fmt(e.finished_at)}}</td><td>{{short(e.old)}} → {{short(e.target)}}</td><td>{{label(e.phase)}}</td><td>{{e.error||'—'}}</td></tr></tbody></table></div>
    </template>
  </section>
</template>
<style scoped>
.updates{max-width:1100px;margin:auto}.top,.install{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}.facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;padding:12px;background:var(--panel);border:1px solid var(--border)}.facts dt{color:var(--muted);font-size:12px}.facts dd{margin:4px 0;font-weight:600}.phase,.install{padding:10px 12px;border:1px solid var(--border);background:var(--panel)}.table-wrap{overflow:auto;background:var(--panel);border:1px solid var(--border)}table{width:100%;border-collapse:collapse;font-size:13px}th,td{text-align:left;padding:9px;border-bottom:1px solid var(--border-subtle);white-space:nowrap}th{background:var(--panel-alt)}

.facts,.phase,.install,.table-wrap{border-radius:var(--radius)}
</style>
