import assert from 'node:assert/strict'
import { chromium } from '../../frontend/node_modules/playwright/index.mjs'
const browser=await chromium.launch({headless:true})
const page=await browser.newPage({ignoreHTTPSErrors:true,viewport:{width:1280,height:800}})
const fixture=process.env.POLYGRAPH_TEST_XLSX
try {
  await page.goto('https://localhost')
  await page.getByLabel('Пароль администратора').fill(process.env.POLYGRAPH_TEST_ADMIN_PASSWORD)
  await page.getByRole('button',{name:'Войти',exact:true}).click()
  await page.getByRole('heading',{name:'Импорт выгрузки 1С'}).waitFor()
  await page.getByLabel('Название',{exact:true}).fill('UI test source')
  await page.getByRole('button',{name:'Создать',exact:true}).click()
  await page.getByLabel('Источник',{exact:true}).locator('option').nth(1).waitFor({state:'attached'})
  await page.getByLabel('Дата и время выгрузки (Самара)').fill('2026-11-30T12:00')
  await page.getByLabel('Охват',{exact:true}).selectOption('complete')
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
  await page.getByText('Предложения ручных сроков',{exact:true}).click()
  const selects=page.locator('.job tbody select')
  assert.ok(await selects.count()>0)
  for(const select of await selects.all())await select.selectOption({index:1})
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
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1))
  console.log('IMPORT_BROWSER_SUCCESS_REPEAT_CANCEL_OK')
}finally{await browser.close()}
