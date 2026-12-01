<script setup lang="ts">
import {ref,onMounted,computed} from 'vue'
import ImportPanel from './ImportPanel.vue'
import ProductionPanel from './ProductionPanel.vue'
import AccountsPanel from './AccountsPanel.vue'
import RulesPanel from './RulesPanel.vue'
import StoragePanel from './StoragePanel.vue'
import BackupPanel from './BackupPanel.vue'
import UpdatePanel from './UpdatePanel.vue'
import UiIcon from './UiIcon.vue'
import SectionsPanel from './SectionsPanel.vue'
import './map-tokens.css'
type Session={authenticated:boolean,actor:string,display_name:string,role:string,permissions:string[]}
const username=ref(''),password=ref(''), session=ref<Session|null>(null),loading=ref(true),error=ref(''),busy=ref(false)
const tab=ref('production'),collapsed=ref(false),drawer=ref(false)
const adminTabs=[['accounts','Сотрудники'],['system','Хранилище'],['backup','Резервные копии'],['updates','Обновления']]
const settingsTabs=[['rules','Правила обработки'],['sources','Источники выгрузок'],['sections','Производственные участки']]
const nav=[{id:'production',label:'Заявки',icon:'photos',permission:''},{id:'planning',label:'Планирование',icon:'queue',permission:''},{id:'import',label:'Импорт',icon:'references',permission:'import'},{id:'export',label:'Экспорт',icon:'results',permission:'export'},{id:'rules',label:'Настройки',icon:'settings',permission:'admin'},{id:'accounts',label:'Администрирование',icon:'users',permission:'admin'}] as const
const inAdmin=computed(()=>adminTabs.some(([id])=>id===tab.value))
const inSettings=computed(()=>settingsTabs.some(([id])=>id===tab.value))
const activeNav=(id:string)=>id==='accounts'?inAdmin.value:id==='rules'?inSettings.value:tab.value===id
const title=computed(()=>nav.find(n=>activeNav(n.id))?.label||'Полиграфия')
const authenticated=computed(()=>!!session.value)
const permits=(p:string)=>session.value?.permissions.includes(p)??false
async function check(){
  try{
    const r=await fetch('/api/session')
    if(r.ok){session.value=await r.json();tab.value='production'}
    else session.value=null
  }catch{error.value='Сервис недоступен'}finally{loading.value=false}
}
async function login(){
  busy.value=true;error.value=''
  try{
    const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:username.value||null,password:password.value})})
    if(r.ok)await check();else error.value=r.status===429?'Слишком много попыток':'Не удалось войти'
  }catch{error.value='Сервис недоступен'}finally{password.value='';busy.value=false}
}
async function logout(){
  try{const r=await fetch('/api/logout',{method:'POST'});if(r.ok){session.value=null}}
  catch{error.value='Не удалось выйти'}
}
function switchTab(t:string){tab.value=t;drawer.value=false}
onMounted(check)
</script>
<template>
  <div class="app-shell" :class="{'is-sidebar-collapsed':collapsed&&authenticated}">
    <template v-if="authenticated">
      <div v-if="drawer" class="drawer-backdrop" @click="drawer=false"></div>
      <aside class="sidebar" :class="{open:drawer}" aria-label="Основное меню">
        <div class="sidebar-brand-row"><div class="brand"><strong>POLY</strong><small>ПОЛИГРАФИЯ</small></div><button class="sidebar-toggle" :aria-label="collapsed?'Развернуть боковое меню':'Свернуть боковое меню'" @click="collapsed=!collapsed"><UiIcon :name="collapsed?'sidebar-expand':'sidebar-collapse'"/></button></div>
        <div class="nav-caption">РАБОЧЕЕ ПРОСТРАНСТВО</div>
        <nav class="nav-links" aria-label="Разделы"><button v-for="n in nav.filter(n=>!n.permission||permits(n.permission))" :key="n.id" class="nav-link" :aria-label="n.label" :title="n.label" :aria-pressed="activeNav(n.id)" @click="switchTab(n.id)"><UiIcon :name="n.icon"/><span class="nav-text">{{n.label}}</span></button></nav>
        <div class="sidebar-bottom"><span class="server-pill">Приватная панель</span></div>
      </aside>
    </template>
    <section class="main-area" :class="{guest:!authenticated}">
      <header class="main-header"><div class="shell-mobile" v-if="authenticated"><button aria-label="Открыть меню" @click="drawer=true"><UiIcon name="menu"/></button></div><div class="breadcrumbs">Polygraph <template v-if="authenticated"> › <b>{{title}}</b></template></div><div v-if="session" class="user"><span>{{session.display_name}}</span><button @click="logout">Выйти</button></div></header>
      <main class="content">
        <p v-if="loading">Загрузка…</p>
        <form class="login" v-else-if="!authenticated" @submit.prevent="login">
          <h1>Вход</h1><label for="username">Логин</label><input id="username" v-model="username" autocomplete="username" placeholder="admin" maxlength="64">
          <label for="password">Пароль</label><input id="password" v-model="password" type="password" autocomplete="current-password" maxlength="256" required>
          <button class="primary" :disabled="busy" type="submit">Войти</button>
        </form>
        <template v-else-if="session">
          <nav v-if="inAdmin&&permits('admin')" class="subtabs" aria-label="Администрирование"><button v-for="[id,label] in adminTabs" :key="id" :aria-pressed="tab===id" @click="switchTab(id)">{{label}}</button></nav>
          <nav v-if="inSettings&&permits('admin')" class="subtabs" aria-label="Настройки"><button v-for="[id,label] in settingsTabs" :key="id" :aria-pressed="tab===id" @click="switchTab(id)">{{label}}</button></nav>
          <ProductionPanel v-if="['production','planning','export'].includes(tab)" :key="tab" :mode="tab==='planning'?'planning':tab==='export'?'export':'orders'" :can-plan="permits('plan')" :can-export="permits('export')" :is-admin="permits('admin')"/>
          <ImportPanel v-else-if="tab==='import'&&permits('import')" :actor="session.actor" :can-manage-sources="permits('admin')" @navigate="switchTab"/>
          <ImportPanel v-else-if="tab==='sources'&&permits('admin')" :actor="session.actor" :can-manage-sources="true" sources-only/>
          <AccountsPanel v-else-if="tab==='accounts'&&permits('admin')"/>
          <RulesPanel v-else-if="tab==='rules'&&permits('admin')"/>
          <SectionsPanel v-else-if="tab==='sections'&&permits('admin')"/>
          <StoragePanel v-else-if="tab==='system'&&permits('admin')"/>
          <BackupPanel v-else-if="tab==='backup'&&permits('admin')"/>
          <UpdatePanel v-else-if="tab==='updates'&&permits('admin')"/>
        </template>
        <p v-if="error" role="alert">{{error}}</p>
      </main>
    </section>
  </div>
</template>
<style>
*{box-sizing:border-box}body{margin:0;color:var(--text);background:var(--page);font-size:14px;line-height:1.5;-webkit-font-smoothing:antialiased}button,input,select,textarea{font:inherit;color:inherit;padding:8px 12px;border:1px solid var(--border);border-radius:var(--radius-sm);background:var(--input);min-width:0}button{cursor:pointer;background:var(--panel-alt);transition:background .15s,color .15s}button:hover:not(:disabled){background:var(--accent-bg)}button:disabled{opacity:.53;cursor:not-allowed}button.primary{color:var(--on-accent);background:var(--accent);border-color:var(--accent)}button.primary:hover:not(:disabled){background:var(--accent-hover)}button:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible{outline:2px solid var(--accent);outline-offset:2px}input[type=checkbox]{accent-color:var(--accent)}select{max-width:100%}h1{font-size:clamp(24px,2.8vw,32px);font-weight:680;line-height:1.2;letter-spacing:-.04em;margin:8px 0 16px}h2{font-size:17px;font-weight:650;letter-spacing:-.02em}pre{white-space:pre-wrap;overflow-wrap:anywhere}.err{color:var(--danger)}.muted{color:var(--muted);font-size:12px}
.app-shell{min-height:100vh;display:flex}.sidebar{position:fixed;left:0;top:0;bottom:0;width:226px;background:var(--sidebar);border-right:1px solid var(--border-subtle);display:flex;flex-direction:column;padding:20px 12px 16px;z-index:40;transition:width .15s}.sidebar-brand-row{display:flex;align-items:center;gap:4px;min-width:0;padding:0 0 29px}.brand{display:grid;flex:1;padding-left:9px;white-space:nowrap;overflow:hidden}.brand strong{font-size:21px;letter-spacing:-.06em}.brand small,.nav-caption{font-size:10px;font-weight:650;color:var(--muted-2);letter-spacing:.07em}.nav-caption{padding:0 10px 8px}.sidebar-toggle{width:34px;height:34px;padding:0;flex:none;display:grid;place-items:center;background:transparent;color:var(--muted);border:1px solid transparent;border-radius:9px}.nav-links{display:grid;gap:5px}.nav-link{display:flex;align-items:center;gap:12px;text-align:left;white-space:nowrap;border:1px solid transparent;background:transparent;height:44px;padding:0 10px;font-weight:550;color:var(--muted)}.nav-link svg{flex:none}.nav-link[aria-pressed=true]{background:var(--accent-bg);color:var(--text);font-weight:650}.sidebar-bottom{margin-top:auto}.server-pill{font-size:11px;color:var(--muted);padding:10px}.main-area{max-width:100%;margin-left:226px;width:calc(100% - 226px);min-width:0;transition:margin-left .15s,width .15s}.main-area.guest{margin:0;width:100%}.main-header{min-width:0;height:66px;border-bottom:1px solid var(--border-subtle);display:flex;align-items:center;justify-content:space-between;padding:0 clamp(16px,2vw,32px);gap:12px}.breadcrumbs{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:13px;color:var(--muted)}.breadcrumbs b{color:var(--text)}.user{min-width:0;margin-left:auto;display:flex;gap:8px;align-items:center}.content{min-width:0;max-width:100%;margin:0 auto;padding:24px clamp(12px,1.5vw,24px) 60px}.login{max-width:340px;display:grid;gap:12px;margin:40px auto;background:var(--panel);border:1px solid var(--border);border-radius:var(--radius);padding:24px}.subtabs{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:16px}.subtabs [aria-pressed=true]{background:var(--accent);color:var(--on-accent)}.shell-mobile{display:none}.is-sidebar-collapsed .sidebar{width:74px;padding-left:9px;padding-right:9px}.is-sidebar-collapsed .sidebar-brand-row{flex-direction:column;gap:12px}.is-sidebar-collapsed .brand small,.is-sidebar-collapsed .nav-text,.is-sidebar-collapsed .nav-caption,.is-sidebar-collapsed .server-pill{display:none}.is-sidebar-collapsed .brand{padding:0}.is-sidebar-collapsed .nav-link{justify-content:center;padding:0}.is-sidebar-collapsed .main-area{margin-left:74px;width:calc(100% - 74px)}
@media(max-width:900px){.sidebar,.is-sidebar-collapsed .sidebar{visibility:hidden;transform:translateX(-100%);transition:transform .2s,visibility .2s;width:min(86vw,280px);box-shadow:var(--shadow);padding:20px 12px}.sidebar.open,.is-sidebar-collapsed .sidebar.open{visibility:visible;transform:translateX(0)}.is-sidebar-collapsed .nav-text,.is-sidebar-collapsed .brand small,.is-sidebar-collapsed .nav-caption{display:block}.is-sidebar-collapsed .nav-link{justify-content:flex-start;padding:0 10px}.sidebar-toggle{display:none}.drawer-backdrop{position:fixed;inset:0;z-index:39;background:var(--overlay)}.main-area,.is-sidebar-collapsed .main-area{flex:1 1 0;width:auto;margin:0;transition:none}.shell-mobile{display:block}.content{padding:16px 10px 50px}.user span{max-width:110px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{transition:none!important;animation-duration:.01ms!important}}
</style>
