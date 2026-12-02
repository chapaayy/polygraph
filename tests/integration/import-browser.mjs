import assert from 'node:assert/strict'
import { chromium } from '../../frontend/node_modules/playwright/index.mjs'
const browser=await chromium.launch({headless:true})
const page=await browser.newPage({ignoreHTTPSErrors:true,viewport:{width:1280,height:800}})
page.on('response',r=>{if(r.url().includes('/api/')&&r.status()>=400)console.log('API_STATUS',r.request().method(),new URL(r.url()).pathname,r.status())})
const fixture=process.env.POLYGRAPH_TEST_XLSX
try {
  await page.goto('https://localhost')
  await page.getByLabel('Пароль',{exact:true}).fill(process.env.POLYGRAPH_TEST_ADMIN_PASSWORD)
  await page.getByRole('button',{name:'Войти',exact:true}).click()
  await page.getByRole('button',{name:'Импорт',exact:true}).click()
  await page.getByRole('heading',{name:'Импорт нарядов'}).waitFor()
  assert.equal(await page.locator('#import-source,#import-coverage').count(),0)
  async function upload(name,day='2026-11-30'){
    await page.getByLabel('Файл Excel').setInputFiles(fixture)
    await page.getByLabel('Название наряда').fill(name)
    await page.getByLabel('Дата наряда').fill(day)
    await page.getByRole('button',{name:'Импортировать',exact:true}).click()
  }
  await upload('Первый наряд')
  await page.getByRole('heading',{name:'Первый наряд — Принят'}).waitFor({timeout:45000})
  const counts=page.locator('.counts strong')
  assert.deepEqual(await counts.allTextContents(),['21','0','0'])
  const firstJobs=await page.request.get('https://localhost/api/imports')
  assert.equal(firstJobs.status(),200)
  const firstJob=(await firstJobs.json()).find(j=>j.order_name==='Первый наряд')
  assert.ok(firstJob)
  const scope=firstJob.scope_id
  async function position(){
    const r=await page.request.get('https://localhost/api/production?'+new URLSearchParams({scope,search:'000900001'}))
    assert.equal(r.status(),200)
    const v=await r.json();assert.equal(v.total,1);return v.rows[0]
  }
  async function openPosition(){
    await page.getByRole('button',{name:'Заявки',exact:true}).click()
    await page.locator('.order-card').first().waitFor()
    await page.getByLabel('Поиск продукции').fill('000900001')
    const response=page.waitForResponse(r=>r.url().includes('/api/production/orders?')&&new URL(r.url()).searchParams.get('search')==='000900001')
    await page.getByRole('button',{name:'Найти',exact:true}).click()
    const result=await response;assert.equal(result.status(),200)
    assert.equal((await result.json()).total,1)
    await page.locator('.order-summary').first().click()
    await page.getByLabel('Выбрать 000900001',{exact:true}).waitFor()
  }
  await openPosition()
  const original=await position()
  await page.getByLabel('Выбрать 000900001',{exact:true}).check()
  await page.getByRole('button',{name:'Назначить план',exact:true}).click()
  const plan=page.locator('dialog[open]')
  await plan.getByLabel('Дата сдачи',{exact:true}).fill('2026-12-18')
  await plan.getByRole('button',{name:'Сохранить план',exact:true}).click()
  await page.getByText('План сохранён',{exact:true}).waitFor()
  assert.equal((await position()).plan_date,'2026-12-18')
  await page.getByRole('button',{name:'Импорт',exact:true}).click()
  await upload('Повтор наряда')
  await page.getByRole('heading',{name:'Повтор наряда — Без изменений'}).waitFor({timeout:45000})
  assert.deepEqual(await counts.allTextContents(),['0','0','21'])
  await upload('Следующий наряд','2026-12-01')
  await page.getByRole('heading',{name:'Следующий наряд — Принят'}).waitFor({timeout:45000})
  const preserved=await position()
  assert.equal(preserved.product_id,original.product_id)
  assert.equal(preserved.plan_date,'2026-12-18')
  assert.deepEqual(preserved.fields.deadline,original.fields.deadline)
  await openPosition()
  await page.getByRole('button',{name:'Экспорт Excel',exact:true}).click()
  const dialog=page.locator('dialog[open]')
  await dialog.getByRole('button',{name:'Новые и невыполненные',exact:true}).waitFor()
  await dialog.getByRole('button',{name:'Выполненные',exact:true}).waitFor()
  await dialog.getByRole('button',{name:'Структура 1С',exact:true}).click()
  await dialog.getByRole('heading',{name:'Строк: 33',exact:true}).waitFor()
  const downloading=page.waitForEvent('download')
  await dialog.getByRole('button',{name:'Скачать XLSX',exact:true}).click()
  const download=await downloading
  try{
    assert.equal(await download.failure(),null)
    const chunks=[];let bytes=0
    for await(const chunk of await download.createReadStream()){bytes+=chunk.length;assert.ok(bytes<=8*1024*1024);chunks.push(chunk)}
    assert.equal(Buffer.concat(chunks).subarray(0,2).toString(),'PK')
  }finally{await download.delete()}
  await dialog.getByRole('button',{name:'Закрыть',exact:true}).click()
  console.log('REDESIGN_IMPORT_CARDS_PLAN_REIMPORT_EXPORT_OK')
  await page.getByRole('button',{name:'Импорт',exact:true}).click()
  await page.getByLabel('Файл Excel').setInputFiles({name:'invalid.xlsx',mimeType:'application/octet-stream',buffer:Buffer.from('bad workbook')})
  await page.getByLabel('Название наряда').fill('Повреждённый наряд')
  await page.getByRole('button',{name:'Импортировать',exact:true}).click()
  await page.getByRole('heading',{name:'Повреждённый наряд — Ошибка'}).waitFor({timeout:45000})
  await page.getByRole('heading',{name:'История нарядов'}).waitFor()
  const response=await page.request.get('https://localhost/api/imports')
  assert.equal(response.status(),200)
  const jobs=await response.json()
  const first=jobs.find(j=>j.order_name==='Первый наряд'),repeat=jobs.find(j=>j.order_name==='Повтор наряда')
  assert.ok(first&&repeat)
  assert.equal(first.scope_id,repeat.scope_id)
  assert.equal(first.snapshot_id,repeat.snapshot_id)
  assert.equal(first.summary.orders,21)
  assert.equal(repeat.state,'noop')
  await page.setViewportSize({width:390,height:844})
  // A responsive transition must settle; still assert the actual document width.
  await page.waitForFunction(()=>document.documentElement.scrollWidth<=window.innerWidth+1,{},{timeout:2000}).catch(async e=>{
    console.log('MOBILE_OVERFLOW',await page.evaluate(()=>({width:innerWidth,scroll:document.documentElement.scrollWidth,offenders:[...document.querySelectorAll('body *')].filter(el=>{const r=el.getBoundingClientRect();return r.right>innerWidth+1&&getComputedStyle(el).visibility!=='hidden'}).slice(0,20).map(el=>({tag:el.tagName,cls:el.className?.toString(),width:Math.round(el.getBoundingClientRect().width)}))})))
    throw e
  })
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1))
  await page.getByRole('button',{name:'Открыть меню',exact:true}).click()
  await page.getByRole('button',{name:'Заявки',exact:true}).click()
  await page.getByRole('heading',{name:'Заявки',exact:true}).waitFor()
  console.log('IMPORT_BROWSER_SUCCESS_REPEAT_INVALID_OK')
}finally{await browser.close()}
