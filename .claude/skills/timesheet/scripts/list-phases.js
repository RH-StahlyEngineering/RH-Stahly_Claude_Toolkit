// list-phases.js — Dump available phases for a project via the +Add Line Lookup dialog,
// then cancel without modifying the timesheet.
//
// Usage:
//   1. Write { project_search } to ~/.dev-browser/tmp/list-phases.json
//   2. dev-browser --connect --timeout 60 run list-phases.js
//
// project_search: NAME keyword (e.g. "Hilger", "Bighorn") — NOT a project number.
//   Deltek's Find Project filter searches project NAME; numeric searches return 0.
//
// Returns: { project: "...", phases: [{code, name}, ...] }
// Always closes the dialog (Cancel) before exiting, even on error.

const tabs = await browser.listPages();
const deltekTab = tabs.find(t => t.url && t.url.includes('deltekfirst.com'));
if (!deltekTab) {
  console.log(JSON.stringify({ success: false, error: "no_deltek_tab" }));
} else {
  const page = await browser.getPage(deltekTab.id);
  const data = JSON.parse(await readFile("list-phases.json"));

  async function cancel() {
    await page.evaluate(() => {
      for (const btn of document.querySelectorAll('button, span')) {
        if (btn.textContent.trim() === 'Cancel' && btn.offsetParent !== null && btn.closest('.ui-dialog')) {
          btn.click();
          return;
        }
      }
    });
    await page.waitForTimeout(800);
  }

  try {
    // Close any open cell-editor popup first
    await page.evaluate(() => {
      const r = document.getElementById('regHrs');
      if (r && r.offsetParent !== null) {
        const b = document.querySelector('.gridHeader') || document.querySelector('.breadcrumbs');
        if (b) b.click();
      }
    });
    await page.waitForTimeout(500);

    // Click +Add Line (accept "+Add Line" or "Add Line")
    const addBtn = await page.evaluate(() => {
      for (const el of document.querySelectorAll('button')) {
        const txt = el.textContent.trim();
        if (/^\+?\s*Add Line$/.test(txt) && el.offsetParent !== null) {
          const r = el.getBoundingClientRect();
          return { x: Math.round(r.x + r.width/2), y: Math.round(r.y + r.height/2) };
        }
      }
      return null;
    });
    if (!addBtn) { console.log(JSON.stringify({ error: "no_add_line_button" })); }
    else {
      await page.mouse.click(addBtn.x, addBtn.y);
      await page.waitForTimeout(2500);

      // Click the unlocked project search input in the new row
      const projInput = await page.evaluate(() => {
        for (const inp of document.querySelectorAll('input.input-element.search-input.searchCol')) {
          if (inp.offsetParent !== null && !inp.className.includes('locked')) {
            const r = inp.getBoundingClientRect();
            return { x: Math.round(r.x + r.width/2), y: Math.round(r.y + r.height/2) };
          }
        }
        return null;
      });
      if (!projInput) { await cancel(); console.log(JSON.stringify({ error: "no_project_input" })); }
      else {
        await page.mouse.click(projInput.x, projInput.y);
        await page.waitForTimeout(400);
        await page.keyboard.type(data.project_search, { delay: 80 });
        await page.waitForTimeout(2500);

        // The Lookup dialog may have a stale "Find Project" filter from a prior add-line run.
        // If filter value doesn't match what we typed, clear and retype it inside the dialog.
        const filterFix = await page.evaluate((search) => {
          const dlg = Array.from(document.querySelectorAll('.ui-dialog')).find(d => d.offsetParent !== null);
          const f = dlg?.querySelector('input[placeholder="Find Project"]');
          if (!f) return { ok: false };
          if (f.value !== search) {
            const rect = f.getBoundingClientRect();
            return { needsRetype: true, x: Math.round(rect.x + rect.width/2), y: Math.round(rect.y + rect.height/2), staleValue: f.value };
          }
          return { ok: true };
        }, data.project_search);
        if (filterFix.needsRetype) {
          await page.mouse.click(filterFix.x, filterFix.y, { clickCount: 3 });
          await page.waitForTimeout(200);
          await page.keyboard.press('Delete');
          await page.waitForTimeout(200);
          await page.keyboard.type(data.project_search, { delay: 80 });
          await page.waitForTimeout(2500);
        }

        // Click the first matching project row — Phase pane is empty until then.
        const projClicked = await page.evaluate((search) => {
          const dlg = Array.from(document.querySelectorAll('.ui-dialog')).find(d => d.offsetParent !== null);
          if (!dlg) return { err: "no_lookup_dialog" };
          for (const r of dlg.querySelectorAll('tr')) {
            if (r.offsetParent === null) continue;
            const t = r.textContent.trim();
            if (t === 'ProjectName' || t.includes('There are no records')) continue;
            if (t.toLowerCase().includes(search.toLowerCase())) {
              const rect = r.getBoundingClientRect();
              r.click();
              return { ok: true, x: Math.round(rect.x + rect.width/2), y: Math.round(rect.y + rect.height/2), text: t.slice(0, 100) };
            }
          }
          return { err: "no_matching_project_row" };
        }, data.project_search);
        if (projClicked.err) { await cancel(); console.log(JSON.stringify({ error: projClicked.err })); }
        else {
          await page.mouse.click(projClicked.x, projClicked.y);
          await page.waitForTimeout(1500);

        // Read the dialog rows. Phases appear under a "Phase / Name" header.
        // Each phase row text looks like: "0003Field Work (Acquisition + Checkpoints)"
        // Project header row text starts with "Project". Task rows live under "Name / Task".
        const result = await page.evaluate(() => {
          const dlg = Array.from(document.querySelectorAll('.ui-dialog')).find(d => d.offsetParent !== null);
          if (!dlg) return { error: "no_lookup_dialog" };
          const rows = Array.from(dlg.querySelectorAll('tr')).filter(r => r.offsetParent !== null && r.textContent.trim());
          let project = null;
          const phases = [];
          let section = null;
          for (const r of rows) {
            const t = r.textContent.trim();
            if (t === 'ProjectName' || t.startsWith('Project') && t.includes('Name') && t.length < 20) { section = 'project'; continue; }
            if (t === 'PhaseName' || (t.startsWith('Phase') && t.includes('Name') && t.length < 20)) { section = 'phase'; continue; }
            if (t === 'NameTask' || (t.startsWith('Name') && t.includes('Task') && t.length < 20)) { section = 'task'; continue; }
            if (t.includes('There are no records')) continue;
            if (section === 'project' && !project) project = t;
            else if (section === 'phase') {
              const m = t.match(/^(\d{4})(.+)$/);
              if (m) phases.push({ code: m[1], name: m[2].trim() });
              else phases.push({ code: null, name: t });
            }
          }
          return { project, phases };
        });

        await cancel();
        console.log(JSON.stringify(result, null, 2));
        }
      }
    }
  } catch (err) {
    await cancel();
    console.log(JSON.stringify({ error: String(err) }));
  }
}
