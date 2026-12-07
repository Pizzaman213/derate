import { crc32, inflateSync } from 'node:zlib';
import { LocalStoreError } from './localStore.ts';

type ImageInfo = { mime: string; width: number; height: number };
const MAX_PIXELS = 16_777_216;
const MAX_INFLATED_BYTES = 128 * 1024 * 1024;
function invalid(): never { throw new LocalStoreError(400, 'Malformed, truncated or oversized PNG, JPEG or WebP image'); }
function dimensions(width: number, height: number): void {
  if (!width || !height || width > 16384 || height > 16384 || width * height > MAX_PIXELS) invalid();
}
function png(bytes: Buffer): ImageInfo {
  let at = 8;
  let width = 0, height = 0, depth = 0, channels = 0, interlace = 0;
  let palette = false, ended = false, dataEnded = false;
  const compressed: Buffer[] = [];
  while (at + 12 <= bytes.length) {
    const length = bytes.readUInt32BE(at);
    if (length > bytes.length - at - 12) invalid();
    const name = bytes.toString('ascii', at + 4, at + 8);
    if (!/^[A-Za-z]{4}$/.test(name) || (bytes[at + 6]! & 32)) invalid();
    const data = bytes.subarray(at + 8, at + 8 + length);
    if (crc32(bytes.subarray(at + 4, at + 8 + length)) !== bytes.readUInt32BE(at + 8 + length)) invalid();
    if (at === 8 && name !== 'IHDR') invalid();
    if (name === 'IHDR') {
      if (at !== 8 || length !== 13) invalid();
      width = data.readUInt32BE(0); height = data.readUInt32BE(4); depth = data[8]!;
      dimensions(width, height);
      const type = data[9]!;
      channels = ({ 0: 1, 2: 3, 3: 1, 4: 2, 6: 4 } as Record<number, number>)[type] ?? 0;
      const depths = type === 0 ? [1, 2, 4, 8, 16] : type === 3 ? [1, 2, 4, 8] : [8, 16];
      interlace = data[12]!;
      if (!channels || !depths.includes(depth) || data[10] !== 0 || data[11] !== 0 || interlace > 1) invalid();
    } else if (name === 'PLTE') {
      if (palette || compressed.length || !length || length % 3 || length > 768) invalid();
      if (bytes[25] === 0 || bytes[25] === 4 || (bytes[25] === 3 && length / 3 > 2 ** depth)) invalid();
      palette = true;
    } else if (name === 'IDAT') {
      if (dataEnded || (bytes[25] === 3 && !palette)) invalid();
      compressed.push(data);
    } else if (name === 'IEND') {
      if (length || !compressed.length || at + 12 !== bytes.length) invalid();
      ended = true; break;
    } else {
      if (compressed.length) dataEnded = true;
      // Unknown critical chunks cannot be safely interpreted. Animated PNG is not supported.
      if (!(bytes[at + 4]! & 32) || ['acTL', 'fcTL', 'fdAT'].includes(name)) invalid();
    }
    at += length + 12;
  }
  if (!ended) invalid();
  const passes = interlace ? [[0, 0, 8, 8], [4, 0, 8, 8], [0, 4, 4, 8], [2, 0, 4, 4], [0, 2, 2, 4], [1, 0, 2, 2], [0, 1, 1, 2]] : [[0, 0, 1, 1]];
  const rows = passes.map(([x, y, dx, dy]) => {
    const w = Math.max(0, Math.ceil((width - x!) / dx!));
    const h = Math.max(0, Math.ceil((height - y!) / dy!));
    return { count: w ? h : 0, size: 1 + Math.ceil(w * channels * depth / 8) };
  });
  const expected = rows.reduce((sum, row) => sum + row.count * row.size, 0);
  if (expected > MAX_INFLATED_BYTES) invalid();
  const input = Buffer.concat(compressed);
  let raw: Buffer;
  try {
    const result: unknown = inflateSync(input, { maxOutputLength: expected, info: true });
    if (!result || typeof result !== 'object' || !('buffer' in result) ||
        !Buffer.isBuffer(result.buffer) || !('engine' in result)) invalid();
    const engine = result.engine;
    if (!engine || typeof engine !== 'object' || !('bytesWritten' in engine) ||
        engine.bytesWritten !== input.length) invalid();
    raw = result.buffer;
  } catch { return invalid(); }
  if (raw.length !== expected) invalid();
  let offset = 0;
  for (const row of rows) for (let index = 0; index < row.count; index++, offset += row.size) if (raw[offset]! > 4) invalid();
  return { mime: 'image/png', width, height };
}

// JPEG/WebP validation is container/scan validation, not a full entropy codec decode.
function jpeg(bytes: Buffer): ImageInfo {
  let at = 2, width = 0, height = 0, components = 0, scans = 0;
  let quantization = false, huffman = false;
  while (at < bytes.length) {
    if (bytes[at++] !== 255) invalid();
    while (bytes[at] === 255) at++;
    const marker = bytes[at++];
    if (marker === 217) {
      if (!scans || at !== bytes.length) invalid();
      return { mime: 'image/jpeg', width, height };
    }
    if (marker === undefined || marker === 0 || marker === 216 || (marker >= 208 && marker <= 215)) invalid();
    if (at + 2 > bytes.length) invalid();
    const length = bytes.readUInt16BE(at);
    if (length < 2 || at + length > bytes.length) invalid();
    const end = at + length;
    if ([192, 193, 194].includes(marker)) {
      if (width || length < 8 || bytes[at + 2] !== 8) invalid();
      height = bytes.readUInt16BE(at + 3); width = bytes.readUInt16BE(at + 5); components = bytes[at + 7]!;
      if (![1, 3, 4].includes(components) || length !== 8 + 3 * components) invalid();
      dimensions(width, height);
    } else if (marker === 219) {
      let pos = at + 2;
      while (pos < end) {
        const table = bytes[pos++]!;
        if ((table & 15) > 3 || (table >> 4) > 1) invalid();
        pos += (table >> 4) ? 128 : 64;
      }
      if (pos !== end || length === 2) invalid();
      quantization = true;
    } else if (marker === 196) {
      let pos = at + 2;
      while (pos < end) {
        const table = bytes[pos++]!;
        if ((table & 15) > 3 || (table >> 4) > 1 || pos + 16 > end) invalid();
        let count = 0, slots = 1;
        for (let i = 0; i < 16; i++) { const n = bytes[pos++]!; count += n; slots = slots * 2 - n; if (slots < 0) invalid(); }
        if (!count || count > 256) invalid();
        pos += count;
      }
      if (pos !== end || length === 2) invalid();
      huffman = true;
    } else if (marker === 218) {
      const count = bytes[at + 2]!;
      if (!width || !quantization || !huffman || !count || count > components || length !== 6 + 2 * count) invalid();
      at = end;
      let payload = 0;
      while (at < bytes.length) {
        if (bytes[at] !== 255) { at++; payload++; continue; }
        if (bytes[at + 1] === 0) { at += 2; payload++; continue; }
        if (bytes[at + 1]! >= 208 && bytes[at + 1]! <= 215) { at += 2; continue; }
        break;
      }
      if (!payload) invalid();
      scans++; continue;
    } else if (!((marker >= 224 && marker <= 239) || marker === 254 || marker === 221)) invalid();
    at = end;
  }
  return invalid();
}
function webp(bytes: Buffer): ImageInfo {
  if (bytes.length < 20 || bytes.readUInt32LE(4) + 8 !== bytes.length) invalid();
  let at = 12, width = 0, height = 0, extended: { width: number; height: number } | undefined;
  while (at + 8 <= bytes.length) {
    const name = bytes.toString('ascii', at, at + 4), length = bytes.readUInt32LE(at + 4);
    const start = at + 8, end = start + length;
    if (end + (length & 1) > bytes.length || ((length & 1) && bytes[end] !== 0)) invalid();
    if (name === 'VP8X') {
      if (at !== 12 || length !== 10 || bytes[start]! & 0xc3 || bytes.readUIntLE(start + 1, 3) !== 0 || bytes[start]! & 2) invalid();
      extended = { width: 1 + bytes.readUIntLE(start + 4, 3), height: 1 + bytes.readUIntLE(start + 7, 3) };
      dimensions(extended.width, extended.height);
    } else if (name === 'VP8 ') {
      if (width || length <= 10 || bytes[start]! & 1 || !bytes.subarray(start + 3, start + 6).equals(Buffer.from([157, 1, 42]))) invalid();
      const tag = bytes.readUIntLE(start, 3), partition = tag >>> 5;
      if (((tag >>> 1) & 7) > 3 || !(tag & 16) || !partition || partition + 10 >= length) invalid();
      width = bytes.readUInt16LE(start + 6) & 16383; height = bytes.readUInt16LE(start + 8) & 16383;
    } else if (name === 'VP8L') {
      if (width || length <= 5 || bytes[start] !== 47) invalid();
      const bits = bytes.readUInt32LE(start + 1);
      if (bits >>> 29) invalid();
      width = (bits & 16383) + 1; height = ((bits >>> 14) & 16383) + 1;
    } else if (!extended || !['ALPH', 'ICCP', 'EXIF', 'XMP '].includes(name) || !length) invalid();
    at = end + (length & 1);
  }
  dimensions(width, height);
  if (at !== bytes.length || (extended && (extended.width !== width || extended.height !== height))) invalid();
  return { mime: 'image/webp', width, height };
}
export function imageInfo(bytes: Buffer): ImageInfo {
  if (bytes.length >= 8 && bytes.subarray(0, 8).equals(Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]))) return png(bytes);
  if (bytes.length >= 4 && bytes[0] === 255 && bytes[1] === 216) return jpeg(bytes);
  if (bytes.length >= 12 && bytes.toString('ascii', 0, 4) === 'RIFF' && bytes.toString('ascii', 8, 12) === 'WEBP') return webp(bytes);
  return invalid();
}
