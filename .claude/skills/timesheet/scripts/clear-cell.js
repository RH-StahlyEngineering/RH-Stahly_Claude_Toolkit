// clear-cell.js — Blank a single timesheet cell by grid-row index + day.
// Uses the scroll-the-input-into-view fix (lesson #13) so it works even when the
// day-input row renders below the viewport. Use to remove strays that misfired
// onto the wrong row (find them first with scan-day.js).
//
// Usage:
//   dev-browser --connect --timeout 10 <<'EOF'
//   await writeFile("clear-cell.json", JSON.stringify({ idx: 18, day: "Wed" }));
//   console.log("written");
//   EOF
//   dev-browser --connect --timeout 40 run scripts/clear-cell.js
//
// Output: { idx, day, openedVal, cleared }
// NOTE: grid-row indices shift after add/delete/copy — always re-run scan-day.js
// to get a fresh idx immediately before clearing.

const DAY_INDEX = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 };

const tabs = await browser.listPages();
const deltekTab = tabs.find(t => t.url && t.url.includes('deltekfirst.com'));
if (!deltekTab) {
  console.log(JSON.stringify({ success: false, error: "no_deltek_tab" }));
} else {
  const page = await browser.getPage(deltekTab.id);
  const args = JSON.parse(await readFile("clear-cell.json"));
  const di = DAY_INDEX[args.day];

  // reload for a clean, un-pinned state
  await page.reload();
  await page.waitForTimeout(6000);

  // select the target row
  await page.evaluate((i) => {
    const g0 = document.querySelectorAll('.gridBody.absolute')[0];
    const r = g0.querySelectorAll('tr')[i];
    r.scrollIntoView({ block: 'center' });
    r.click();
  }, args.idx);
  await page.waitForTimeout(1200);

  // scroll the target day input into view, then click it (lesson #13)
  await page.evaluate((di) => {
    const inputs = Array.from(document.querySelectorAll('input.input-element.number_input'))
      .filter(i => i.offsetParent !== null);
    inputs.sort((a, b) => a.getBoundingClientRect().x - b.getBoundingClientRect().x);
    if (inputs[di]) inputs[di].scrollIntoView({ block: 'center' });
  }, di);
  await page.waitForTimeout(800);

  const coords = await page.evaluate((di) => {
    const inputs = Array.from(document.querySelectorAll('input.input-element.number_input'))
      .filter(i => i.offsetParent !== null);
    inputs.sort((a, b) => a.getBoundingClientRect().x - b.getBoundingClientRect().x);
    const inp = inputs[di];
    if (!inp) return null;
    const r = inp.getBoundingClientRect();
    return { x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2), val: inp.value };
  }, di);

  if (!coords) { console.log(JSON.stringify({ error: "no_input", idx: args.idx, day: args.day })); }
  else {
    await page.mouse.click(coords.x, coords.y);
    await page.waitForTimeout(1000);
    const open = await page.evaluate(() => { const r = document.getElementById('regHrs'); return r ? r.offsetParent !== null : false; });
    if (!open) { console.log(JSON.stringify({ error: "popup_not_open", coords })); }
    else {
      await page.evaluate(() => {
        const reg = document.getElementById('regHrs');
        reg.focus(); reg.select(); reg.value = '';
        reg.dispatchEvent(new Event('input', { bubbles: true }));
        reg.dispatchEvent(new Event('change', { bubbles: true }));
        reg.dispatchEvent(new Event('blur', { bubbles: true }));
        const ce = document.getElementById('commentEntry');
        if (ce) { ce.focus(); ce.textContent = ''; ce.dispatchEvent(new InputEvent('input', { bubbles: true })); ce.dispatchEvent(new Event('blur', { bubbles: true })); }
      });
      await page.waitForTimeout(500);
      await page.evaluate(() => { for (const el of document.querySelectorAll('span,button')) { if (el.textContent.trim() === 'Save' && el.offsetParent !== null) { el.click(); return; } } });
      await page.waitForTimeout(4000);
      // confirm via reload + direct read
      await page.reload(); await page.waitForTimeout(6000);
      const after = await page.evaluate((args, di) => {
        const g3 = document.querySelectorAll('.gridBody.absolute')[3];
        const cells = Array.from(g3.querySelectorAll('tr')[args.idx].querySelectorAll('td')).map(td => td.textContent.trim());
        return cells[di];
      }, args, di);
      console.log(JSON.stringify({ idx: args.idx, day: args.day, openedVal: coords.val, cleared: (after === '' || after === '0.00'), after }));
    }
  }
}
