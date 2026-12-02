import {ref,watch,onScopeDispose} from 'vue'
export type Theme='system'|'light'|'dark'
function read(key:string){try{return localStorage.getItem(key)}catch{return null}}
function write(key:string,value:string){try{localStorage.setItem(key,value)}catch{}}
export function useAppearance(){
  const initial=read('polygraph.theme')
  const theme=ref<Theme>(initial==='light'||initial==='dark'?initial:'system')
  const collapsed=ref(read('polygraph.sidebar')==='true')
  const media=typeof matchMedia==='function'?matchMedia('(prefers-color-scheme: light)'):undefined
  const apply=()=>{document.documentElement.dataset.theme=theme.value==='system'?(media?.matches?'light':'dark'):theme.value}
  watch(theme,value=>{write('polygraph.theme',value);apply()},{immediate:true,flush:'sync'})
  watch(collapsed,value=>write('polygraph.sidebar',String(value)))
  media?.addEventListener('change',apply)
  onScopeDispose(()=>media?.removeEventListener('change',apply))
  return {theme,collapsed}
}
