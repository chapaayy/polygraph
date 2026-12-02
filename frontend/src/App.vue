<script setup lang="ts">
import {ref,onMounted,computed,watch} from 'vue'
import ImportPanel from './ImportPanel.vue'
import ProductionPanel from './ProductionPanel.vue'
import AccountsPanel from './AccountsPanel.vue'
import RulesPanel from './RulesPanel.vue'
import StoragePanel from './StoragePanel.vue'
import BackupPanel from './BackupPanel.vue'
import UpdatePanel from './UpdatePanel.vue'
import UiIcon from './UiIcon.vue'
import SectionsPanel from './SectionsPanel.vue'
import AuthLayout from './AuthLayout.vue'
import AuthField from './AuthField.vue'
import ThemeChoice from './ThemeChoice.vue'
import {useAppearance} from './appearance'
import './map-tokens.css'
import './ui.css'
type Session={authenticated:boolean,actor:string,display_name:string,role:string,permissions:string[]}
const username=ref(''),password=ref(''), session=ref<Session|null>(null),loading=ref(true),error=ref(''),busy=ref(false)
const tab=ref('production'),drawer=ref(false)
const {theme,collapsed}=useAppearance()
watch(session,value=>{if(!value)drawer.value=false})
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
  if(busy.value)return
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
function switchTab(t:string){tab.value=t;drawer.value=false;error.value=''}
onMounted(check)
</script>
<template>
  <div v-if="loading" class="auth-loading" role="status"><span><span class="btn-spinner" aria-hidden="true"></span>Загрузка…</span></div>
  <AuthLayout v-else-if="!authenticated" title="Войти в Polygraph" subtitle="Войдите, чтобы работать с заявками печатного производства.">
    <div class="auth-theme"><ThemeChoice v-model="theme"/></div>
    <form class="auth-form" @submit.prevent="login">
      <AuthField id="username" v-model="username" label="Логин" autocomplete="username" :max="64" optional/>
      <AuthField id="password" v-model="password" label="Пароль" type="password" autocomplete="current-password"/>
      <p v-if="error" class="auth-feedback" role="alert">{{error}}</p>
      <button type="submit" class="auth-button primary" :disabled="busy" :aria-busy="busy||undefined" aria-label="Войти"><span v-if="busy" class="btn-spinner" aria-hidden="true"></span><template v-else>Войти</template></button>
    </form>
  </AuthLayout>
  <div v-else-if="session" class="app-shell" :class="{'is-sidebar-collapsed':collapsed}" @keydown.esc="drawer=false">
    <div v-if="drawer" class="drawer-backdrop" @click="drawer=false" aria-hidden="true"></div>
    <aside class="sidebar" :class="{open:drawer}" aria-label="Основное меню">
      <div class="sidebar-brand-row">
        <button type="button" class="brand ghost" aria-label="Polygraph — заявки" @click="switchTab('production')"><span class="brand-mark"><UiIcon name="photos" :size="21"/></span><span class="brand-text"><strong>POLY</strong><small>ПОЛИГРАФИЯ</small></span></button>
        <button type="button" class="sidebar-toggle" :aria-label="collapsed?'Развернуть боковое меню':'Свернуть боковое меню'" :title="collapsed?'Развернуть меню':'Оставить только иконки'" @click="collapsed=!collapsed"><UiIcon :name="collapsed?'sidebar-expand':'sidebar-collapse'" :size="18"/></button>
      </div>
      <div class="nav-caption">РАБОЧЕЕ ПРОСТРАНСТВО</div>
      <nav class="nav-links" aria-label="Разделы">
        <button v-for="n in nav.filter(n=>n.permission!=='admin'&&(!n.permission||permits(n.permission)))" :key="n.id" class="nav-link" :aria-label="n.label" :title="collapsed?n.label:undefined" :aria-pressed="activeNav(n.id)" @click="switchTab(n.id)"><span class="nav-icon"><UiIcon :name="n.icon"/></span><span class="nav-text">{{n.label}}</span></button>
      </nav>
      <div class="sidebar-bottom">
        <nav v-if="permits('admin')" class="nav-links" aria-label="Управление">
          <button v-for="n in nav.filter(n=>n.permission==='admin').slice().reverse()" :key="n.id" class="nav-link" :aria-label="n.label" :title="collapsed?n.label:undefined" :aria-pressed="activeNav(n.id)" @click="switchTab(n.id)"><span class="nav-icon"><UiIcon :name="n.icon"/></span><span class="nav-text">{{n.label}}</span></button>
        </nav>
        <div class="server-pill" title="Приватная панель"><span class="server-pill-text">Приватная панель</span></div>
      </div>
    </aside>
    <section class="main-area">
      <header class="main-header">
        <div class="shell-mobile"><button class="ghost icon" aria-label="Открыть меню" :aria-expanded="drawer" @click="drawer=true"><UiIcon name="menu"/></button><strong>POLY</strong></div>
        <div class="breadcrumbs desktop-only">Приложение <span>›</span> <b>{{title}}</b></div>
        <div class="header-right"><ThemeChoice v-model="theme"/><span class="desktop-only">{{session.display_name}}</span><button class="ghost small" @click="logout">Выйти</button></div>
      </header>
      <main class="content">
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
        <p v-if="error" class="shell-alert" role="alert">{{error}}</p>
      </main>
    </section>
  </div>
</template>
