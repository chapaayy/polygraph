import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
import {chromium,webkit} from '../../frontend/node_modules/playwright/index.mjs'
const password=process.env.POLYGRAPH_TEST_ADMIN_PASSWORD
const employeePassword='synthetic-integration-only-password'
const fixture=await readFile(process.env.POLYGRAPH_TEST_XLSX)
const url='https://localhost'
const origin={Origin:url}
function safeLog(page){page.on('response',r=>{if(r.url().includes('/api/')&&r.status()>=400)console.log('API_STATUS',r.request().method(),new URL(r.url()).pathname,r.status())})}
async function request(context,path,{method='GET',data,headers={},status=200}={}){
  const r=await context.request.fetch(url+'/api'+path,{method,data,headers:{...origin,...headers}})
  const body=await r.json()
  assert.equal(r.status(),status,method+' '+path.split('?')[0]+' HTTP '+r.status()+' '+(body.detail||''))
  return body
}
async function waitJob(context,id,states){
  for(let i=0;i<80;i++){
    const j=await request(context,'/imports/'+id)
    if(states.includes(j.state))return j
    if(['failed','cancelled','expired'].includes(j.state))throw Error('job '+j.state+': '+j.error_code)
    await new Promise(r=>setTimeout(r,500))
  }
  throw Error('job state deadline')
}
async function upload(context,scope,source,at){
  const q=new URLSearchParams({scope,source,filename:'synthetic.xlsx',source_at:at,coverage:'complete'})
  return request(context,'/imports/upload?'+q,{method:'POST',data:fixture,headers:{'Content-Type':'application/octet-stream'},status:202})
}
async function getPreview(context,id){
  for(let i=0;i<40;i++){
    const r=await context.request.get(url+'/api/imports/'+id+'/preview',{headers:origin})
    const body=await r.json()
    if(r.status()===200)return body
    assert.equal(r.status(),409)
    assert.equal(body.detail,'import_busy')
    await new Promise(resolve=>setTimeout(resolve,250))
  }
  throw Error('preview lock deadline')
}
async function confirm(context,id){
  const v=await getPreview(context,id)
  const choices=Object.fromEntries(Object.entries(v.plans).filter(([k,p])=>p.initial&&p.proposal.kind==='proposal').map(([k,p])=>[k,p.proposal.candidates[0]]))
  return request(context,'/imports/'+id+'/confirm',{method:'POST',data:{token:v.token,choices},status:202})
}
async function login(page,username,pass){
  safeLog(page);await page.goto(url)
  await page.getByLabel('Логин',{exact:true}).fill(username)
  await page.getByLabel('Пароль',{exact:true}).fill(pass)
  await page.getByRole('button',{name:'Войти',exact:true}).click()
  await page.getByRole('heading',{name:'Заявки',exact:true}).waitFor()
}
async function queryAction(page,action,expected={}){
  const response=page.waitForResponse(r=>r.url().includes('/api/production?')&&r.request().method()==='GET'&&Object.entries(expected).every(([k,v])=>new URL(r.url()).searchParams.get(k)===v))
  await action();const result=await response;assert.equal(result.status(),200)
  return result.json()
}
async function search(page,value){
  await page.getByLabel('Поиск продукции').fill(value)
  return queryAction(page,()=>page.getByRole('button',{name:'Найти',exact:true}).click(),{search:value})
}
const adminBrowser=await chromium.launch()
const admin=await adminBrowser.newContext({ignoreHTTPSErrors:true})
try{
  const page=await admin.newPage();await login(page,'',password)
  const source=await request(admin,'/imports/sources',{method:'POST',data:{name:'Production test',scope_key:'default'},status:201})
  const scope=source.scope_id, sid=source.source_id
  const job=await upload(admin,scope,sid,'2026-11-30T08:00:00Z')
  await waitJob(admin,job.id,['preview']);await confirm(admin,job.id);await waitJob(admin,job.id,['applied'])
  await page.getByRole('button',{name:'Администрирование',exact:true}).click()
  await page.getByRole('button',{name:'Сотрудники',exact:true}).click()
  await page.getByLabel('Логин',{exact:true}).fill('planner')
  await page.getByLabel('Имя',{exact:true}).fill('Планировщик')
  await page.getByLabel('Роль',{exact:true}).selectOption('planner')
  await page.getByLabel('Пароль (от 16 символов)',{exact:true}).fill(employeePassword)
  const account=page.waitForResponse(r=>r.url().endsWith('/api/accounts')&&r.request().method()==='POST')
  await page.getByRole('button',{name:'Создать сотрудника',exact:true}).click()
  assert.equal((await account).status(),201)
  await page.getByRole('cell',{name:'planner',exact:true}).waitFor()
  for(const [username,role] of [['viewer','viewer'],['importer1','importer'],['importer2','importer']]){
    await request(admin,'/accounts',{method:'POST',data:{username,display_name:username,role,password:employeePassword},status:201})
  }
  for(const [engine,browserType] of [['chromium',chromium],['webkit',webkit]]){
    const browser=await browserType.launch()
    const ctx=await browser.newContext({ignoreHTTPSErrors:true,viewport:{width:1440,height:900}})
    try{
      const p=await ctx.newPage();await login(p,'planner',employeePassword)
      await p.locator('.order-card').first().waitFor()
      const orderPage=await request(ctx,'/production/orders?'+new URLSearchParams({scope,limit:'1'}))
      assert.equal(orderPage.total,21)
      assert.equal(orderPage.orders.length,1)
      const nextOrder=await request(ctx,'/production/orders?'+new URLSearchParams({scope,limit:'1',offset:'1'}))
      assert.notEqual(orderPage.orders[0].order_id,nextOrder.orders[0].order_id)
      await p.locator('.order-summary').first().click()
      await p.locator('.product-card').first().waitFor()
      await p.locator('.product-name').first().click()
      await p.locator('.operations .operation').first().waitFor()
      assert.equal(await p.locator('.desktop-table').count(),0)
      await p.getByRole('button',{name:'Подробная таблица',exact:true}).click()
      await p.locator('#prod-scope option').filter({hasText:'Production test'}).waitFor({state:'attached'})
      await queryAction(p,()=>p.locator('#prod-scope').selectOption(scope),{scope})
      assert.equal((await search(p,'000900032')).total,1)
      const table=p.locator('.desktop-table')
      await table.getByRole('button',{name:'000900032',exact:true}).click()
      const dlg=p.locator('dialog[open]')
      await dlg.getByText('Наблюдений: 2',{exact:false}).waitFor()
      assert.equal(await dlg.locator('details[open]').count(),2)
      await dlg.getByRole('button',{name:'История',exact:true}).click()
      await dlg.getByText('Появление позиции',{exact:true}).waitFor()
      const marker='<img src=x onerror=alert(1)> '+engine
      await dlg.getByLabel('Комментарий',{exact:true}).fill(marker)
      await dlg.getByRole('button',{name:'Добавить комментарий'}).click()
      await dlg.getByText(marker,{exact:true}).waitFor()
      assert.equal(await dlg.locator('img').count(),0)
      await dlg.getByRole('button',{name:'Закрыть',exact:true}).click()
      const list=await search(p,'00090000')
      assert.equal(list.total,9)
      await table.getByLabel('Выбрать 000900001',{exact:true}).check()
      await table.getByLabel('Выбрать 000900002',{exact:true}).check()
      await p.getByRole('button',{name:'Назначить план',exact:true}).click()
      const edit=p.locator('dialog[open]')
      await edit.getByLabel('Тип ручного плана').selectOption('date')
      const target=engine==='chromium'?'2026-12-10':'2026-12-11'
      await edit.getByLabel('Дата сдачи',{exact:true}).fill(target)
      const save=p.waitForResponse(r=>r.url().endsWith('/api/production/plans')&&r.request().method()==='POST')
      await edit.getByRole('button',{name:'Сохранить план',exact:true}).click()
      assert.equal((await save).status(),200)
      await p.getByText('План сохранён',{exact:true}).waitFor()
      const result=await request(ctx,'/production?'+new URLSearchParams({scope,search:'00090000',sort:'number'}))
      for(const row of result.rows.filter(x=>['000900001','000900002'].includes(x.number))){
        assert.equal(row.plan_date,target);assert.equal(row.fields.deadline[0],'2026-12-01T00:00:00')
      }
      await queryAction(p,()=>p.getByLabel('Группировка',{exact:true}).selectOption('manager'),{group:'manager'})
      await table.locator('.group-row').first().waitFor()
      await p.getByRole('button',{name:'Колонки и вид'}).click()
      const settings=p.locator('.settings')
      const brand=settings.getByLabel('Бренд',{exact:true})
      if(await brand.isChecked())await brand.uncheck()
      await settings.getByLabel('Ширина Номер',{exact:true}).fill('175')
      const beforeOrder=await settings.locator('.column-setting input[type=number]').evaluateAll(els=>els.map(e=>e.getAttribute('aria-label')))
      const beforeIndex=beforeOrder.indexOf('Ширина Номер')
      assert.ok(beforeIndex>=0)
      await settings.getByRole('button',{name:beforeIndex===0?'Ниже Номер':'Выше Номер',exact:true}).click()
      const pref=p.waitForResponse(r=>r.url().endsWith('/api/preferences')&&r.request().method()==='PUT')
      await settings.getByRole('button',{name:'Сохранить настройки',exact:true}).click()
      assert.equal((await pref).status(),200)
      const saved=await request(ctx,'/preferences')
      assert.equal(saved.settings.columns.find(c=>c.key==='brand').visible,false)
      assert.equal(saved.settings.columns.find(c=>c.key==='number').width,175)
      assert.equal(saved.settings.columns.findIndex(c=>c.key==='number'),beforeIndex+(beforeIndex===0?1:-1))
      await p.getByRole('button',{name:'Выйти',exact:true}).click()
      await p.getByRole('button',{name:'Войти',exact:true}).waitFor()
      await login(p,'planner',employeePassword)
      await p.getByRole('button',{name:'Подробная таблица',exact:true}).click()
      await p.locator('.desktop-table tbody tr').first().waitFor()
      assert.equal(await p.locator('.desktop-table thead').getByRole('button',{name:'Бренд',exact:true}).count(),0)
      assert.equal(await p.getByRole('button',{name:'Импорт',exact:true}).count(),0)
      // Same account, new mobile context, actual browser rendering; cookie
      // state stays in memory, never written to a file.
      const mobile=await browser.newContext({ignoreHTTPSErrors:true,viewport:{width:390,height:844},deviceScaleFactor:2,isMobile:true,hasTouch:true,storageState:await ctx.storageState()})
      try{
        const m=await mobile.newPage();safeLog(m);await m.goto(url)
        await m.locator('.order-card').first().waitFor()
        await m.locator('.order-summary').first().tap()
        await m.locator('.product-card').first().waitFor()
        assert.ok(await m.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1))
        await m.getByRole('button',{name:'Подробная таблица',exact:true}).tap()
        await m.locator('.mobile-list article').first().waitFor()
        assert.ok(await m.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1))
        await search(m,'000900001')
        const article=m.locator('.mobile-list article').first()
        await article.getByRole('button',{name:'000900001',exact:true}).waitFor()
        await article.locator('.mobile-dates button').tap()
        const md=m.locator('dialog[open]')
        await md.getByLabel('Тип ручного плана').selectOption('cleared')
        await md.getByRole('button',{name:'Сохранить план'}).tap()
        await m.getByText('План сохранён',{exact:true}).waitFor()
        const cleared=await request(mobile,'/production?'+new URLSearchParams({scope,search:'000900001'}))
        assert.equal(cleared.rows[0].plan_kind,'cleared')
      }finally{await mobile.close()}
      console.log('PRODUCTION_'+engine.toUpperCase()+'_DESKTOP_MOBILE_OK')
      await request(ctx,'/production/plans',{method:'POST',headers:{Origin:'https://foreign.example'},data:{items:[{product_id:result.rows[0].product_id,revision:0}],kind:'cleared'},status:403})
    }finally{await ctx.close();await browser.close()}
  }
  const viewer=await adminBrowser.newContext({ignoreHTTPSErrors:true})
  const viewerPage=await viewer.newPage();await login(viewerPage,'viewer',employeePassword)
  await viewerPage.getByRole('button',{name:'Подробная таблица',exact:true}).click()
  await viewerPage.locator('#prod-scope option').filter({hasText:'Production test'}).waitFor({state:'attached'})
  await queryAction(viewerPage,()=>viewerPage.locator('#prod-scope').selectOption(scope),{scope})
  assert.equal(await viewerPage.getByRole('button',{name:'Сотрудники',exact:true}).count(),0)
  assert.equal(await viewerPage.getByRole('button',{name:'Импорт',exact:true}).count(),0)
  const row=(await request(viewer,'/production?'+new URLSearchParams({scope,limit:'1'}))).rows[0]
  await request(viewer,'/production/plans',{method:'POST',data:{items:[{product_id:row.product_id,revision:row.local_revision}],kind:'cleared'},status:403})
  await request(viewer,'/production/'+row.product_id+'/comments',{method:'POST',data:{body:'denied'},status:403})
  await request(viewer,'/imports/sources',{status:403})
  await request(viewer,'/accounts',{status:403})
  await request(viewer,'/rules?scope='+scope,{status:403})
  assert.equal((await request(viewer,'/preferences')).revision,0)
  const viewerAccount=(await request(admin,'/accounts')).find(x=>x.username==='viewer')
  await request(admin,'/accounts/'+viewerAccount.id,{method:'PUT',data:{revision:viewerAccount.auth_revision,display_name:viewerAccount.display_name,role:'viewer',enabled:false,password:null}})
  await request(viewer,'/session',{status:401})
  await viewer.close()
  const importers=[]
  for(const username of ['importer1','importer2']){
    const c=await adminBrowser.newContext({ignoreHTTPSErrors:true});await request(c,'/login',{method:'POST',data:{username,password:employeePassword}});importers.push(c)
  }
  const [a,b]=await Promise.all(importers.map(c=>upload(c,scope,sid,'2026-12-01T08:00:00Z')))
  await Promise.all([waitJob(importers[0],a.id,['preview']),waitJob(importers[1],b.id,['preview'])])
  await request(importers[0],'/imports/'+b.id+'/cancel',{method:'POST',status:403})
  const previews=await Promise.all(importers.map((c,i)=>getPreview(c,[a,b][i].id)))
  await Promise.all(importers.map((c,i)=>request(c,'/imports/'+[a,b][i].id+'/confirm',{method:'POST',data:{token:previews[i].token,choices:{}},status:202})))
  let states=[]
  for(let i=0;i<80;i++){
    states=await Promise.all(importers.map((c,j)=>request(c,'/imports/'+[a,b][j].id)))
    if(states.some(x=>x.state==='applied')&&states.some(x=>x.state==='preview'&&x.error_code==='preview_changed'))break
    await new Promise(r=>setTimeout(r,500))
  }
  assert.equal(states.filter(x=>x.state==='applied').length,1)
  const stale=states.findIndex(x=>x.state==='preview'&&x.error_code==='preview_changed')
  assert.notEqual(stale,-1)
  await confirm(importers[stale],[a,b][stale].id)
  await waitJob(importers[stale],[a,b][stale].id,['noop'])
  assert.deepEqual(new Set(states.map(x=>x.actor)),new Set(['importer1','importer2']))
  const preserved=await request(admin,'/production?'+new URLSearchParams({scope,search:'00090000',sort:'number'}))
  assert.equal(preserved.rows.find(x=>x.number==='000900001').plan_kind,'cleared')
  assert.equal(preserved.rows.find(x=>x.number==='000900002').plan_date,'2026-12-11')
  const multi=(await request(admin,'/production?'+new URLSearchParams({scope,search:'000900032'}))).rows[0]
  const history=await request(admin,'/production/'+multi.product_id+'/history?'+new URLSearchParams({scope}))
  assert.equal(history.comments.filter(x=>x.body.startsWith('<img src=x')).length,2)
  for(const c of importers)await c.close()
  console.log('PRODUCTION_REAL_RBAC_CSRF_XSS_REVOKE_CONCURRENT_USERS_OK')
  await page.getByRole('button',{name:'Настройки',exact:true}).click()
  await page.getByRole('button',{name:'Правила обработки',exact:true}).click()
  await page.getByLabel('Название версии').fill('Синтетическое правило')
  await page.getByLabel('Период новизны').fill('3')
  await page.getByRole('button',{name:'Сохранить версию',exact:true}).click()
  await page.getByText('Версия сохранена. Проверьте последствия перед применением.',{exact:true}).waitFor()
  await page.getByRole('button',{name:'Проверить без применения',exact:true}).click()
  await page.getByText('Проверка завершена, конфликтов идентичности нет',{exact:true}).waitFor()
  const beforeRule=await request(admin,'/rules?scope='+scope)
  await page.getByRole('button',{name:'Применить проверенную версию',exact:true}).click()
  await page.getByText(/Правила применены. Ревизия/).waitFor()
  const afterRule=await request(admin,'/rules?scope='+scope)
  assert.equal(afterRule.current.snapshot_id,beforeRule.current.snapshot_id)
  assert.equal(afterRule.history.length,1)
  await page.getByLabel('Целевая версия').selectOption('')
  await page.getByRole('button',{name:'Проверить без применения',exact:true}).click()
  await page.getByRole('button',{name:'Применить проверенную версию',exact:true}).click()
  await page.getByText(/Правила применены. Ревизия/).waitFor()
  const reverted=await request(admin,'/rules?scope='+scope)
  assert.equal(reverted.active_settings,null);assert.equal(reverted.history.length,2)
  assert.equal(reverted.current.snapshot_id,beforeRule.current.snapshot_id)
  const keep=(await request(admin,'/production?'+new URLSearchParams({scope,search:'000900002'}))).rows[0]
  assert.equal(keep.plan_date,'2026-12-11')
  console.log('RULES_BROWSER_SAVE_PREVIEW_APPLY_REVERT_OK')
  // Real bounded login rate limit, after all successful authentication checks.
  let limited=false
  for(let i=0;i<11;i++){
    const r=await admin.request.post(url+'/api/login',{headers:origin,data:{username:'nonexistent',password:'incorrect'}})
    if(r.status()===429){limited=true;break}
    assert.equal(r.status(),401)
  }
  assert.equal(limited,true)
  console.log('PRODUCTION_LOGIN_RATE_LIMIT_OK')
}finally{await admin.close();await adminBrowser.close()}
