/* The review screen in a demo only (web/pages/time_saved.py): how long the invoice is open until it is approved, for the
   Time saved page, from the moment it was asked for (0 on the page's clock). The time stops data-idle seconds after the
   last key, click, scroll or mouse move. A look at another tab counts, by the same rule, once the person comes back
   (D-447). No other page or build loads this. */
import { fetchWithin, HEADERS } from "./app.js";

const { invoice, idle } = document.getElementById("time-open").dataset;
const visit = String(Date.now());
let seconds = 0;
let last = 0; // counted up to here
let active = 0; // the last sign of somebody
// in a tab not looked at yet, or left for another page: nothing counts until it is shown. One that was in front, by the
// browser's own record, and left while it loaded is a look at another tab.
let gone = document.hidden && !performance.getEntriesByType("visibility-state").some((e) => e.name === "visible");
let kept = 0; // the seconds AP Coder answered that it has

function count() {
  const now = performance.now();
  if (!gone) seconds += Math.max(0, Math.min(now, active + idle * 1000) - last) / 1000;
  last = now;
}

function send() {
  if (seconds === kept) return;
  const now = seconds;
  const body = new URLSearchParams({ visit, seconds: now.toFixed(1) });
  // keepalive: the last one outlives the page, left once the invoice is approved. One that failed is sent again.
  fetchWithin(`/time-saved/open/${invoice}`, { method: "POST", body, headers: HEADERS, credentials: "same-origin", keepalive: true })
    .then((answer) => { if (answer.ok) kept = now; }).catch(() => {});
}

for (const sign of ["keydown", "pointerdown", "pointermove", "wheel", "scroll"]) {
  addEventListener(sign, () => { count(); active = last; }, { capture: true, passive: true });
}
document.addEventListener("visibilitychange", () => {
  count(); // hidden: the time before it; shown again: the time away
  if (!document.hidden) { gone = false; active = last; }
  send();
});
addEventListener("pagehide", () => { if (!document.hidden) count(); gone = true; send(); });
setInterval(() => { if (!document.hidden) count(); send(); }, 5000);
