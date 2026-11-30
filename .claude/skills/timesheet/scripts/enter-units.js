// enter-units.js — add Units rows, fill quantities, write and verify cell comments.
// Usage: write units.json to ~/.dev-browser/tmp, then
//   dev-browser --connect http://127.0.0.1:9222 --timeout 300 run enter-units.js
// units.json: [{"s":"2108-00925","phase":"Engineering Survey","task":"Field Survey","unit":"GPSDY",
//               "qty":{"Mon":1,"Tue":1},"comments":{"Mon":"...","Tue":"..."}}]
// Omit "task" when the phase has none. Rows already on the sheet (same project + unit) are not re-added.
// DOM facts: toggle is li.page-mode "Units"; new-line inputs need .focus() (coordinate clicks land in
// day cells under the frozen pane); cell popup has #totUnits and contenteditable #unitsCommentEntry,
// whose offsetParent is null even when visible, so test #totUnits for "popup open".
const tabs = await browser.listPages();
const tab = tabs.find(t => t.url && t.url.includes('deltekfirst.com'));
if (!tab) throw new Error('no_deltek_tab: connect with --connect http://127.0.0.1:9222');
const page = await browser.getPage(tab.id);
const jobs = JSON.parse(await readFile('units.json'));
const D = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 };
const out = [];
const dlg = () => page.evaluate(() => { const d = [...document.querySelectorAll('.ui-dialog,[role=dialog]')].find(d => d.offsetParent); return d ? d.innerText.slice(0, 300) : null; });
const openUnits = async () => {
  await page.reload(); await page.waitForTimeout(6000);
  await page.evaluate(() => [...document.querySelectorAll('li.page-mode')].find(e => e.textContent.trim() === 'Units').click());
  await page.waitForTimeout(3000);
};
const rowExists = (j) => page.evaluate((j) => [...document.querySelectorAll('.gridBody.absolute tr')].some(r => r.offsetParent && r.textContent.includes(j.s) && r.textContent.includes(j.unit)), j);

for (const j of jobs) {
  await openUnits();
  if (!(await rowExists(j))) {
    await page.evaluate(() => [...document.querySelectorAll('button')].find(e => e.textContent.trim() === '+Add Line' && e.offsetParent).click());
    await page.waitForTimeout(2000);
    await page.evaluate(() => [...document.querySelectorAll('.gridBody input.search-input')].find(i => i.offsetParent && !i.className.includes('locked') && !i.value).focus());
    await page.waitForTimeout(400);
    await page.keyboard.type(j.s, { delay: 80 }); await page.waitForTimeout(4000);
    let miss = null;
    for (const t of [j.s, j.phase].concat(j.task ? [j.task] : [])) {
      const c = await page.evaluate((t) => { const d = [...document.querySelectorAll('.ui-dialog,[role=dialog]')].find(d => d.offsetParent); if (!d) return null; const r = [...d.querySelectorAll('tr')].filter(r => r.offsetParent && r.textContent.includes(t)).sort((a, b) => a.textContent.length - b.textContent.length)[0]; if (!r) return null; const b = r.querySelector('td').getBoundingClientRect(); return { x: b.x + b.width / 2, y: b.y + b.height / 2 }; }, t);
      if (!c) { miss = t; break; }
      await page.mouse.move(c.x, c.y); await page.mouse.down(); await page.mouse.up(); await page.waitForTimeout(1500);
    }
    if (miss) { out.push({ unit: j.unit, err: 'lookup_miss ' + miss }); continue; }
    await page.evaluate(() => { const b = [...document.querySelectorAll('span,button')].find(e => e.offsetParent && e.textContent.trim() === 'Select'); b && b.click(); });
    await page.waitForTimeout(2500);
    await page.evaluate(() => { const i = [...document.querySelectorAll('.gridBody input.search-input')].filter(i => i.offsetParent && !i.className.includes('locked')); const u = i[i.length - 1]; u.focus(); u.select(); });
    await page.waitForTimeout(500);
    await page.keyboard.type(j.unit, { delay: 80 }); await page.keyboard.press('Tab'); await page.waitForTimeout(3000);
    const d1 = await dlg(); if (d1) { out.push({ unit: j.unit, err: 'unit_rejected', dlg: d1 }); continue; }
    for (const [day, q] of Object.entries(j.qty)) {
      await page.evaluate((idx) => { const n = [...document.querySelectorAll('.gridBody input.number_input')].filter(i => i.offsetParent); n[idx].focus(); n[idx].select(); }, D[day]);
      await page.waitForTimeout(500); await page.keyboard.type(String(q), { delay: 80 }); await page.keyboard.press('Tab'); await page.waitForTimeout(1500);
    }
    await page.evaluate(() => { const b = [...document.querySelectorAll('span,button')].find(e => e.offsetParent && e.textContent.trim() === 'Save'); b && b.click(); });
    await page.waitForTimeout(5000);
    const d2 = await dlg(); if (d2) { out.push({ unit: j.unit, err: 'save_dialog', dlg: d2 }); continue; }
  }
  // Comments, then read back after a reload.
  for (const [day, c] of Object.entries(j.comments || {})) {
    const res = { unit: j.unit, day };
    for (const pass of ['write', 'verify']) {
      await openUnits();
      const rc = await page.evaluate((j) => { for (const g of document.querySelectorAll('.gridBody.absolute')) { const r = [...g.querySelectorAll('tr')].find(r => r.offsetParent && r.textContent.includes(j.s) && r.textContent.includes(j.unit)); if (r) { r.scrollIntoView({ block: 'center' }); const b = r.querySelectorAll('td')[1].getBoundingClientRect(); return { x: b.x + b.width / 2, y: b.y + b.height / 2 }; } } return null; }, j);
      if (!rc) { res.err = 'row_not_found'; break; }
      await page.mouse.click(rc.x, rc.y); await page.waitForTimeout(1000);
      const ip = await page.evaluate((di) => { const ins = [...document.querySelectorAll('input.input-element.number_input')].filter(i => i.offsetParent).sort((a, b) => a.getBoundingClientRect().x - b.getBoundingClientRect().x); const r = ins[di].getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2, v: ins[di].value }; }, D[day]);
      await page.mouse.click(ip.x, ip.y); await page.waitForTimeout(1800);
      if (!(await page.evaluate(() => !!document.getElementById('totUnits')?.offsetParent))) { res.err = 'popup_not_open'; break; }
      if (pass === 'verify') { res.qty = ip.v; res.saved = await page.evaluate(() => document.getElementById('unitsCommentEntry').textContent); res.ok = res.saved === c && parseFloat(ip.v) === Number(j.qty[day]); break; }
      await page.evaluate((c) => { const ce = document.getElementById('unitsCommentEntry'); ce.focus(); ce.textContent = c; ce.dispatchEvent(new InputEvent('input', { bubbles: true, data: c, inputType: 'insertText' })); ['change', 'blur'].forEach(t => ce.dispatchEvent(new Event(t, { bubbles: true }))); const f = document.querySelector('input[name="unitsCommentDdwn"]'); if (f) { f.value = c; f.dispatchEvent(new Event('input', { bubbles: true })); } }, c);
      await page.evaluate(() => { const s = [...document.querySelectorAll('span')].find(el => el.textContent.trim() === 'Save' && el.offsetParent); s && s.click(); });
      await page.waitForTimeout(2500);
    }
    out.push(res);
  }
}
console.log(JSON.stringify(out, null, 2));
