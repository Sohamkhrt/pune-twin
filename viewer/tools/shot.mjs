// Screenshot the running viewer with Edge over the DevTools protocol (no extra packages).
//   node tools/shot.mjs "<url>" out.png [waitSeconds]
import { spawn } from "node:child_process";
import { writeFileSync } from "node:fs";

const [url, out, wait = "90"] = process.argv.slice(2);
const edge = process.env.EDGE ?? "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";
const port = 9333;
const proc = spawn(edge, [
  `--remote-debugging-port=${port}`, "--remote-debugging-address=127.0.0.1", "--headless=new",
  ...(process.env.GPU ? ["--use-angle=d3d11", "--ignore-gpu-blocklist", "--enable-gpu-rasterization"] : ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]), "--window-size=1100,700", "--user-data-dir=" + process.env.TEMP + "/shot-profile", "about:blank",
], { stdio: "ignore" });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let target;
for (let i = 0; i < 50 && !target; i++) {
  await sleep(300);
  try { target = (await (await fetch(`http://127.0.0.1:${port}/json`)).json()).find((t) => t.type === "page"); } catch {}
}
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((r) => (ws.onopen = r));
let id = 0;
const pending = new Map();
ws.onmessage = (e) => { const m = JSON.parse(e.data); pending.get(m.id)?.(m.result); };
const send = (method, params = {}) => new Promise((r) => { pending.set(++id, r); ws.send(JSON.stringify({ id, method, params })); });
await send("Page.navigate", { url });
const evalJs = async (x) => (await send("Runtime.evaluate", { expression: x, returnByValue: true })).result?.value;
const t0 = Date.now();
while (Date.now() - t0 < Number(wait) * 1000) {
  await sleep(2000);
  const hud = await evalJs("document.getElementById('hud')?.textContent ?? ''");
  if (/loading 0/.test(hud) && !/R0 0 R1 0 R2 0 R3 0/.test(hud)) { await sleep(4000); break; }
}
if (process.env.CLICK) {
  const [x, y] = process.env.CLICK.split(",").map(Number);
  for (const type of ["mousePressed", "mouseReleased"]) await send("Input.dispatchMouseEvent", { type, x, y, button: "left", clickCount: 1, pointerType: "mouse" });
  await sleep(1500);
  console.log(await evalJs("document.getElementById('inspect')?.textContent ?? ''"));
}
console.log(await evalJs("(() => { const c = document.createElement('canvas').getContext('webgl2'); const e = c?.getExtension('WEBGL_debug_renderer_info'); return e ? c.getParameter(e.UNMASKED_RENDERER_WEBGL) : 'no webgl2'; })()"));
console.log(await evalJs("document.getElementById('hud')?.textContent ?? ''"));
writeFileSync(out, Buffer.from((await send("Page.captureScreenshot", { format: "png" })).data, "base64"));
ws.close();
proc.kill();
