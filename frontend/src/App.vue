<script setup lang="ts">
import {ref,onMounted,computed} from 'vue'
import ImportPanel from './ImportPanel.vue'
import ProductionPanel from './ProductionPanel.vue'
import AccountsPanel from './AccountsPanel.vue'
import RulesPanel from './RulesPanel.vue'
type Session={authenticated:boolean,actor:string,display_name:string,role:string,permissions:string[]}
const username=ref(''),password=ref(''), session=ref<Session|null>(null),loading=ref(true),error=ref(''),busy=ref(false)
const tab=ref('production'),state=ref(''),storage=ref<Record<string,unknown>|null>(null)
const authenticated=computed(()=>!!session.value)
const permits=(p:string)=>session.value?.permissions.includes(p)??false
async function check(){
  try{
    const r=await fetch('/api/session')
    if(r.ok){session.value=await r.json();tab.value='production'}
    else session.value=null
  }catch{error.value='Сервис недоступен'}finally{loading.value=false}
}
async function refresh(){
  state.value='Проверка…'
  try{
    const r=await fetch('/api/ready');state.value=r.ok?'Система доступна':'Система временно недоступна'
    const s=await fetch('/api/storage');storage.value=s.ok?await s.json():null
  }catch{state.value='Связь с сервером потеряна';storage.value=null}
}
async function login(){
  busy.value=true;error.value=''
  try{
    const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:username.value||null,password:password.value})})
    if(r.ok)await check();else error.value=r.status===429?'Слишком много попыток':'Не удалось войти'
  }catch{error.value='Сервис недоступен'}finally{password.value='';busy.value=false}
}
async function logout(){
  try{const r=await fetch('/api/logout',{method:'POST'});if(r.ok){session.value=null;storage.value=null}}
  catch{error.value='Не удалось выйти'}
}
function switchTab(t:string){tab.value=t;if(t==='system')void refresh()}
onMounted(check)
</script>
<template>
  <header class="topbar"><strong>Полиграфия</strong><nav v-if="authenticated" class="tabs">
    <button @click="switchTab('production')" :aria-pressed="tab==='production'">Производство</button>
    <button v-if="permits('import')" @click="switchTab('import')" :aria-pressed="tab==='import'">Импорт</button>
    <button v-if="permits('admin')" @click="switchTab('accounts')" :aria-pressed="tab==='accounts'">Сотрудники</button>
    <button v-if="permits('admin')" @click="switchTab('rules')" :aria-pressed="tab==='rules'">Правила обработки</button>
    <button v-if="permits('admin')" @click="switchTab('system')" :aria-pressed="tab==='system'">Система</button>
  </nav><div v-if="session" class="user"><span>{{session.display_name}}</span><button @click="logout">Выйти</button></div></header>
  <main>
    <p v-if="loading">Загрузка…</p>
    <form class="login" v-else-if="!authenticated" @submit.prevent="login">
      <h1>Вход</h1><label for="username">Логин</label><input id="username" v-model="username" autocomplete="username" placeholder="admin" maxlength="64">
      <label for="password">Пароль</label><input id="password" v-model="password" type="password" autocomplete="current-password" maxlength="256" required>
      <button :disabled="busy" type="submit">Войти</button>
    </form>
    <template v-else-if="session">
      <ProductionPanel v-if="tab==='production'" :can-plan="permits('plan')" :can-export="permits('export')" :is-admin="permits('admin')"/>
      <ImportPanel v-else-if="tab==='import'&&permits('import')" :actor="session.actor" :can-manage-sources="permits('admin')"/>
      <AccountsPanel v-else-if="tab==='accounts'&&permits('admin')"/>
      <RulesPanel v-else-if="tab==='rules'&&permits('admin')"/>
      <section v-else-if="tab==='system'&&permits('admin')"><h1>Состояние системы</h1><p role="status">{{state}}</p><button @click="refresh">Обновить показатели</button>
        <p v-if="!storage">Показатели пока недоступны.</p><details v-else><summary>Диагностика хранилища</summary><pre>{{storage}}</pre></details>
      </section>
    </template>
    <p v-if="error" role="alert">{{error}}</p>
  </main>
</template>
<style>
*{box-sizing:border-box}body{margin:0;font:14px system-ui;color:#20242a;background:#f8f9fa}.topbar{display:flex;align-items:center;gap:18px;padding:8px 16px;background:white;border-bottom:1px solid #d5d9de;flex-wrap:wrap}.topbar strong{font-size:17px}.user{margin-left:auto;display:flex;gap:8px;align-items:center}.user span{font-size:13px}main{max-width:1800px;margin:12px auto;padding:0 12px}.login{max-width:340px;display:grid;gap:12px;margin:40px auto}h1{font-size:20px;margin:8px 0 14px}h2{font-size:17px}button,input,select,textarea{font:inherit;padding:7px 9px;border:1px solid #b9c0c8;border-radius:4px;background:white;min-width:0}button{cursor:pointer}button:disabled{opacity:.5;cursor:default}pre{white-space:pre-wrap;overflow-wrap:anywhere}button:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible{outline:2px solid #316cc9;outline-offset:1px}.tabs{display:flex;gap:4px;flex-wrap:wrap}.tabs button{border:0}.tabs [aria-pressed=true]{background:#e8effb;color:#194b91}select{max-width:100%}label{cursor:default}input[type=checkbox]{accent-color:#316cc9}button.primary{color:white;background:#2c61ac;border-color:#2c61ac}.err{color:#a22626}.muted{color:#67717b;font-size:12px}@media(max-width:700px){.topbar{gap:8px;padding:8px}.tabs{order:3;flex:1 0 100%;overflow:auto;flex-wrap:nowrap}.user span{max-width:120px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}main{padding:0 8px}}
</style>
