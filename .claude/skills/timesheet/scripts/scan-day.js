// scan-day.js — Dump every populated cell in ONE day's column via direct grid read.
// No popups opened — reads grid0 (project rows) against grid3 (right-pane day cells)
// by matching row index. Authoritative; immune to the pinned-row popup bug.
//
// Usage:
//   dev-browser --connect --timeout 10 <<'EOF'
//   await writeFile("scan-day.json", JSON.stringify({ day: "Tue" }));
//   console.log("written");
//   EOF
//   dev-browser --connect --timeout 30 run scripts/scan-day.js
//
// Output: { day, cells: [ { idx, hours, proj } ], total }
// Use to spot strays (a value on a row you didn't intend) and confirm placement.

const DAY_INDEX = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 };

const tabs = await browser.listPages();
const deltekTab = tabs.find(t => t.url && t.url.includes('deltekfirst.com'));
if (!deltekTab) {
  console.log(JSON.stringify({ success: false, error: "no_deltek_tab" }));
} else {
  const page = await browser.getPage(deltekTab.id);
  let day = "Tue";
  try { day = (JSON.parse(await readFile("scan-day.json")).day) || day; } catch (e) {}
  const di = DAY_INDEX[day];

  const cells = await page.evaluate((di) => {
    const g0 = document.querySelectorAll('.gridBody.absolute')[0];
    const g3 = document.querySelectorAll('.gridBody.absolute')[3];
    const rows0 = Array.from(g0.querySelectorAll('tr'));
    const rows3 = Array.from(g3.querySelectorAll('tr'));
    const out = [];
    for (let i = 0; i < rows0.length; i++) {
      if (rows0[i].offsetParent === null) continue;
      const dc = Array.from(rows3[i].querySelectorAll('td')).map(td => td.textContent.trim());
      const v = dc[di];
      if (v && v !== '0.00') {
        out.push({ idx: i, hours: v, proj: rows0[i].textContent.replace(/\s+/g, ' ').slice(0, 70) });
      }
    }
    return out;
  }, di);

  const total = cells.reduce((s, c) => s + (parseFloat(c.hours) || 0), 0);
  console.log(JSON.stringify({ day, cells, total: Math.round(total * 100) / 100 }, null, 1));
}
