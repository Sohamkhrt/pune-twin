// Decodes one chunk off the main thread and hands back ready-made buffers.
import { unpack } from "./chunk";
import { buildChunk, type ChunkMeshes, type MeshData } from "./mesh";

export interface Request {
  id: number;
  url: string;
  tier: number;
  pedKinds: string[];
}
export type Response = { id: number; meshes: ChunkMeshes } | { id: number; error: string };

function buffers(c: ChunkMeshes): Transferable[] {
  const out: Transferable[] = [c.groundGrid.buffer];
  for (const m of [c.ground, c.roads, c.peds, c.buildings] as (MeshData | null)[]) {
    if (m) out.push(m.pos.buffer, m.nor.buffer, m.col.buffer, m.prov.buffer, m.feat.buffer, m.idx.buffer);
  }
  if (c.controls) out.push(c.controls.pos.buffer, c.controls.kind.buffer);
  if (c.lamps) out.push(c.lamps.buffer);
  return out as Transferable[];
}

self.onmessage = async (e: MessageEvent<Request>) => {
  const { id, url, tier, pedKinds } = e.data;
  try {
    const r = await fetch(url);
    if (!r.ok) throw new Error(`${r.status} ${url}`);
    const meshes = buildChunk(unpack(await r.arrayBuffer()), tier, pedKinds);
    (self as unknown as Worker).postMessage({ id, meshes } satisfies Response, buffers(meshes));
  } catch (err) {
    (self as unknown as Worker).postMessage({ id, error: String(err) } satisfies Response);
  }
};
