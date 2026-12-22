/* The review screen in a demo only (web/pages/time_saved.py): how long the invoice is open until it is approved, for the
   Time saved page. Counted while the page is in front and somebody is at it: the time stops data-idle seconds after the
   last key, click, scroll or mouse move, so a coffee or a talk is not counted. No other page or build loads this. */
import { fetchWithin, HEADERS } from "./app.js";

const { invoice, idle } = document.getElementById("time-open").dataset;
const visit = String(Date.now());
let seconds = 0;
let last = performance.now(); // counted up to here
let active = last; // the last sign of somebody
let sent = 0;

function count() {
  const now = performance.now();
  if (!document.hidden) seconds += Math.max(0, Math.min(now, active + idle * 1000) - last) / 1000;
  last = now;
}

function send() {
  if (seconds === sent) return;
  sent = seconds;
  const body = new URLSearchParams({ visit, seconds: seconds.toFixed(1) });
  // keepalive: the last one outlives the page, left once the invoice is approved
  fetchWithin(`/time-saved/open/${invoice}`, { method: "POST", body, headers: HEADERS, credentials: "same-origin", keepalive: true }).catch(() => {});
}

for (const sign of ["keydown", "pointerdown", "pointermove", "wheel", "scroll"]) {
  addEventListener(sign, () => { count(); active = last; }, { capture: true, passive: true });
}
document.addEventListener("visibilitychange", () => {
  // the event comes once hidden is set: the time before it is counted here, the time away is not
  const now = performance.now();
  if (document.hidden) seconds += Math.max(0, Math.min(now, active + idle * 1000) - last) / 1000;
  else active = now;
  last = now;
  send();
});
addEventListener("pagehide", () => { count(); send(); });
setInterval(() => { count(); send(); }, 5000);
