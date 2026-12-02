<script setup lang="ts">
import {ref,computed,onMounted} from 'vue'
type Section={id:string,name:string,color:string,operations:string[]}
type Inventory={revision:number,sections:Section[],operations:string[],truncated:boolean}
const sections=ref<Section[]>([]),operations=ref<string[]>([]),revision=ref(0),busy=ref(false),error=ref(''),notice=ref(''),truncated=ref(false)
const unassigned=computed(()=>operations.value.filter(op=>!sections.value.some(s=>s.operations.includes(op))))
const allOps=computed(()=>Array.from(new Set([...operations.value,...sections.value.flatMap(s=>s.operations)])).sort((a,b)=>a.localeCompare(b,'ru')))
async function api(method='GET',body?:unknown){
  const r=await fetch('/api/settings/sections',{method,headers:body?{'Content-Type':'application/json'}:{},body:body?JSON.stringify(body):undefined})
  if(!r.ok)throw Error(r.status===409?'Настройки изменились. Обновите список.':r.status===507?'Недостаточно места для безопасной записи.':'Не удалось сохранить или получить участки.')
  return r.json()
}
async function load(){busy.value=true;error.value='';try{const v:Inventory=await api();sections.value=v.sections;revision.value=v.revision;operations.value=v.operations;truncated.value=v.truncated}catch(e){error.value=String(e)}finally{busy.value=false}}
function add(){sections.value.push({id:crypto.randomUUID(),name:'Новый участок',color:'#64748b',operations:[]})}
function move(i:number,d:number){const j=i+d;if(j<0||j>=sections.value.length)return;const [s]=sections.value.splice(i,1);sections.value.splice(j,0,s)}
function assign(op:string,id:string){for(const s of sections.value)s.operations=s.operations.filter(x=>x!==op);sections.value.find(s=>s.id===id)?.operations.push(op)}
async function save(){busy.value=true;error.value='';notice.value='';try{const v=await api('PUT',{revision:revision.value,sections:sections.value});revision.value=v.revision;sections.value=v.sections;notice.value='Участки сохранены'}catch(e){error.value=String(e)}finally{busy.value=false}}
onMounted(load)
</script>
<template>
  <section><h1>Производственные участки</h1><p class="muted">Операции распределяются по точным названиям из 1С. Удаление участка освобождает его операции, не удаляя заявки.</p>
    <p v-if="error" class="err" role="alert">{{error}}</p><p v-if="notice" role="status">{{notice}}</p>
    <div class="section-actions"><button :disabled="busy||sections.length>=24" @click="add">Добавить участок</button><button :disabled="busy" @click="load">Обновить</button><button class="primary" :disabled="busy" @click="save">Сохранить участки</button></div>
    <div v-for="(s,i) in sections" :key="s.id" class="section-card"><label>Название <input v-model="s.name" maxlength="100" required></label><label>Цвет <input type="color" v-model="s.color"></label><span>Операций: {{s.operations.length}}</span><button :disabled="i===0" @click="move(i,-1)" aria-label="Выше">↑</button><button :disabled="i===sections.length-1" @click="move(i,1)" aria-label="Ниже">↓</button><button @click="sections.splice(i,1)">Удалить</button></div>
    <h2>Операции из 1С</h2><p>Нераспределённых: {{unassigned.length}} <span v-if="truncated">· показаны первые 1000 названий</span></p>
    <div class="ops"><table><thead><tr><th>Операция</th><th>Участок</th></tr></thead><tbody><tr v-for="op in allOps" :key="op"><td>{{op}}</td><td><select :aria-label="'Участок для '+op" :value="sections.find(s=>s.operations.includes(op))?.id||''" @change="assign(op,($event.target as HTMLSelectElement).value)"><option value="">Не распределена</option><option v-for="s in sections" :key="s.id" :value="s.id">{{s.name}}</option></select></td></tr></tbody></table></div>
  </section>
</template>
<style scoped>
.section-actions,.section-card{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px}.section-card{border:1px solid var(--border);border-radius:var(--radius);background:var(--panel);padding:12px}.section-card label{display:flex;gap:6px;align-items:center}.section-card input[type=color]{width:48px;height:35px;padding:3px}.ops{overflow:auto;max-height:65vh}table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:8px;border-bottom:1px solid var(--border-subtle)}th{background:var(--panel-alt);position:sticky;top:0}


</style>
