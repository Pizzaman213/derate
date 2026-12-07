import { readFile, stat } from 'node:fs/promises';
import { resolve, sep, extname } from 'node:path';

const mediaTypes: Record<string, string> = {
  '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css',
  '.wasm': 'application/wasm', '.ttf': 'font/ttf', '.woff': 'font/woff',
  '.woff2': 'font/woff2', '.svg': 'image/svg+xml', '.png': 'image/png',
  '.jpeg': 'image/jpeg', '.jpg': 'image/jpeg', '.webp': 'image/webp',
  '.gif': 'image/gif', '.ico': 'image/x-icon', '.zip': 'application/zip',
  '.hdr': 'application/octet-stream', '.json': 'application/json',
};

export async function ownedStaticAsset(request: Request): Promise<Response | undefined> {
  if (!['GET', 'HEAD'].includes(request.method)) return;
  const path = new URL(request.url).pathname;
  if (!path.startsWith('/cadam/')) return;
  let relative: string;
  try { relative = decodeURIComponent(path.slice('/cadam/'.length)); }
  catch { return Response.json({ error: 'Invalid asset path' }, { status: 400 }); }
  const root = resolve('.output/public');
  const filename = resolve(root, relative);
  const type = mediaTypes[extname(filename).toLowerCase()];
  if (!type || !filename.startsWith(root + sep)) return;
  try {
    const info = await stat(filename);
    if (!info.isFile()) return;
    return new Response(request.method === 'HEAD' ? null : await readFile(filename), {
      headers: { 'Content-Type': type, 'Content-Length': String(info.size),
        'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'private, max-age=0' },
    });
  } catch (error) {
    if (error && typeof error === 'object' && 'code' in error &&
        ['ENOENT', 'ENOTDIR'].includes(String(error.code))) return;
    throw error;
  }
}
