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
  await page.getByRole('button',{name:'Настройки',exact:true}).click()
  await page.getByRole('button',{name:'Источники выгрузок',exact:true}).click()
  const add=page.getByText('Добавить источник',{exact:true})
  if(await add.isVisible())await add.click()
  await page.getByLabel('Название',{exact:true}).fill('UI test source')
  const sourceResponse=page.waitForResponse(r=>r.url().endsWith('/api/imports/sources')&&r.request().method()==='POST')
  await page.getByRole('button',{name:'Создать',exact:true}).click()
  const created=await sourceResponse
  assert.equal(created.status(),201,'create source HTTP status: '+created.status())
  const source=await created.json()
  await page.getByRole('button',{name:'Импорт',exact:true}).click()
  await page.getByRole('heading',{name:'Импорт выгрузки 1С'}).waitFor()
  await page.locator('#import-source option').filter({hasText:'UI test source'}).waitFor({state:'attached'})
  await page.locator('#import-source').selectOption(source.scope_id)
  console.log('IMPORT_SOURCE_CREATED_OK')
  await page.getByLabel('Дата и время выгрузки (Самара)').fill('2026-11-30T12:00')
  await page.locator('#import-coverage').selectOption('complete')
  async function upload(){
    await page.getByLabel('Файл Excel').setInputFiles(fixture)
    await page.getByRole('button',{name:'Загрузить',exact:true}).click()
    await page.getByRole('heading',{name:/synthetic.xlsx — Предпросмотр/}).waitFor({timeout:45000})
    const count=page.getByText('Строк: 33 · Заявок: 21 · Продукции: 32 · Наблюдений: 33 · Возможных дублей: 0',{exact:true})
    if(!await count.isVisible()){
      for(let i=0;i<5&&!await count.isVisible();i++){
        await page.getByRole('button',{name:'Обновить предпросмотр'}).click()
        await count.waitFor({timeout:3000}).catch(()=>{})
      }
    }
    await count.waitFor({timeout:10000})
  }
  await upload()
  await page.getByText('Сроки из Excel (уточнение после импорта)',{exact:true}).click()
  assert.equal(await page.locator('.job tbody select').count(),0)
  assert.ok(await page.getByRole('button',{name:'Подтвердить импорт',exact:true}).isEnabled())
  await page.getByRole('button',{name:'Подтвердить импорт',exact:true}).click()
  await page.getByRole('heading',{name:/synthetic.xlsx — Принят/}).waitFor({timeout:45000})
  await upload()
  await page.getByText('Совпадает с принятой выгрузкой',{exact:true}).waitFor()
  await page.getByRole('button',{name:'Подтвердить импорт',exact:true}).click()
  await page.getByRole('heading',{name:/synthetic.xlsx — Без изменений/}).waitFor({timeout:45000})
  await upload()
  await page.getByRole('button',{name:'Отменить импорт',exact:true}).click()
  await page.getByRole('heading',{name:/synthetic.xlsx — Отменён/}).waitFor({timeout:15000})
  await page.getByRole('heading',{name:'История загрузок'}).waitFor()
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
  console.log('IMPORT_BROWSER_SUCCESS_REPEAT_CANCEL_OK')
}finally{await browser.close()}
