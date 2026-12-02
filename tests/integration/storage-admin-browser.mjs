import assert from 'node:assert/strict'
import {chromium} from '../../frontend/node_modules/playwright/index.mjs'
const url='https://localhost'
const browser=await chromium.launch()
const ctx=await browser.newContext({ignoreHTTPSErrors:true})
const page=await ctx.newPage()
const get=async path=>{const r=await ctx.request.get(url+'/api/storage'+path);assert.equal(r.status(),200);return r.json()}
try{
  await page.goto(url)
  await page.getByLabel('Пароль',{exact:true}).fill(process.env.POLYGRAPH_TEST_ADMIN_PASSWORD)
  await page.getByRole('button',{name:'Войти',exact:true}).click()
  await page.getByRole('button',{name:'Администрирование',exact:true}).click()
  await page.getByRole('button',{name:'Хранилище',exact:true}).click()
  await page.getByRole('heading',{name:'Хранилище',exact:true}).waitFor()
  await page.getByText('Доступные inode',{exact:true}).first().waitFor()
  let live=await get('/live')
  assert.equal(live.registry_status,'available')
  assert(live.filesystem.available>0)
  assert(live.registry.objects.some(o=>o.id===process.env.TEST_STORAGE_OBJECT))
  await page.getByRole('button',{name:'Предпросмотр очистки',exact:true}).click()
  await page.getByText(/Объектов: 1 ·/).waitFor()
  await page.getByRole('button',{name:'Подтвердить очистку',exact:true}).click()
  await page.getByText(/Удалено: 1 · ошибок: 0/).waitFor()
  const recon=await get('/reconcile')
  assert.equal(recon.uploads.unknown,1)
  assert(recon.uploads.unknown_allocated>0)
  console.log('STORAGE_BROWSER_CLEANUP_UNKNOWN_OK')
  await page.getByRole('button',{name:'Обновить показатели',exact:true}).click()
  await page.getByText('Независимый замер завершён',{exact:true}).waitFor({timeout:110000})
  live=await get('/live')
  assert.equal(live.host_guard.refresh_state,'complete')
  assert.equal(live.host_guard.details.project_audit.status,'measured')
  assert.equal(live.host_guard.details.project_audit.value.errors.length,0)
  assert(live.host_guard.details.layer_inventory.value.shared_layer_ids>0)
  assert.equal(live.host_guard.details.layer_inventory.value.exclusive_allocated,null)
  assert(live.history.hourly.length>=1)
  assert.equal(live.host_guard.watcher.status,'measured')
  const previousRefresh=live.host_guard.refresh_id
  const previousDetails=live.host_guard.details_at
  assert.ok(previousRefresh&&previousDetails)
  console.log('STORAGE_BROWSER_REFRESH_HISTORY_SHARED_OK')
  await page.getByLabel('Временный пул',{exact:true}).fill('64')
  await page.getByLabel('Размер журнала',{exact:true}).fill('5')
  await page.getByLabel('Число журналов',{exact:true}).fill('2')
  await page.getByRole('button',{name:'Сохранить лимиты',exact:true}).click()
  const receiptDeadline=Date.now()+110000
  while(Date.now()<receiptDeadline){
    live=await get('/live')
    const h=live.host_guard,c=live.registry?.control
    if(h.policy_id===c?.policy_id&&h.policy?.temp_pool_mib===64&&h.policy?.log_mib===5&&h.policy?.log_files===2)break
    if(h.policy_error&&h.policy_request_id===c?.policy_id)throw Error('Storage policy host failure: '+h.policy_error)
    await new Promise(r=>setTimeout(r,1500))
  }
  assert.equal(live.host_guard.policy_id,live.registry.control.policy_id)
  assert.equal(live.host_guard.policy.log_files,2)
  await page.getByText('Политика хоста применена',{exact:true}).waitFor({timeout:10000})
  live=await get('/live')
  assert.equal(live.host_guard.policy.temp_pool_mib,64)
  assert.equal(live.host_guard.policy.log_mib,5)
  // Policy acknowledgement must not erase the last real measurement.
  // Effective container log limits still change only after recreation.
  assert.equal(live.host_guard.refresh_id,previousRefresh)
  assert.equal(live.host_guard.refresh_state,'complete')
  assert(live.host_guard.details_at>=previousDetails)
  assert.equal(live.host_guard.details.log_settings.status,'measured')
  assert(live.host_guard.details.log_settings.value.some(l=>l.max_size==='10m'))
  console.log('STORAGE_BROWSER_POLICY_ACTUAL_OK')
}finally{await ctx.close();await browser.close()}
