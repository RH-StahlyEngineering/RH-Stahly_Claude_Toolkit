// Paste this whole file into mcp__claude-in-chrome__javascript_tool on the Deltek timesheet tab.
// It installs window.__ts helpers for the Claude-in-Chrome extension path (Method B).
// Proven end-to-end on the 2026-10-10 week (17 cells + 1 added row, then submitted).
//
// Workflow per cell (real clicks are required, JS-dispatched clicks miss on many rows):
//   1. JS:       await window.__ts.prep('0001-54B25', 'Thu', 'P03.03')  -> [x, y] in screenshot coords
//   2. computer: left_click at [x, y]  (one real click selects the row AND opens the popup;
//                if the popup isn't open, click the same spot again)
//   3. JS:       await window.__ts.fill(5.25, 'comment text')           -> 'ok'
// Verify without popups: window.__grid() for hours and window.__comments() for the comment flag.

const sleep = ms => new Promise(r => setTimeout(r, ms));
const DAY = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 };
// Screenshot frame width / CSS width. Set SHOT_W to the width reported by the screenshot tool.
const SHOT_W = 1568;

const grids = () => document.querySelectorAll('.gridBody.absolute');
const cellText = t => t.textContent.trim() || (t.querySelector('input') || {}).value || '';

window.__ts = {
  sleep,
  // Row index in grid 0. Reads <input> values too, because the selected row renders as inputs.
  rowOf(proj, marker) {
    return Array.from(grids()[0].querySelectorAll('tr')).findIndex(r => {
      const c = Array.from(r.querySelectorAll('td')).map(cellText);
      return c[0] === proj && (!marker || c.includes(marker));
    });
  },
  // Scroll the row into view, re-sync the right pane to the left pane, return click coords.
  async prep(proj, day, marker) {
    const g = grids();
    const idx = this.rowOf(proj, marker);
    if (idx < 0) return 'row_not_found';
    g[0].querySelectorAll('tr')[idx].scrollIntoView({ block: 'center' });
    await sleep(400);
    g[3].scrollTop = g[0].scrollTop; // panes desync after scrollIntoView
    await sleep(400);
    const b = g[3].querySelectorAll('tr')[idx].querySelectorAll('td')[DAY[day]].getBoundingClientRect();
    const s = SHOT_W / innerWidth;
    return [Math.round((b.x + b.width / 2) * s), Math.round((b.y + b.height / 2) * s)];
  },
  // Fill the open popup and save. Writes the comment to #commentEntry (the authoritative field).
  async fill(hours, comment) {
    if (!document.getElementById('regHrs')?.offsetParent) return 'nopopup';
    const reg = document.getElementById('regHrs');
    reg.focus(); reg.select(); reg.value = String(hours);
    ['input', 'change', 'blur'].forEach(t => reg.dispatchEvent(new Event(t, { bubbles: true })));
    const ce = document.getElementById('commentEntry');
    ce.focus(); ce.textContent = comment;
    ce.dispatchEvent(new InputEvent('input', { bubbles: true, data: comment, inputType: 'insertText' }));
    ['change', 'blur'].forEach(t => ce.dispatchEvent(new Event(t, { bubbles: true })));
    await sleep(300);
    if (ce.textContent !== comment) return 'comment_not_set';
    const sv = Array.from(document.querySelectorAll('span')).filter(e => e.textContent.trim() === 'Save' && e.offsetParent).pop();
    if (sv) sv.click(); // no visible Save = Deltek already auto-saved
    await sleep(1200);
    document.querySelector('.timekeeper-header, .breadcrumbs, .gridHeader')?.click(); // close popup
    await sleep(600);
    return 'ok';
  },
};

// Every populated cell: "gridIdx:row project marker Sun|Mon|...|Sat", plus the totals row.
window.__grid = () => {
  const g = grids(); const out = [];
  [[0, 3], [1, 4]].forEach(([a, b]) => g[a].querySelectorAll('tr').forEach((r, i) => {
    const c = Array.from(r.querySelectorAll('td')).map(cellText);
    const v = Array.from(g[b].querySelectorAll('tr')[i]?.querySelectorAll('td') || []).slice(0, 7).map(t => t.textContent.trim());
    if (v.some(x => x)) out.push(`${a}:${i} ${c[0]} ${c[5]} ${v.join('|')}`);
  }));
  out.push('TOT ' + Array.from(g[5].querySelectorAll('td')).map(t => t.textContent.trim()).slice(0, 8).join('|'));
  return out.join('\n');
};

// A right-pane cell that holds a comment carries class "moreInfo". Any NO-COMMENT line is a dropped comment.
window.__comments = () => {
  const g = grids(); const out = [];
  g[0].querySelectorAll('tr').forEach((r, i) => {
    const p = r.querySelector('td')?.textContent.trim();
    Array.from(g[3].querySelectorAll('tr')[i]?.querySelectorAll('td') || []).slice(0, 7).forEach((t, d) => {
      if (t.textContent.trim()) out.push(`${i} ${p} d${d} ${t.textContent.trim()} ${t.classList.contains('moreInfo') ? 'C' : 'NO-COMMENT'}`);
    });
  });
  return out.join('\n');
};

'helpers loaded';
