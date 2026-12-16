import { createReadStream, existsSync, statSync } from "node:fs";
import { extname, resolve, sep } from "node:path";
import { defineConfig, type Plugin } from "vite";

// The baked chunks live outside the app (data/<area>/bake). Serve them at /bake from disk, read-only,
// only the file types the viewer needs, and never outside that folder.
const ROOT = resolve(process.env.BAKE_DIR ?? "../data/pilot/bake");
const TYPES: Record<string, string> = { ".chk": "application/octet-stream", ".json": "application/json", ".bin": "application/octet-stream" };

export function resolveBakePath(root: string, url: string): string | null {
  let rel: string;
  try {
    rel = decodeURIComponent(url.split("?")[0]!.replace(/^\/bake\//, ""));
  } catch {
    return null;
  }
  const file = resolve(root, rel);
  if (file !== root && !file.startsWith(root + sep)) return null;
  return extname(file) in TYPES ? file : null;
}

function bakeServer(): Plugin {
  return {
    name: "bake-server",
    configureServer(server) {
      server.middlewares.use("/bake", (req, res, next) => {
        const file = resolveBakePath(ROOT, "/bake" + (req.url ?? "/"));
        if (!file || !existsSync(file) || !statSync(file).isFile()) return next();
        res.setHeader("Content-Type", TYPES[extname(file)]!);
        res.setHeader("Cache-Control", "no-store");
        createReadStream(file).pipe(res);
      });
    },
  };
}

export default defineConfig({
  server: { host: "127.0.0.1", port: 5173, strictPort: true },
  plugins: [bakeServer()],
  worker: { format: "es" },
});
