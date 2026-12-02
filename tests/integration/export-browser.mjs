import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
import {chromium,webkit} from '../../frontend/node_modules/playwright/index.mjs'
const url='https://localhost',origin={Origin:url},password=process.env.POLYGRAPH_TEST_ADMIN_PASSWORD
const fixture=await readFile(process.env.POLYGRAPH_TEST_XLSX)
async function req(ctx,path,method='GET',data=undefined,status=200,headers={}){
  const r=await ctx.request.fetch(url+'/api'+path,{method,data,headers:{...origin,...headers}})
  assert.equal(r.status(),status,method+' '+path+' '+r.status())
  return r
}
async function json(...args){return (await req(...args)).json()}
async function poll(ctx,id,state){
  for(let i=0;i<80;i++){
    const j=await json(ctx,'/imports/'+id)
    if(j.state===state)return j
    if(['failed','cancelled','expired'].includes(j.state))throw Error(j.error_code||j.state)
    await new Promise(r=>setTimeout(r,500))
  }
  throw Error('import timeout')
}
async function login(page,username,pass){
  await page.goto(url);await page.getByLabel('Логин',{exact:true}).fill(username)
  await page.getByLabel('Пароль',{exact:true}).fill(pass)
  await page.getByRole('button',{name:'Войти',exact:true}).click()
  await page.getByRole('heading',{name:'Заявки',exact:true}).waitFor()
}
const browser=await chromium.launch()
const admin=await browser.newContext({ignoreHTTPSErrors:true,acceptDownloads:true,viewport:{width:1440,height:900}})
try{
  const p=await admin.newPage();await login(p,'',password)
  const src=await json(admin,'/imports/sources','POST',{name:'Export test',scope_key:'default'},201)
  const scope=src.scope_id
  const query=new URLSearchParams({scope,source:src.source_id,filename:'synthetic.xlsx',source_at:'2026-11-30T08:00:00Z',coverage:'complete'})
  const j=await json(admin,'/imports/upload?'+query,'POST',fixture,202,{'Content-Type':'application/octet-stream'})
  await poll(admin,j.id,'preview')
  let v
  for(let i=0;i<40;i++){
    const r=await admin.request.get(url+'/api/imports/'+j.id+'/preview',{headers:origin})
    const b=await r.json();if(r.ok()){v=b;break}
    assert.equal(r.status(),409);assert.equal(b.detail,'import_busy');await new Promise(r=>setTimeout(r,250))
  }
  assert.ok(v)
  const choices=Object.fromEntries(Object.entries(v.plans).filter(([k,p])=>p.initial&&p.proposal.kind==='proposal').map(([k,p])=>[k,p.proposal.candidates[0]]))
  await json(admin,'/imports/'+j.id+'/confirm','POST',{token:v.token,choices},202);await poll(admin,j.id,'applied')
  await p.getByRole('button',{name:'Импорт',exact:true}).click()
  await p.getByRole('button',{name:'Заявки',exact:true}).click()
  await p.getByRole('button',{name:'Подробная таблица',exact:true}).click()
  await p.locator('.desktop-table tbody tr').first().waitFor()
  await p.getByLabel('Поиск продукции').fill('000900032')
  const queryResponse=p.waitForResponse(r=>r.url().includes('/api/production?')&&new URL(r.url()).searchParams.get('search')==='000900032')
  await p.getByRole('button',{name:'Найти',exact:true}).click()
  assert.equal((await (await queryResponse).json()).total,1)
  await p.locator('.desktop-table tbody').getByRole('button',{name:'000900032',exact:true}).waitFor()
  await p.getByRole('button',{name:'Экспорт Excel',exact:true}).click()
  const d=p.locator('dialog[open]')
  await d.getByRole('button',{name:'Текущий вид',exact:true}).waitFor()
  await d.getByRole('button',{name:'Предпросмотр',exact:true}).click()
  await d.getByRole('heading',{name:'Строк: 1',exact:true}).waitFor()
  await d.getByRole('button',{name:'Структура 1С',exact:true}).click()
  await d.getByRole('heading',{name:'Строк: 33',exact:true}).waitFor()
  const download=p.waitForEvent('download')
  await d.getByRole('button',{name:'Скачать XLSX',exact:true}).click()
  const file=await download
  assert.equal(file.suggestedFilename(),'production.xlsx')
  assert.equal(await file.failure(),null)
  // Browser download is test-only. Read stream without saving to a named file.
  const chunks=[];for await(const chunk of await file.createReadStream())chunks.push(chunk)
  assert.equal(Buffer.concat(chunks).subarray(0,2).toString(),'PK')
  await file.delete()
  await d.getByLabel('Заголовок number',{exact:true}).fill('Номер заказа')
  await d.getByLabel('Ширина number',{exact:true}).fill('31')
  await d.getByRole('button',{name:'Выше number',exact:true}).click()
  await d.getByRole('button',{name:'Добавить сортировку',exact:true}).click()
  await d.getByLabel('Сортировка 1',{exact:true}).selectOption('number')
  await d.getByLabel('Направление 1',{exact:true}).selectOption('desc')
  await d.getByRole('button',{name:'Добавить группировку',exact:true}).click()
  await d.getByLabel('Группа 1',{exact:true}).selectOption('manager')
  await d.getByLabel('Название шаблона').fill('Общий тест')
  await d.getByText('Общий',{exact:true}).check()
  await d.getByRole('button',{name:'Сохранить',exact:true}).click()
  await d.getByText('Шаблон сохранён (без разового выделения)',{exact:true}).waitFor()
  await d.getByRole('button',{name:'Общий тест (общий)',exact:true}).click()
  await d.getByRole('heading',{name:'Строк: 33',exact:true}).waitFor()
  await d.getByRole('button',{name:'Закрыть',exact:true}).click()
  await p.locator('.desktop-table').getByLabel('Выбрать 000900032',{exact:true}).check()
  await p.getByRole('button',{name:'Выгрузить выбранные',exact:true}).click()
  await d.getByRole('button',{name:'Предпросмотр',exact:true}).click()
  await d.getByRole('heading',{name:'Строк: 1',exact:true}).waitFor()
  await d.getByRole('button',{name:'Закрыть',exact:true}).click()
  console.log('EXPORT_CHROMIUM_UI_CURRENT_SELECTED_PRESETS_DOWNLOAD_OK')
  const options=await json(admin,'/exports/options?scope='+scope)
  const config=options.presets.find(x=>x.id==='original').config
  const pre=await json(admin,'/exports/preview','POST',{scope,config})
  assert.equal(pre.total,33)
  const response=await req(admin,'/exports/download','POST',{scope,config,token:pre.token})
  assert.equal(response.headers()['cache-control'],'no-store')
  assert.match(response.headers()['content-type'],/spreadsheetml/)
  assert.equal((await response.body()).subarray(0,2).toString(),'PK')
  // Verify a changed local plan invalidates exact preview and doesn't silently export.
  const product=(await json(admin,'/production?'+new URLSearchParams({scope,search:'000900001'}))).rows[0]
  await json(admin,'/production/plans','POST',{items:[{product_id:product.product_id,revision:product.local_revision}],kind:'note',note:'дек'})
  await req(admin,'/exports/download','POST',{scope,config,token:pre.token},409)
  await req(admin,'/exports/preview','POST',{scope,config},403,{Origin:'https://foreign.example'})
  await req(admin,'/accounts','POST',{username:'viewer',display_name:'Viewer',role:'viewer',password:'integration-only-password'},201)
  const denied=await browser.newContext({ignoreHTTPSErrors:true})
  await json(denied,'/login','POST',{username:'viewer',password:'integration-only-password'})
  await req(denied,'/exports/options?scope='+scope,'GET',undefined,403);await denied.close()
  const wk=await webkit.launch()
  try{
    const mobile=await wk.newContext({ignoreHTTPSErrors:true,viewport:{width:390,height:844},isMobile:true,hasTouch:true,storageState:await admin.storageState()})
    const m=await mobile.newPage();await m.goto(url)
    await m.getByRole('button',{name:'Подробная таблица',exact:true}).tap()
    await m.locator('.mobile-list article').first().waitFor()
    await m.getByRole('button',{name:'Экспорт Excel',exact:true}).tap()
    const md=m.locator('dialog[open]')
    await md.getByRole('button',{name:'Структура 1С',exact:true}).tap()
    await md.getByRole('heading',{name:'Строк: 33',exact:true}).waitFor()
    assert.ok(await m.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1))
    await md.getByRole('button',{name:'Закрыть',exact:true}).tap()
    await mobile.close()
  }finally{await wk.close()}
  console.log('EXPORT_WEBKIT_MOBILE_TOKEN_RBAC_CSRF_OK')
}finally{await admin.close();await browser.close()}
