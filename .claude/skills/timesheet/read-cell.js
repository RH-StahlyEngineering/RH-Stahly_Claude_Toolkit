const page = await browser.getPage("91D2E0D05DFA96558C0449FB0E40F680", "deltek");
const jobs = JSON.parse(await readFile("read-cell.json")).jobs;
const DAY={Sun:0,Mon:1,Tue:2,Wed:3,Thu:4,Fri:5,Sat:6};
const res=[];
for(const j of jobs){
  await page.evaluate(()=>{const r=document.getElementById('regHrs');if(r&&r.offsetParent!==null){const b=document.querySelector('.gridHeader')||document.querySelector('.breadcrumbs');if(b)b.click();}});
  await page.waitForTimeout(1000);
  await page.evaluate((i)=>{document.querySelectorAll('.gridBody.absolute')[0].querySelectorAll('tr')[i].scrollIntoView({block:'center'});},j.idx);
  await page.waitForTimeout(1000);
  const rc=await page.evaluate((i)=>{const r=document.querySelectorAll('.gridBody.absolute')[0].querySelectorAll('tr')[i];const b=r.getBoundingClientRect();return{x:Math.round(b.x+120),y:Math.round(b.y+b.height/2)};},j.idx);
  await page.mouse.click(rc.x,rc.y); await page.waitForTimeout(1800);
  const d=DAY[j.day];
  await page.evaluate((dd)=>{const ins=Array.from(document.querySelectorAll('input.input-element.number_input')).filter(i=>i.offsetParent!==null).sort((a,b)=>a.getBoundingClientRect().x-b.getBoundingClientRect().x);if(ins[dd])ins[dd].scrollIntoView({block:'center'});},d);
  await page.waitForTimeout(900);
  const c=await page.evaluate((dd)=>{const ins=Array.from(document.querySelectorAll('input.input-element.number_input')).filter(i=>i.offsetParent!==null).sort((a,b)=>a.getBoundingClientRect().x-b.getBoundingClientRect().x);const r=ins[dd].getBoundingClientRect();return{x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)};},d);
  await page.mouse.click(c.x,c.y); await page.waitForTimeout(1600);
  const v=await page.evaluate(()=>{const r=document.getElementById('regHrs');const ce=document.getElementById('commentEntry');
    return (r&&r.offsetParent!==null)?{hrs:r.value,cmt:ce?ce.textContent:null}:{err:'popup_not_open'};});
  res.push({idx:j.idx,day:j.day,...v});
}
await page.evaluate(()=>{const r=document.getElementById('regHrs');if(r&&r.offsetParent!==null){const b=document.querySelector('.gridHeader')||document.querySelector('.breadcrumbs');if(b)b.click();}});
console.log(JSON.stringify(res,null,1));
