import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import {createReadStream} from 'node:fs'
import {stat} from 'node:fs/promises'
import {chromium} from '../../frontend/node_modules/playwright/index.mjs'

const url='https://localhost'
const password=process.env.POLYGRAPH_TEST_ADMIN_PASSWORD
assert.ok(password,'bootstrap password required')
const viewerPassword='synthetic-browser-viewer-only-password'
const browser=await chromium.launch()
const admin=await browser.newContext({ignoreHTTPSErrors:true,acceptDownloads:true})
let viewer
async function login(page,username,pass){
  await page.goto(url)
  await page.getByLabel('Логин',{exact:true}).fill(username)
  await page.getByLabel('Пароль',{exact:true}).fill(pass)
  await page.getByRole('button',{name:'Войти',exact:true}).click()
  await page.getByRole('heading',{name:'Заявки',exact:true}).waitFor()
}
async function request(context,path,method='GET',data,status=200){
  const r=await context.request.fetch(url+'/api'+path,{method,data,headers:{Origin:url}})
  assert.equal(r.status(),status,method+' '+path)
  return r.json()
}
async function mutation(page,path,method,button,status){
  const pending=page.waitForResponse(r=>new URL(r.url()).pathname===path&&r.request().method()===method)
  await button.click()
  const response=await pending
  assert.equal(response.status(),status,method+' '+path)
  return response.json()
}

// Poll the actual request receipt, not a string that may be absent from DOM.
// Keep the original three-minute deadline; report only typed synthetic status.
async function waitReceipt(path,id,field,expected){
  const deadline=Date.now()+180000
  let summary={}
  while(Date.now()<deadline){
    const data=await request(admin,path)
    const h=data.host
    summary={request_matches:h.request_id===id,state:h[field],error:h.error||null,
      mailbox_matches:data.request?.request_id===id,inventory:data.inventory_status,
      copies:data.copies?.length}
    if(h.request_id===id){
      if(h[field]===expected)return data
      if(['failed','rolled_back','forward_required','recovery_required'].includes(h[field]))
        throw Error('Host operation failed: '+JSON.stringify(summary))
    }
    await new Promise(resolve=>setTimeout(resolve,2000))
  }
  throw Error('Host receipt deadline: '+JSON.stringify(summary))
}

try{
  const page=await admin.newPage()
  await login(page,'',password)
  await page.getByRole('button',{name:'Администрирование',exact:true}).click()
  await page.getByRole('button',{name:'Резервные копии',exact:true}).click()
  const backup=page.locator('section.backup')
  await backup.getByText('Расписание и хранение',{exact:true}).waitFor()
  await backup.getByLabel('Автоматически каждый день').uncheck()
  await backup.getByLabel('Хранить копий').fill('2')
  await mutation(page,'/api/backups/policy','PUT',backup.getByRole('button',{name:'Сохранить политику'}),200)
  await backup.getByText('Политика сохранена',{exact:true}).waitFor()
  const policy=(await request(admin,'/backups')).policy
  assert.equal(policy.enabled,false)
  assert.equal(policy.keep,2)
  const created=await mutation(page,'/api/backups/create','POST',backup.getByRole('button',{name:'Создать резервную копию'}),202)
  const data=await waitReceipt('/backups',created.id,'status','success')
  assert.equal(data.inventory_status,'available')
  assert.ok(data.copies.some(c=>c.id===created.id&&c.verified))
  await backup.getByText('Изолированное восстановление успешно',{exact:true}).first().waitFor({timeout:30000})
  await backup.getByText('Операция завершена',{exact:true}).waitFor({timeout:30000})
  assert.equal(data.host.status,'success')
  const copy=data.copies.find(c=>c.id===created.id)
  assert.ok(copy.verified)
  assert.match(copy.sha256,/^[a-f0-9]{64}$/)
  assert.ok(copy.bytes>0&&copy.bytes<=32*1024*1024,'small synthetic backup bound')
  const row=backup.locator('tr').filter({has:page.locator('a[href="/api/backups/'+copy.id+'/download"]')})
  await row.getByText('SHA-256',{exact:true}).click()
  await row.getByText(copy.sha256,{exact:true}).waitFor()
  const downloading=page.waitForEvent('download')
  await row.getByRole('link',{name:'Скачать',exact:true}).click()
  const download=await downloading
  assert.equal(download.suggestedFilename(),'polygraph-'+copy.id+'.tar.gpg')
  const path=await download.path()
  try{
    assert.equal((await stat(path)).size,copy.bytes)
    const hash=createHash('sha256')
    for await(const chunk of createReadStream(path))hash.update(chunk)
    assert.equal(hash.digest('hex'),copy.sha256)
  }finally{await download.delete()}
  const verified=await mutation(page,'/api/backups/verify','POST',row.getByRole('button',{name:'Проверить',exact:true}),202)
  await waitReceipt('/backups',verified.id,'status','success')
  await row.getByText(/Повторная проверка: Успешно/).waitFor({timeout:30000})
  assert.equal((await request(admin,'/backups')).host.status,'success')
  await page.reload()
  await page.getByRole('button',{name:'Администрирование',exact:true}).click()
  await page.getByRole('button',{name:'Резервные копии',exact:true}).click()
  await page.getByText(/Повторная проверка: Успешно/).first().waitFor()
  console.log('ADMIN_BROWSER_BACKUP_POLICY_CREATE_DOWNLOAD_VERIFY_OK')
  await page.getByRole('button',{name:'Администрирование',exact:true}).click()
  await page.getByRole('button',{name:'Обновления',exact:true}).click()
  const updates=page.locator('section.updates')
  // Establish that the independent service has published a usable idle
  // snapshot; a disabled control must not become an unexplained response timeout.
  const readinessDeadline=Date.now()+30000
  let beforeCheck
  do{
    beforeCheck=await request(admin,'/updates')
    if(beforeCheck.host.phase!=='unavailable')break
    await new Promise(resolve=>setTimeout(resolve,1000))
  }while(Date.now()<readinessDeadline)
  assert.equal(beforeCheck.host.phase,'idle','first updater snapshot must be usable')
  assert.equal(beforeCheck.host.storage_id!==undefined,true,'updater snapshot identity missing')
  const checkButton=updates.getByRole('button',{name:'Проверить обновления',exact:true})
  await checkButton.waitFor()
  await checkButton.click({trial:true,timeout:10000})
  const checked=await mutation(page,'/api/updates/check','POST',updates.getByRole('button',{name:'Проверить обновления',exact:true}),202)
  const result=await waitReceipt('/updates',checked.id,'phase','checked')
  await updates.locator('.phase').getByText('Версия проверена',{exact:true}).waitFor({timeout:30000})
  assert.equal(result.host.phase,'checked')
  const offer=result.host.available
  assert.ok(offer)
  if(offer.reason==='no_release'){
    await updates.getByText('Нет опубликованного проверенного релиза.',{exact:true}).waitFor()
    assert.equal(await updates.getByRole('button',{name:'Установить обновление'}).count(),0)
  }else if(offer.reason==='installed_ahead'){
    await updates.getByText('Установленная версия новее опубликованного релиза; понижение версии недоступно.',{exact:true}).waitFor()
    assert.equal(await updates.getByRole('button',{name:'Установить обновление'}).count(),0)
  }else if(!offer.update){
    await updates.getByText('Установлена актуальная версия.',{exact:true}).waitFor()
  }else{
    assert.match(offer.sha,/^[a-f0-9]{40}$/)
    const apply=updates.getByRole('button',{name:'Установить обновление'})
    await apply.waitFor()
    assert.equal(await apply.isEnabled(),false)
    await updates.getByRole('checkbox').check()
    assert.equal(await apply.isEnabled(),true)
    await updates.getByRole('checkbox').uncheck()
  }
  console.log('ADMIN_BROWSER_REAL_GITHUB_CHECK_OK')
  await request(admin,'/accounts','POST',{username:'backupviewer',display_name:'Synthetic viewer',role:'viewer',password:viewerPassword},201)
  viewer=await browser.newContext({ignoreHTTPSErrors:true,viewport:{width:390,height:844},isMobile:true})
  const v=await viewer.newPage()
  await login(v,'backupviewer',viewerPassword)
  assert.equal(await v.getByRole('button',{name:'Резервные копии',exact:true}).count(),0)
  assert.equal(await v.getByRole('button',{name:'Обновления',exact:true}).count(),0)
  await request(viewer,'/backups','GET',undefined,403)
  await request(viewer,'/backups/'+copy.id+'/download','GET',undefined,403)
  await request(viewer,'/updates','GET',undefined,403)
  console.log('ADMIN_BROWSER_VIEWER_RBAC_OK')
}finally{
  if(viewer)await viewer.close()
  await admin.close()
  await browser.close()
}
