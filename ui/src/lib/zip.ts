/** Minimal uncompressed ZIP writer for uploading a selected folder as one archive. */

export type ZipEntry = { path: string; file: Blob };

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c >>> 0;
  }
  return table;
})();

export function crc32(bytes: Uint8Array, previous = 0): number {
  let crc = ~previous >>> 0;
  for (let i = 0; i < bytes.length; i++) crc = CRC_TABLE[(crc ^ bytes[i]) & 0xff] ^ (crc >>> 8);
  return ~crc >>> 0;
}

const UTF8_FLAG = 0x0800;
const DOS_DATE_1980 = 0x21;
const LIMIT = 0xffffffff;

function header(size: number, fields: [number, number][]): Uint8Array<ArrayBuffer> {
  const buffer = new Uint8Array(size);
  const view = new DataView(buffer.buffer);
  let offset = 0;
  for (const [value, width] of fields) {
    if (width === 4) view.setUint32(offset, value >>> 0, true); else view.setUint16(offset, value, true);
    offset += width;
  }
  return buffer;
}

/** Store entries without compression; names are UTF-8 and flagged as such. */
export async function storeZip(entries: ZipEntry[]): Promise<Blob> {
  if (entries.length >= 0xffff) throw new Error('文件数量过多，无法打包');
  const encoder = new TextEncoder();
  const parts: BlobPart[] = [];
  const central: Uint8Array<ArrayBuffer>[] = [];
  let offset = 0;
  for (const entry of entries) {
    const name = encoder.encode(entry.path.replace(/\\/g, '/'));
    const crc = crc32(new Uint8Array(await entry.file.arrayBuffer()));
    const size = entry.file.size;
    if (size >= LIMIT || offset + size + 30 + name.length >= LIMIT) throw new Error('文件夹过大，无法打包');
    const local = header(30, [[0x04034b50, 4], [20, 2], [UTF8_FLAG, 2], [0, 2], [0, 2], [DOS_DATE_1980, 2],
      [crc, 4], [size, 4], [size, 4], [name.length, 2], [0, 2]]);
    central.push(header(46, [[0x02014b50, 4], [20, 2], [20, 2], [UTF8_FLAG, 2], [0, 2], [0, 2], [DOS_DATE_1980, 2],
      [crc, 4], [size, 4], [size, 4], [name.length, 2], [0, 2], [0, 2], [0, 2], [0, 2], [0, 4], [offset, 4]]), name);
    parts.push(local, name, entry.file);
    offset += local.length + name.length + size;
  }
  const directorySize = central.reduce((total, part) => total + part.length, 0);
  const end = header(22, [[0x06054b50, 4], [0, 2], [0, 2], [entries.length, 2], [entries.length, 2],
    [directorySize, 4], [offset, 4], [0, 2]]);
  return new Blob([...parts, ...central, end], { type: 'application/zip' });
}
