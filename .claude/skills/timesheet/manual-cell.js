const page = await browser.getPage("91D2E0D05DFA96558C0449FB0E40F680", "deltek");
const job = JSON.parse(await readFile("manual-cell.json"));
const DAY = {Sun:0,Mon:1,Tue:2,Wed:3,Thu:4,Fri:5,Sat:6}[job.day];

// dismiss open popup
await page.evaluate(()=>{const r=document.getElementById('regHrs');if(r&&r.offsetParent!==null){const b=document.querySelector('.gridHeader')||document.querySelector('.breadcrumbs');if(b)b.click();}});
await page.waitForTimeout(1000);

// scroll target row (grid 0, given index) into view and click it
const rowInfo = await page.evaluate((idx)=>{
  const g=document.querySelectorAll('.gridBody.absolute')[0];
  const r=g.querySelectorAll('tr')[idx];
  r.scrollIntoView({block:'center'});
  return {txt:Array.from(r.querySelectorAll('td')).map(x=>x.textContent.trim()).slice(0,6).join('|')};
}, job.idx);
console.log("row:", rowInfo.txt);
await page.waitForTimeout(1200);
const rc = await page.evaluate((idx)=>{
  const g=document.querySelectorAll('.gridBody.absolute')[0];
  const r=g.querySelectorAll('tr')[idx];
  const b=r.getBoundingClientRect();
  return {x:Math.round(b.x+120),y:Math.round(b.y+b.height/2)};
}, job.idx);
await page.mouse.click(rc.x, rc.y);
await page.waitForTimeout(1800);

// find day inputs, scroll target into view, click
const cell = await page.evaluate((d)=>{
  const ins=Array.from(document.querySelectorAll('input.input-element.number_input')).filter(i=>i.offsetParent!==null);
  ins.sort((a,b)=>a.getBoundingClientRect().x-b.getBoundingClientRect().x);
  if(ins.length<7) return {err:'only '+ins.length+' inputs'};
  ins[d].scrollIntoView({block:'center'});
  return {n:ins.length};
}, DAY);
if(cell.err){ console.log(JSON.stringify({status:'no_inputs',detail:cell.err})); }
else {
  await page.waitForTimeout(1000);
  const c = await page.evaluate((d)=>{
    const ins=Array.from(document.querySelectorAll('input.input-element.number_input')).filter(i=>i.offsetParent!==null);
    ins.sort((a,b)=>a.getBoundingClientRect().x-b.getBoundingClientRect().x);
    const r=ins[d].getBoundingClientRect();
    return {x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2),val:ins[d].value};
  }, DAY);
  console.log("cell:", JSON.stringify(c));
  await page.mouse.click(c.x,c.y);
  await page.waitForTimeout(1500);
  const open = await page.evaluate(()=>!!(document.getElementById('regHrs')&&document.getElementById('regHrs').offsetParent!==null));
  if(!open){ console.log(JSON.stringify({status:'popup_not_open'})); }
  else {
    await page.evaluate(([h,cm])=>{
      const reg=document.getElementById('regHrs');
      reg.focus(); reg.select(); reg.value=String(h);
      reg.dispatchEvent(new Event('input',{bubbles:true}));
      reg.dispatchEvent(new Event('change',{bubbles:true}));
      reg.dispatchEvent(new Event('blur',{bubbles:true}));
      const ce=document.getElementById('commentEntry');
      ce.focus(); ce.textContent=cm;
      ce.dispatchEvent(new InputEvent('input',{bubbles:true,data:cm,inputType:'insertText'}));
      ce.dispatchEvent(new Event('change',{bubbles:true}));
      ce.dispatchEvent(new Event('blur',{bubbles:true}));
      const f=document.querySelector('input[name="commentDdwn"]');
      if(f){f.value=cm;f.dispatchEvent(new Event('input',{bubbles:true}));f.dispatchEvent(new Event('change',{bubbles:true}));}
    },[job.hours, job.comment]);
    await page.waitForTimeout(600);
    const chk = await page.evaluate(([h,cm])=>({
      reg:document.getElementById('regHrs').value,
      cmt:document.getElementById('commentEntry').textContent,
      ok:document.getElementById('commentEntry').textContent===cm
    }),[job.hours,job.comment]);
    console.log("preSave:", JSON.stringify(chk));
    if(!chk.ok){ console.log(JSON.stringify({status:'comment_not_set'})); }
    else {
      await page.evaluate(()=>{for(const el of document.querySelectorAll('span,button')){if(el.textContent.trim()==='Save'&&el.offsetParent!==null){el.click();return;}}});
      await page.waitForTimeout(4000);
      console.log(JSON.stringify({status:'saved'}));
    }
  }
}
