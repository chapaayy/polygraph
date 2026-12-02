import assert from 'node:assert/strict'
import { chromium } from '../../frontend/node_modules/playwright/index.mjs'
const browser=await chromium.launch({headless:true})
const page=await browser.newPage({ignoreHTTPSErrors:true,acceptDownloads:true,viewport:{width:1440,height:900}})
page.on('response',r=>{if(r.url().includes('/api/')&&r.status()>=400)console.log('API_STATUS',r.request().method(),new URL(r.url()).pathname,r.status())})
const fixture=process.env.POLYGRAPH_TEST_XLSX
try {
  await page.goto('https://localhost')
  await page.getByLabel('Пароль',{exact:true}).fill(process.env.POLYGRAPH_TEST_ADMIN_PASSWORD)
  await page.getByRole('button',{name:'Войти',exact:true}).click()
  await page.getByRole('button',{name:'Импорт',exact:true}).click()
  await page.getByRole('heading',{name:'Импорт нарядов'}).waitFor()
  async function upload(day){
    await page.getByLabel('Файл Excel').setInputFiles(fixture)
    await page.getByLabel('Название наряда').fill('Тестовый наряд')
    await page.getByLabel('Дата наряда').fill(day)
    await page.getByRole('button',{name:'Импортировать',exact:true}).click()
    await page.getByRole('heading',{name:'Тестовый наряд — Принят'}).waitFor({timeout:45000})
  }
  await upload('2026-11-30')
  const sourcesResponse=await page.request.get('https://localhost/api/imports/sources')
  assert.equal(sourcesResponse.status(),200)
  const sources=await sourcesResponse.json()
  assert.equal(sources.length,1)
  const scope=sources[0].scope_id
  async function get(path){
    const r=await page.request.get('https://localhost/api'+path)
    assert.equal(r.status(),200,path.split('?')[0])
    return r.json()
  }
  async function position(){
    const result=await get('/production?'+new URLSearchParams({scope,search:'000900001'}))
    assert.equal(result.total,1)
    return result.rows[0]
  }
  async function production(){
    await page.getByRole('button',{name:'Заявки',exact:true}).click()
    await page.getByRole('button',{name:'Подробная таблица',exact:true}).click()
    await page.locator('#prod-scope option').filter({hasText:'1С'}).waitFor({state:'attached'})
    await page.locator('#prod-scope').selectOption(scope)
    await page.getByLabel('Поиск продукции').fill('000900001')
    await page.getByRole('button',{name:'Найти',exact:true}).click()
    await page.locator('.desktop-table').getByRole('button',{name:'000900001',exact:true}).waitFor()
  }
  await production()
  const initial=await position()
  await page.locator('.desktop-table').getByLabel('Выбрать 000900001',{exact:true}).check()
  await page.getByRole('button',{name:'Назначить план',exact:true}).click()
  const edit=page.locator('dialog[open]')
  await edit.getByLabel('Тип ручного плана').selectOption('date')
  await edit.getByLabel('Дата сдачи',{exact:true}).fill('2026-12-18')
  await edit.getByRole('button',{name:'Сохранить план',exact:true}).click()
  await page.getByText('План сохранён',{exact:true}).waitFor()
  const planned=await position()
  assert.equal(planned.plan_date,'2026-12-18')
  assert.equal(planned.product_id,initial.product_id)
  assert.deepEqual(planned.fields.deadline,initial.fields.deadline)
  await page.getByRole('button',{name:'Импорт',exact:true}).click()
  await upload('2026-12-01')
  await production()
  const preserved=await position()
  assert.equal(preserved.product_id,planned.product_id)
  assert.equal(preserved.plan_date,planned.plan_date)
  assert.deepEqual(preserved.fields.deadline,planned.fields.deadline)
  await page.getByRole('button',{name:'Экспорт Excel',exact:true}).click()
  const dialog=page.locator('dialog[open]')
  await dialog.getByRole('button',{name:'Текущий вид',exact:true}).waitFor()
  await dialog.getByRole('button',{name:'Структура 1С',exact:true}).click()
  await dialog.getByRole('heading',{name:'Строк: 33',exact:true}).waitFor()
  const downloading=page.waitForEvent('download')
  await dialog.getByRole('button',{name:'Скачать XLSX',exact:true}).click()
  const download=await downloading
  try{
    assert.equal(await download.failure(),null)
    const chunks=[]
    let bytes=0
    for await(const chunk of await download.createReadStream()){
      bytes+=chunk.length
      assert.ok(bytes<=8*1024*1024)
      chunks.push(chunk)
    }
    assert.equal(Buffer.concat(chunks).subarray(0,2).toString(),'PK')
    // Bounded synthetic output for independent OpenPyXL verification.
    await download.saveAs(process.env.POLYGRAPH_TEST_EXPORT)
  }finally{await download.delete()}
  await dialog.getByRole('button',{name:'Закрыть',exact:true}).click()
  await page.getByRole('button',{name:'Настройки',exact:true}).click()
  await page.getByRole('button',{name:'Правила обработки',exact:true}).click()
  await page.getByLabel('Источник правил').selectOption(scope)
  await page.getByLabel('Название версии').fill('Final acceptance rule')
  await page.getByLabel('Период новизны').fill('3')
  await page.getByRole('button',{name:'Сохранить версию',exact:true}).click()
  await page.getByText('Версия сохранена. Проверьте последствия перед применением.',{exact:true}).waitFor()
  const before=await get('/rules?scope='+scope)
  await page.getByRole('button',{name:'Проверить без применения',exact:true}).click()
  await page.getByText('Проверка завершена, конфликтов идентичности нет',{exact:true}).waitFor()
  await page.getByRole('button',{name:'Применить проверенную версию',exact:true}).click()
  await page.getByText(/Правила применены. Ревизия/).waitFor()
  const after=await get('/rules?scope='+scope)
  assert.equal(after.current.snapshot_id,before.current.snapshot_id)
  assert.equal(after.history.length,before.history.length+1)
  assert.ok(after.active_settings)
  await production()
  assert.equal((await position()).plan_date,'2026-12-18')
  await page.getByRole('button',{name:'Импорт',exact:true}).click()
  await page.getByLabel('Дата наряда').fill('2026-12-02')
  await page.getByLabel('Файл Excel').setInputFiles({name:'invalid.xlsx',mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',buffer:Buffer.from('invalid synthetic workbook')})
  await page.getByLabel('Название наряда').fill('Повреждённый наряд')
  await page.getByRole('button',{name:'Импортировать',exact:true}).click()
  await page.getByRole('heading',{name:'Повреждённый наряд — Ошибка'}).waitFor({timeout:45000})
  await production()
  assert.equal((await position()).plan_date,'2026-12-18')
  console.log('FINAL_BROWSER_IMPORT_PLAN_REIMPORT_EXPORT_RULE_ERROR_OK')
}finally{await browser.close()}
