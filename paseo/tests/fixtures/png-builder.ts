// Builds PNG files for the tests with Node alone, and decodes them back with a plain whole-buffer
// decoder. Nothing here is shared with server/png-stream.ts, so the decoder under test is checked
// against an independent implementation of the format.

import * as zlib from 'node:zlib';

/** The 8 bytes every PNG file starts with. */
export const PNG_SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

/** An 8-bit image held in memory, rows top to bottom, pixels left to right. */
export interface RawImage {
  width: number;
  height: number;

  /** 3 for RGB, 4 for RGBA. */
  channels: 3 | 4;

  /** `width * height * channels` bytes. */
  pixels: Buffer;
}

/** The IHDR fields; any of them can be set to a value the format or the decoder refuses. */
export interface IhdrFields {
  width: number;
  height: number;
  bitDepth?: number;
  colorType?: number;
  compressionMethod?: number;
  filterMethod?: number;
  interlaceMethod?: number;
}

/** How `buildPng` lays out the file. */
export interface BuildOptions {
  /** Filter type for every row, or one per row (repeated when shorter than the height). Default 0. */
  filter?: number | number[];

  /** Split the compressed data into IDAT chunks of at most this many bytes. Default: one IDAT. */
  idatSplit?: number;

  /** Chunks placed between IHDR and the first IDAT. */
  chunksBeforeIdat?: Buffer[];

  /** Replaces the compressed data, for files whose data does not match the header. */
  compressedData?: Buffer;

  /** Overrides IHDR fields after they are taken from the image. */
  ihdr?: Partial<IhdrFields>;

  /** Leave out the IEND chunk. */
  omitIend?: boolean;

  /** Bytes appended after IEND. */
  trailingBytes?: Buffer;
}

let crcTable: Uint32Array | undefined;

/** CRC-32 as PNG defines it. */
export function crc32(data: Uint8Array): number {
  if (crcTable === undefined) {
    crcTable = new Uint32Array(256);
    for (let n = 0; n < 256; n++) {
      let c = n;
      for (let k = 0; k < 8; k++) {
        c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
      }
      crcTable[n] = c >>> 0;
    }
  }
  let crc = 0xffffffff;
  for (let i = 0; i < data.length; i++) {
    crc = crcTable[(crc ^ data[i]) & 0xff] ^ (crc >>> 8);
  }
  return (crc ^ 0xffffffff) >>> 0;
}

/** Frames `data` as one chunk with a correct CRC. */
export function encodeChunk(type: string, data: Uint8Array): Buffer {
  const chunk = Buffer.alloc(12 + data.length);
  chunk.writeUInt32BE(data.length, 0);
  chunk.write(type, 4, 4, 'latin1');
  Buffer.from(data.buffer, data.byteOffset, data.length).copy(chunk, 8);
  chunk.writeUInt32BE(crc32(chunk.subarray(4, 8 + data.length)), 8 + data.length);
  return chunk;
}

/** Frames a chunk whose length field says `declaredLength`, whatever the data really holds. */
export function encodeChunkWithLength(type: string, data: Uint8Array, declaredLength: number): Buffer {
  const chunk = encodeChunk(type, data);
  chunk.writeUInt32BE(declaredLength, 0);
  return chunk;
}

/** The 13-byte IHDR data; unspecified fields take the values of an 8-bit RGB image. */
export function ihdrData(fields: IhdrFields): Buffer {
  const data = Buffer.alloc(13);
  data.writeUInt32BE(fields.width, 0);
  data.writeUInt32BE(fields.height, 4);
  data[8] = fields.bitDepth ?? 8;
  data[9] = fields.colorType ?? 2;
  data[10] = fields.compressionMethod ?? 0;
  data[11] = fields.filterMethod ?? 0;
  data[12] = fields.interlaceMethod ?? 0;
  return data;
}

/** The signature followed by the given chunks. */
export function assemblePng(chunks: Buffer[]): Buffer {
  return Buffer.concat([PNG_SIGNATURE, ...chunks]);
}

/** Applies the PNG filters to the image's rows and returns the data zlib compresses. */
export function filterScanlines(image: RawImage, filter: number | number[] = 0): Buffer {
  const stride = image.width * image.channels;
  const bytesPerPixel = image.channels;
  const out = Buffer.alloc((stride + 1) * image.height);
  for (let y = 0; y < image.height; y++) {
    const type = Array.isArray(filter) ? filter[y % filter.length] : filter;
    const row = image.pixels.subarray(y * stride, (y + 1) * stride);
    const previous = y > 0 ? image.pixels.subarray((y - 1) * stride, y * stride) : Buffer.alloc(stride);
    const base = y * (stride + 1);
    out[base] = type;
    for (let i = 0; i < stride; i++) {
      const left = i >= bytesPerPixel ? row[i - bytesPerPixel] : 0;
      const up = previous[i];
      const upperLeft = i >= bytesPerPixel ? previous[i - bytesPerPixel] : 0;
      let predicted: number;
      switch (type) {
        case 0:
          predicted = 0;
          break;
        case 1:
          predicted = left;
          break;
        case 2:
          predicted = up;
          break;
        case 3:
          predicted = Math.floor((left + up) / 2);
          break;
        case 4:
          predicted = paeth(left, up, upperLeft);
          break;
        default:
          throw new Error(`filter type ${type} cannot be applied`);
      }
      out[base + 1 + i] = (row[i] - predicted) & 0xff;
    }
  }
  return out;
}

function paeth(left: number, up: number, upperLeft: number): number {
  const p = left + up - upperLeft;
  const pa = Math.abs(p - left);
  const pb = Math.abs(p - up);
  const pc = Math.abs(p - upperLeft);
  if (pa <= pb && pa <= pc) {
    return left;
  }
  return pb <= pc ? up : upperLeft;
}

/** Encodes an image as a PNG file, with the layout and defects chosen in `options`. */
export function buildPng(image: RawImage, options: BuildOptions = {}): Buffer {
  const header: IhdrFields = {
    width: image.width,
    height: image.height,
    colorType: image.channels === 4 ? 6 : 2,
    ...options.ihdr,
  };
  const compressed = options.compressedData ?? zlib.deflateSync(filterScanlines(image, options.filter));
  const split = options.idatSplit ?? Math.max(1, compressed.length);
  const idats: Buffer[] = [];
  for (let offset = 0; offset < compressed.length; offset += split) {
    idats.push(encodeChunk('IDAT', compressed.subarray(offset, offset + split)));
  }
  if (idats.length === 0) {
    idats.push(encodeChunk('IDAT', Buffer.alloc(0)));
  }
  const chunks = [
    encodeChunk('IHDR', ihdrData(header)),
    ...(options.chunksBeforeIdat ?? []),
    ...idats,
  ];
  if (!options.omitIend) {
    chunks.push(encodeChunk('IEND', Buffer.alloc(0)));
  }
  if (options.trailingBytes !== undefined) {
    chunks.push(options.trailingBytes);
  }
  return assemblePng(chunks);
}

/** A deterministic pseudo-random sequence of bytes (xorshift32), the same for the same seed. */
export function seededBytes(length: number, seed: number): Buffer {
  const out = Buffer.alloc(length);
  let state = seed >>> 0 || 1;
  for (let i = 0; i < length; i++) {
    state ^= state << 13;
    state >>>= 0;
    state ^= state >>> 17;
    state ^= state << 5;
    state >>>= 0;
    out[i] = state & 0xff;
  }
  return out;
}

/** An image of noise, the worst case for compression. */
export function noiseImage(width: number, height: number, channels: 3 | 4, seed = 1): RawImage {
  return { width, height, channels, pixels: seededBytes(width * height * channels, seed) };
}

/**
 * An image mixing smooth gradients with noise, so every filter type has neighbors that differ.
 * The alpha channel, when present, varies too, to show that it is dropped rather than blended.
 */
export function patternImage(width: number, height: number, channels: 3 | 4, seed = 7): RawImage {
  const noise = seededBytes(width * height * channels, seed);
  const pixels = Buffer.alloc(width * height * channels);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const i = (y * width + x) * channels;
      pixels[i] = (x * 17 + y * 3) & 0xff;
      pixels[i + 1] = (y * 29 + (noise[i + 1] & 0x0f)) & 0xff;
      pixels[i + 2] = noise[i + 2];
      if (channels === 4) {
        pixels[i + 3] = noise[i + 3];
      }
    }
  }
  return { width, height, channels, pixels };
}

/** Reads the dimensions and color type of a PNG file without decoding it. */
export function readIhdr(png: Buffer): { width: number; height: number; bitDepth: number; colorType: number } {
  return {
    width: png.readUInt32BE(16),
    height: png.readUInt32BE(20),
    bitDepth: png[24],
    colorType: png[25],
  };
}

/**
 * Decodes an 8-bit RGB or RGBA, non-interlaced PNG all at once. Used as the reference the
 * streaming decoder is compared with, and to read back the PNGs it writes.
 */
export function decodePngReference(png: Buffer): RawImage {
  if (!png.subarray(0, 8).equals(PNG_SIGNATURE)) {
    throw new Error('not a PNG');
  }
  let offset = 8;
  let header: { width: number; height: number; channels: 3 | 4 } | undefined;
  const idat: Buffer[] = [];
  while (offset < png.length) {
    const length = png.readUInt32BE(offset);
    const type = png.toString('latin1', offset + 4, offset + 8);
    const data = png.subarray(offset + 8, offset + 8 + length);
    offset += 12 + length;
    if (type === 'IHDR') {
      if (data[8] !== 8 || (data[9] !== 2 && data[9] !== 6) || data[12] !== 0) {
        throw new Error('the reference decoder reads 8-bit RGB / RGBA non-interlaced PNGs only');
      }
      header = { width: data.readUInt32BE(0), height: data.readUInt32BE(4), channels: data[9] === 6 ? 4 : 3 };
    } else if (type === 'IDAT') {
      idat.push(data);
    } else if (type === 'IEND') {
      break;
    }
  }
  if (header === undefined) {
    throw new Error('no IHDR');
  }
  const { width, height, channels } = header;
  const raw = zlib.inflateSync(Buffer.concat(idat));
  const stride = width * channels;
  const pixels = Buffer.alloc(stride * height);
  for (let y = 0; y < height; y++) {
    const type = raw[y * (stride + 1)];
    for (let i = 0; i < stride; i++) {
      const value = raw[y * (stride + 1) + 1 + i];
      const left = i >= channels ? pixels[y * stride + i - channels] : 0;
      const up = y > 0 ? pixels[(y - 1) * stride + i] : 0;
      const upperLeft = y > 0 && i >= channels ? pixels[(y - 1) * stride + i - channels] : 0;
      let predicted: number;
      switch (type) {
        case 0:
          predicted = 0;
          break;
        case 1:
          predicted = left;
          break;
        case 2:
          predicted = up;
          break;
        case 3:
          predicted = Math.floor((left + up) / 2);
          break;
        case 4:
          predicted = paeth(left, up, upperLeft);
          break;
        default:
          throw new Error(`filter type ${type} in the reference input`);
      }
      pixels[y * stride + i] = (value + predicted) & 0xff;
    }
  }
  return { width, height, channels, pixels };
}

/** The RGB channels of an image, alpha dropped. */
export function toRgb(image: RawImage): Buffer {
  if (image.channels === 3) {
    return image.pixels;
  }
  const out = Buffer.alloc(image.width * image.height * 3);
  for (let p = 0; p < image.width * image.height; p++) {
    out[p * 3] = image.pixels[p * 4];
    out[p * 3 + 1] = image.pixels[p * 4 + 1];
    out[p * 3 + 2] = image.pixels[p * 4 + 2];
  }
  return out;
}

/**
 * The box filter written out plainly over a whole image: input pixel (x, y) goes to output pixel
 * (floor(x * outWidth / width), floor(y * outHeight / height)) and each output pixel is the rounded
 * mean of what it received. Alpha is dropped. The streaming decoder must produce the same bytes.
 */
export function boxShrinkReference(image: RawImage, outWidth: number, outHeight: number): Buffer {
  const sums = new Float64Array(outWidth * outHeight * 3);
  const counts = new Float64Array(outWidth * outHeight);
  for (let y = 0; y < image.height; y++) {
    const oy = Math.floor((y * outHeight) / image.height);
    for (let x = 0; x < image.width; x++) {
      const ox = Math.floor((x * outWidth) / image.width);
      const target = oy * outWidth + ox;
      const source = (y * image.width + x) * image.channels;
      for (let c = 0; c < 3; c++) {
        sums[target * 3 + c] += image.pixels[source + c];
      }
      counts[target] += 1;
    }
  }
  const out = Buffer.alloc(outWidth * outHeight * 3);
  for (let p = 0; p < outWidth * outHeight; p++) {
    for (let c = 0; c < 3; c++) {
      out[p * 3 + c] = Math.round(sums[p * 3 + c] / counts[p]);
    }
  }
  return out;
}
