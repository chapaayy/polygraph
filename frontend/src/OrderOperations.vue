<script setup lang="ts">
import {ref,onMounted,onUnmounted} from 'vue'
type Cell={kind:string,value?:unknown,cached?:Cell}
type Observation={sheet:string,row:number,fields:{label:string,cell:Cell}[]}
const props=defineProps<{scope:string,product:string,projection:string}>()
const rows=ref<Observation[]>([]),total=ref(0),loading=ref(false),error=ref('')
const controller=new AbortController()
function value(c?:Cell):string{if(!c)return '—';if(c.kind==='formula')return value(c.cached);return c.value==null?'—':String(c.value)}
function field(o:Observation,label:string){return value(o.fields.find(f=>f.label===label)?.cell)}
async function load(more=false){
  if(loading.value)return
  loading.value=true;error.value=''
  try{
    const q=new URLSearchParams({scope:props.scope,projection:props.projection,offset:String(more?rows.value.length:0),limit:'10'})
    const r=await fetch('/api/production/'+props.product+'/observations?'+q,{signal:controller.signal})
    if(!r.ok)throw Error('Не удалось загрузить операции.')
    const result=await r.json() as {observations:Observation[],total:number}
    rows.value=more?[...rows.value,...result.observations]:result.observations;total.value=result.total
  }catch(e){if(!controller.signal.aborted)error.value=e instanceof Error?e.message:'Не удалось загрузить операции.'}finally{loading.value=false}
}
onMounted(()=>load())
onUnmounted(()=>controller.abort())
</script>
<template>
  <section class="operations" aria-label="Операции продукции">
    <strong>Операции <span v-if="total" class="muted">· {{total}}</span></strong>
    <p v-if="error" role="alert" class="err">{{error}} <button class="small" @click="load()">Повторить</button></p>
    <div v-for="o in rows" :key="o.sheet+':'+o.row" class="operation"><span>{{field(o,'Операция')}}</span><span class="muted">{{field(o,'Статус операции')}}</span></div>
    <p v-if="loading" role="status" class="muted">Загрузка операций…</p>
    <p v-else-if="!rows.length&&!error" class="muted">Нет операций.</p>
    <button v-if="rows.length<total&&!loading" class="small" @click="load(true)">Показать ещё операции</button>
  </section>
</template>
<style scoped>
.operations{display:grid;gap:6px;margin-bottom:12px}.operation{display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;border-bottom:1px solid var(--border-subtle);padding:6px 0;overflow-wrap:anywhere}.operation span{min-width:0}
</style>
