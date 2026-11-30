<script setup lang="ts">
import {ref,onMounted} from 'vue'
import ImportPanel from './ImportPanel.vue'
const password=ref(''), authenticated=ref(false), loading=ref(true), error=ref(''), busy=ref(false)
const tab=ref('import')
const state=ref(''), storage=ref<Record<string,unknown>|null>(null)
async function check(){
  try{authenticated.value=(await fetch('/api/session')).ok;if(authenticated.value)await refresh()}
  catch{error.value='Сервис недоступен'}finally{loading.value=false}
}
async function refresh(){
  state.value='Проверка…'
  try{
    const r=await fetch('/api/ready')
    state.value=r.ok?'Система доступна':'Система временно недоступна'
    const s=await fetch('/api/storage')
    if(s.ok)storage.value=await s.json();else storage.value=null
  }catch{state.value='Связь с сервером потеряна';storage.value=null}
}
async function login(){
  busy.value=true;error.value=''
  try{
    const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password:password.value})})
    if(r.ok){authenticated.value=true;await refresh()}else error.value=r.status===429?'Слишком много попыток':'Не удалось войти'
  }catch{error.value='Сервис недоступен'}finally{password.value='';busy.value=false}
}
async function logout(){
  try{const r=await fetch('/api/logout',{method:'POST'});if(r.ok){authenticated.value=false;storage.value=null}}
  catch{error.value='Не удалось выйти'}
}
onMounted(check)
</script>
<template>
  <header><strong>Полиграфия</strong><button v-if="authenticated" @click="logout">Выйти</button></header>
  <main>
    <p v-if="loading">Загрузка…</p>
    <form class="login" v-else-if="!authenticated" @submit.prevent="login">
      <h1>Вход</h1><label for="password">Пароль администратора</label>
      <input id="password" v-model="password" type="password" autocomplete="current-password" maxlength="256" required>
      <button :disabled="busy" type="submit">Войти</button>
    </form>
    <template v-else><nav class="tabs"><button @click="tab='import'" :aria-pressed="tab==='import'">Импорт</button><button @click="tab='system'" :aria-pressed="tab==='system'">Система</button></nav><ImportPanel v-if="tab==='import'"/><section v-else><h1>Состояние системы</h1><p role="status">{{ state }}</p><button @click="refresh">Обновить показатели</button>
      <p v-if="!storage">Показатели пока недоступны.</p>
      <details v-else><summary>Диагностика хранилища</summary><pre>{{ storage }}</pre></details>
    </section></template>
    <p v-if="error" role="alert">{{error}}</p>
  </main>
</template>
<style>
*{box-sizing:border-box}body{margin:0;font:15px system-ui;color:#20242a;background:#f8f9fa}header{display:flex;justify-content:space-between;align-items:center;padding:12px 20px;background:white;border-bottom:1px solid #ddd}main{max-width:1400px;margin:24px auto;padding:0 16px}form.login{max-width:340px;display:grid;gap:12px;margin:40px auto}h1{font-size:22px}button,input{font:inherit;padding:9px 12px;border:1px solid #aaa;border-radius:5px;background:white}button{cursor:pointer}button:disabled{opacity:.5}pre{white-space:pre-wrap;overflow-wrap:anywhere}button:focus-visible,input:focus-visible{outline:2px solid #316cc9}
.tabs{display:flex;gap:6px;margin-bottom:16px}.tabs [aria-pressed=true]{background:#e8effb;border-color:#7593c1}select{font:inherit;padding:8px;max-width:100%}button:focus-visible,select:focus-visible{outline:2px solid #316cc9}</style>
