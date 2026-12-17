// Shrinks one PNG file into a small RGB PNG for the timeline, reading the file as a stream.
//
// Only the form the UAIP captures are written in is decoded: 8-bit RGB or RGBA, not interlaced.
// The file is read in 64 KiB blocks and decoded row by row, so the memory grows with the width
// of the image and not with its height. Every limit is checked before the work it guards:
// the size from the header, the exact length of the decompressed data, and the size of the output.
//
// A failure is returned as a status, never thrown, except for an error of the byte source itself
// (a failed file read), which is passed through untouched so the caller can map the fs error.

import { promisify } from 'node:util';
import { setImmediate as yieldToEventLoop } from 'node:timers/promises';
import * as zlib from 'node:zlib';

/** Which output the caller wants: a timeline thumbnail or the enlarged view. */
export type PngVariant = 'thumbnail' | 'preview';

/**
 * Why a PNG could not be shrunk.
 * - `corrupt`: the file breaks the PNG structure (signature, chunks, IHDR, filter type, data length).
 * - `unsupported`: a valid PNG in a form not decoded here (16-bit, palette, gray, interlaced).
 * - `too-large`: the image or the output is over a size limit; a property of the image alone.
 * - `aborted`: the caller's signal fired. The only caller that aborts is the absolute time limit
 *   of the work queue, so the caller reports this as `timed-out`.
 */
export type PngFailureStatus = 'corrupt' | 'unsupported' | 'too-large' | 'aborted';

/** The shrunk image, or why there is none. */
export type PngShrinkResult =
  | { status: 'ok'; png: Buffer; width: number; height: number }
  | { status: PngFailureStatus };

/**
 * Where the bytes come from. `fs.promises.FileHandle` matches this shape, so an opened file
 * is passed as is. Each call reads at an explicit position and never moves a shared cursor.
 */
export interface PngByteSource {
  read(buffer: Buffer, offset: number, length: number, position: number): Promise<{ bytesRead: number }>;
}

/** Knobs for tests; production code passes none and gets the fixed limits. */
export interface ShrinkPngOptions {
  /** Overrides the largest output PNG, in bytes, for the given variants. */
  outputLimitBytes?: Partial<Record<PngVariant, number>>;
}

// Longest side of the output for each variant; a smaller image keeps its own size.
const LONG_SIDE: Readonly<Record<PngVariant, number>> = { thumbnail: 320, preview: 2048 };

// Largest output PNG for each variant. The preview is sized so that its base64 form still
// crosses a slow phone link inside the RPC timeout.
const OUTPUT_LIMIT_BYTES: Readonly<Record<PngVariant, number>> = {
  thumbnail: 1024 * 1024,
  preview: 4 * 1024 * 1024,
};

// Widest and tallest image accepted; beyond this the image is refused before any pixel is read.
const MAX_DIMENSION = 8192;

// Size of one read from the source.
const READ_BLOCK_SIZE = 64 * 1024;

// Rows processed between two yields to the event loop (and two checks of the abort signal).
const ROWS_PER_YIELD = 64;

// The 8 bytes every PNG file starts with.
const PNG_SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

// Bytes of an output PNG besides the compressed data: signature, IHDR chunk, IDAT chunk framing, IEND chunk.
const OUTPUT_OVERHEAD_BYTES = 8 + (12 + 13) + 12 + 12;

// Largest chunk length the PNG format allows.
const MAX_CHUNK_LENGTH = 0x7fffffff;

// PNG color types decoded here and their channel counts.
const COLOR_TYPE_RGB = 2;
const COLOR_TYPE_RGBA = 6;

// Filter type written on every output row: Up, which compresses screen captures well and is cheap.
const OUTPUT_FILTER_UP = 2;

const deflateAsync = promisify(zlib.deflate);

/** A failure raised inside the decoder and turned into a status at the entry point. */
class PngFailure extends Error {
  constructor(readonly status: PngFailureStatus) {
    super(status);
    this.name = 'PngFailure';
  }
}

/**
 * Decodes the PNG read from `source` and returns it shrunk to the variant's size, re-encoded as RGB.
 * @param source Where to read the file; usually the `FileHandle` of the opened file.
 * @param size The length of the file in bytes, as `fstat` reported it after opening.
 * @param variant Which output to make.
 * @param signal Stops the work; checked on every read and every 64 rows.
 * @param options Limits to override in tests.
 * @returns The output PNG and its size, or the status explaining why there is none.
 *   A read error of `source` rejects the promise with that error unchanged.
 */
export async function shrinkPng(
  source: PngByteSource,
  size: number,
  variant: PngVariant,
  signal: AbortSignal,
  options?: ShrinkPngOptions,
): Promise<PngShrinkResult> {
  const outputLimit = options?.outputLimitBytes?.[variant] ?? OUTPUT_LIMIT_BYTES[variant];
  try {
    throwIfAborted(signal);
    const reader = new BlockReader(source, size, signal);
    const header = await readHeader(reader);
    const target = fitLongSide(header.width, header.height, LONG_SIDE[variant]);
    const pixels = await decodeAndShrink(reader, header, target, signal);

    const encoded = await encodeRgbPng(pixels, target.width, target.height, outputLimit, signal);
    if (encoded !== null) {
      return { status: 'ok', png: encoded, width: target.width, height: target.height };
    }
    if (variant !== 'preview') {
      return { status: 'too-large' };
    }

    // The preview did not fit: halve the long side of the pixels already decoded and try once more.
    // The file is not read again; the shrunk pixels are all that is needed.
    const halfLongSide = Math.max(1, Math.floor(Math.max(target.width, target.height) / 2));
    const half = fitLongSide(target.width, target.height, halfLongSide);
    const halfPixels = await shrinkRgbPixels(pixels, target.width, target.height, half, signal);
    const halfEncoded = await encodeRgbPng(halfPixels, half.width, half.height, outputLimit, signal);
    if (halfEncoded === null) {
      return { status: 'too-large' };
    }
    return { status: 'ok', png: halfEncoded, width: half.width, height: half.height };
  } catch (error) {
    if (error instanceof PngFailure) {
      return { status: error.status };
    }
    throw error;
  }
}

/** The IHDR fields the decoder relies on. */
interface PngHeader {
  width: number;
  height: number;

  /** 3 for RGB, 4 for RGBA. */
  channels: number;
}

/** A width and height in pixels. */
interface ImageSize {
  width: number;
  height: number;
}

/**
 * Scales a size so its long side is `longSide`, keeping the aspect ratio. The short side never
 * drops below 1. A size whose long side is already within `longSide` is returned unchanged.
 */
function fitLongSide(width: number, height: number, longSide: number): ImageSize {
  const currentLongSide = Math.max(width, height);
  if (currentLongSide <= longSide) {
    return { width, height };
  }
  const scale = longSide / currentLongSide;
  if (width >= height) {
    return { width: longSide, height: Math.max(1, Math.round(height * scale)) };
  }
  return { width: Math.max(1, Math.round(width * scale)), height: longSide };
}

function throwIfAborted(signal: AbortSignal): void {
  if (signal.aborted) {
    throw new PngFailure('aborted');
  }
}

/** Gives the event loop a turn, then stops if the signal fired meanwhile. */
async function yieldAndCheck(signal: AbortSignal): Promise<void> {
  await yieldToEventLoop();
  throwIfAborted(signal);
}

/**
 * Reads the source front to back in 64 KiB blocks. Bytes are never read twice: a block refill keeps
 * the unread tail of the previous block, and skipped ranges are not read at all.
 */
class BlockReader {
  // The current block; only the first `blockLength` bytes are valid.
  private readonly block = Buffer.allocUnsafe(READ_BLOCK_SIZE);

  // File position of `block[0]`.
  private blockStart = 0;

  // Number of valid bytes in `block`.
  private blockLength = 0;

  // File position of the next byte handed out.
  private position = 0;

  constructor(
    private readonly source: PngByteSource,
    private readonly size: number,
    private readonly signal: AbortSignal,
  ) {}

  /** Bytes between the cursor and the end of the file. */
  get remaining(): number {
    return this.size - this.position;
  }

  /** Returns a copy of the next `length` bytes (at most one block). */
  async readBytes(length: number): Promise<Buffer> {
    if (length > this.remaining) {
      throw new PngFailure('corrupt');
    }
    if (this.available() < length) {
      await this.refill();
    }
    const offset = this.position - this.blockStart;
    this.position += length;
    return Buffer.from(this.block.subarray(offset, offset + length));
  }

  /** Moves the cursor past `length` bytes without reading the ones not loaded yet. */
  skip(length: number): void {
    if (length > this.remaining) {
      throw new PngFailure('corrupt');
    }
    this.position += length;
  }

  /**
   * Hands out the next `length` bytes in pieces. A piece is a view into the block and is only
   * valid until the next piece is requested; copy it to keep it.
   */
  async *pieces(length: number): AsyncGenerator<Buffer> {
    if (length > this.remaining) {
      throw new PngFailure('corrupt');
    }
    let left = length;
    while (left > 0) {
      if (this.available() === 0) {
        await this.refill();
      }
      const offset = this.position - this.blockStart;
      const take = Math.min(this.available(), left);
      this.position += take;
      left -= take;
      yield this.block.subarray(offset, offset + take);
    }
  }

  // Loaded bytes at and after the cursor.
  private available(): number {
    const offset = this.position - this.blockStart;
    return offset >= 0 && offset < this.blockLength ? this.blockLength - offset : 0;
  }

  // Moves the unread tail of the block to its front and fills the rest from the file.
  private async refill(): Promise<void> {
    throwIfAborted(this.signal);
    const kept = this.available();
    if (kept > 0) {
      const offset = this.position - this.blockStart;
      this.block.copyWithin(0, offset, offset + kept);
    }
    this.blockStart = this.position;
    this.blockLength = kept;

    const wanted = Math.min(READ_BLOCK_SIZE - kept, this.size - this.position - kept);
    let loaded = 0;
    while (loaded < wanted) {
      const { bytesRead } = await this.source.read(
        this.block, kept + loaded, wanted - loaded, this.position + kept + loaded);
      throwIfAborted(this.signal);
      if (bytesRead <= 0) {
        // The file ended before the size it was opened with; it was truncated meanwhile.
        throw new PngFailure('corrupt');
      }
      loaded += bytesRead;
    }
    this.blockLength = kept + loaded;
  }
}

/** Checks the signature and the IHDR chunk, leaving the cursor at the chunk after IHDR. */
async function readHeader(reader: BlockReader): Promise<PngHeader> {
  if (reader.remaining < PNG_SIGNATURE.length) {
    throw new PngFailure('corrupt');
  }
  const signature = await reader.readBytes(PNG_SIGNATURE.length);
  if (!signature.equals(PNG_SIGNATURE)) {
    throw new PngFailure('corrupt');
  }

  if (reader.remaining < 8) {
    throw new PngFailure('corrupt');
  }
  const chunkHeader = await reader.readBytes(8);
  const length = chunkHeader.readUInt32BE(0);
  const type = chunkHeader.toString('latin1', 4, 8);
  if (type !== 'IHDR' || length !== 13 || length + 4 > reader.remaining) {
    throw new PngFailure('corrupt');
  }
  const fields = await reader.readBytes(13);
  reader.skip(4);

  const width = fields.readUInt32BE(0);
  const height = fields.readUInt32BE(4);
  const bitDepth = fields[8];
  const colorType = fields[9];
  const compressionMethod = fields[10];
  const filterMethod = fields[11];
  const interlaceMethod = fields[12];

  // Only method 0 exists for compression and filtering; any other value is not a PNG.
  if (width === 0 || height === 0 || compressionMethod !== 0 || filterMethod !== 0) {
    throw new PngFailure('corrupt');
  }
  if (bitDepth !== 8 || (colorType !== COLOR_TYPE_RGB && colorType !== COLOR_TYPE_RGBA) || interlaceMethod !== 0) {
    throw new PngFailure('unsupported');
  }
  if (width > MAX_DIMENSION || height > MAX_DIMENSION) {
    throw new PngFailure('too-large');
  }
  return { width, height, channels: colorType === COLOR_TYPE_RGBA ? 4 : 3 };
}

/**
 * Streams the IDAT data through zlib, restores each row's filter and adds it to the box filter.
 * Returns the shrunk RGB pixels. The chunk parser runs as the producer of the zlib stream while
 * this function consumes its output, so a slow consumer holds the parser back instead of
 * letting decompressed data pile up.
 */
async function decodeAndShrink(
  reader: BlockReader,
  header: PngHeader,
  target: ImageSize,
  signal: AbortSignal,
): Promise<Buffer> {
  const inflate = zlib.createInflate();

  // The async iterator below reports the stream's errors. This listener only keeps a late error,
  // emitted after the iterator is gone, from becoming an uncaught exception.
  inflate.on('error', () => {});

  // The producer never rejects: its error is kept here and the stream is destroyed with it,
  // which ends the consumer's wait. The consumer then reports this error.
  let producerError: unknown;
  const producer = feedImageData(reader, inflate).catch((error: unknown) => {
    producerError = error;
    inflate.destroy(error instanceof Error ? error : new Error(String(error)));
  });

  const stride = header.width * header.channels;
  const expectedLength = (stride + 1) * header.height;
  const downscaler = new BoxDownscaler(header.width, header.height, target.width, target.height, header.channels);
  let current = Buffer.alloc(stride);
  let previous = Buffer.alloc(stride);

  // Bytes of the current row received so far, the filter-type byte included.
  let rowFill = 0;
  let filterType = 0;
  let rowsDone = 0;
  let totalLength = 0;

  try {
    const iterator = inflate[Symbol.asyncIterator]();
    for (;;) {
      let next: IteratorResult<Buffer>;
      try {
        next = await iterator.next();
      } catch {
        // Either the producer failed and destroyed the stream with its error, or zlib itself
        // refused the data, which means the compressed data is broken.
        if (producerError !== undefined) {
          throw producerError;
        }
        throw new PngFailure('corrupt');
      }
      if (next.done) {
        break;
      }

      const data = next.value;
      totalLength += data.length;
      if (totalLength > expectedLength) {
        // More data than the rows can hold: stop before inflating any further.
        throw new PngFailure('corrupt');
      }

      let offset = 0;
      while (offset < data.length) {
        if (rowFill === 0) {
          filterType = data[offset];
          offset += 1;
          rowFill = 1;
          continue;
        }
        const take = Math.min(stride - (rowFill - 1), data.length - offset);
        data.copy(current, rowFill - 1, offset, offset + take);
        offset += take;
        rowFill += take;
        if (rowFill - 1 < stride) {
          continue;
        }

        unfilterRow(filterType, current, previous, header.channels);
        downscaler.addRow(current);
        const done = previous;
        previous = current;
        current = done;
        rowFill = 0;
        rowsDone += 1;
        if (rowsDone % ROWS_PER_YIELD === 0) {
          await yieldAndCheck(signal);
        }
      }
    }

    // The compressed data must decompress to exactly the rows the header announced.
    if (totalLength !== expectedLength || rowsDone !== header.height) {
      throw new PngFailure('corrupt');
    }
  } finally {
    inflate.destroy();
    await producer;
  }

  if (producerError !== undefined) {
    throw producerError;
  }
  return downscaler.finish();
}

/**
 * Walks the chunks after IHDR, writing the IDAT data into `inflate` and ending it at IEND.
 * Stops quietly when the consumer has destroyed the stream.
 */
async function feedImageData(reader: BlockReader, inflate: zlib.Inflate): Promise<void> {
  // Where the walk stands relative to the IDAT run, which must be one unbroken sequence.
  let idatState: 'before' | 'inside' | 'after' = 'before';

  for (;;) {
    if (inflate.destroyed) {
      return;
    }
    if (reader.remaining < 8) {
      // The file ended without IEND.
      throw new PngFailure('corrupt');
    }
    const chunkHeader = await reader.readBytes(8);
    const length = chunkHeader.readUInt32BE(0);
    const type = chunkHeader.toString('latin1', 4, 8);
    if (length > MAX_CHUNK_LENGTH || length + 4 > reader.remaining) {
      throw new PngFailure('corrupt');
    }

    if (type === 'IHDR') {
      throw new PngFailure('corrupt');
    }
    if (type === 'IEND') {
      if (idatState === 'before') {
        throw new PngFailure('corrupt');
      }
      // Whatever follows IEND is not read.
      inflate.end();
      return;
    }
    if (type !== 'IDAT') {
      if (idatState === 'inside') {
        idatState = 'after';
      }
      reader.skip(length + 4);
      continue;
    }

    if (idatState === 'after') {
      // IDAT chunks separated by another chunk: the PNG format requires them to be consecutive.
      throw new PngFailure('corrupt');
    }
    idatState = 'inside';
    for await (const piece of reader.pieces(length)) {
      if (inflate.destroyed) {
        return;
      }
      // The piece is a view into the reader's block, which the next read overwrites; zlib may hold it longer.
      if (!inflate.write(Buffer.from(piece))) {
        await waitForDrainOrClose(inflate);
      }
    }
    reader.skip(4);
  }
}

/** Resolves when the stream can take more data, or when it is gone. */
function waitForDrainOrClose(stream: zlib.Inflate): Promise<void> {
  if (stream.destroyed) {
    return Promise.resolve();
  }
  return new Promise((resolve) => {
    const done = (): void => {
      stream.off('drain', done);
      stream.off('close', done);
      stream.off('error', done);
      resolve();
    };
    stream.on('drain', done);
    stream.on('close', done);
    stream.on('error', done);
  });
}

/**
 * Restores one row in place from its PNG filter. `previous` is the row above, already restored
 * (all zero for the first row). `bytesPerPixel` is the distance to the byte on the left.
 */
function unfilterRow(filterType: number, row: Buffer, previous: Buffer, bytesPerPixel: number): void {
  const length = row.length;
  switch (filterType) {
    case 0:
      return;
    case 1:
      for (let i = bytesPerPixel; i < length; i++) {
        row[i] = (row[i] + row[i - bytesPerPixel]) & 0xff;
      }
      return;
    case 2:
      for (let i = 0; i < length; i++) {
        row[i] = (row[i] + previous[i]) & 0xff;
      }
      return;
    case 3:
      for (let i = 0; i < length; i++) {
        const left = i >= bytesPerPixel ? row[i - bytesPerPixel] : 0;
        row[i] = (row[i] + ((left + previous[i]) >> 1)) & 0xff;
      }
      return;
    case 4:
      for (let i = 0; i < length; i++) {
        const left = i >= bytesPerPixel ? row[i - bytesPerPixel] : 0;
        const upperLeft = i >= bytesPerPixel ? previous[i - bytesPerPixel] : 0;
        row[i] = (row[i] + paethPredictor(left, previous[i], upperLeft)) & 0xff;
      }
      return;
    default:
      throw new PngFailure('corrupt');
  }
}

/** The Paeth predictor of the PNG specification: whichever neighbor is closest to left + up - upper-left. */
function paethPredictor(left: number, up: number, upperLeft: number): number {
  const estimate = left + up - upperLeft;
  const toLeft = Math.abs(estimate - left);
  const toUp = Math.abs(estimate - up);
  const toUpperLeft = Math.abs(estimate - upperLeft);
  if (toLeft <= toUp && toLeft <= toUpperLeft) {
    return left;
  }
  return toUp <= toUpperLeft ? up : upperLeft;
}

/**
 * Shrinks an image fed row by row with a box filter, keeping only one output row of sums.
 * Input row `y` goes to output row `floor(y * outHeight / inHeight)` and input column `x` to
 * output column `floor(x * outWidth / inWidth)`; each output pixel is the rounded mean of the
 * input pixels it received. Only the first three channels are summed, so alpha is dropped
 * rather than blended. The output is always RGB.
 */
class BoxDownscaler {
  // Output column of each input column.
  private readonly columnOf: Uint32Array;

  // Number of input columns that land in each output column.
  private readonly columnCounts: Uint32Array;

  // Channel sums of the output row being collected.
  private readonly sums: Uint32Array;

  // The finished output pixels, RGB.
  private readonly output: Buffer;

  // Output row the collected sums belong to.
  private currentOutputRow = 0;

  // Input rows added to the collected sums.
  private rowsInSums = 0;

  // Input rows added so far.
  private inputRow = 0;

  constructor(
    private readonly inWidth: number,
    private readonly inHeight: number,
    private readonly outWidth: number,
    private readonly outHeight: number,
    private readonly inChannels: number,
  ) {
    this.columnOf = new Uint32Array(inWidth);
    this.columnCounts = new Uint32Array(outWidth);
    for (let x = 0; x < inWidth; x++) {
      const column = Math.floor((x * outWidth) / inWidth);
      this.columnOf[x] = column;
      this.columnCounts[column] += 1;
    }
    this.sums = new Uint32Array(outWidth * 3);
    this.output = Buffer.alloc(outWidth * outHeight * 3);
  }

  /** Adds the next input row; `row` holds `inWidth` pixels of `inChannels` bytes from its start. */
  addRow(row: Uint8Array): void {
    const outputRow = Math.floor((this.inputRow * this.outHeight) / this.inHeight);
    if (outputRow !== this.currentOutputRow) {
      this.flush();
      this.currentOutputRow = outputRow;
    }
    const sums = this.sums;
    const columnOf = this.columnOf;
    const channels = this.inChannels;
    for (let x = 0; x < this.inWidth; x++) {
      const source = x * channels;
      const target = columnOf[x] * 3;
      sums[target] += row[source];
      sums[target + 1] += row[source + 1];
      sums[target + 2] += row[source + 2];
    }
    this.rowsInSums += 1;
    this.inputRow += 1;
  }

  /** Writes out the last output row and returns all output pixels. */
  finish(): Buffer {
    this.flush();
    return this.output;
  }

  // Turns the collected sums into the pixels of the current output row and clears them.
  private flush(): void {
    if (this.rowsInSums === 0) {
      return;
    }
    const base = this.currentOutputRow * this.outWidth * 3;
    for (let column = 0; column < this.outWidth; column++) {
      const count = this.columnCounts[column] * this.rowsInSums;
      for (let channel = 0; channel < 3; channel++) {
        const index = column * 3 + channel;
        this.output[base + index] = Math.round(this.sums[index] / count);
      }
    }
    this.sums.fill(0);
    this.rowsInSums = 0;
  }
}

/** Shrinks RGB pixels already in memory with the same box filter, yielding every 64 rows. */
async function shrinkRgbPixels(
  pixels: Buffer,
  width: number,
  height: number,
  target: ImageSize,
  signal: AbortSignal,
): Promise<Buffer> {
  const downscaler = new BoxDownscaler(width, height, target.width, target.height, 3);
  const stride = width * 3;
  for (let y = 0; y < height; y++) {
    downscaler.addRow(pixels.subarray(y * stride, (y + 1) * stride));
    if ((y + 1) % ROWS_PER_YIELD === 0) {
      await yieldAndCheck(signal);
    }
  }
  return downscaler.finish();
}

/**
 * Encodes RGB pixels as a PNG of at most `limitBytes`, every row filtered with Up.
 * @returns The PNG, or null when it would be larger than `limitBytes`.
 */
async function encodeRgbPng(
  pixels: Buffer,
  width: number,
  height: number,
  limitBytes: number,
  signal: AbortSignal,
): Promise<Buffer | null> {
  const maxCompressedLength = limitBytes - OUTPUT_OVERHEAD_BYTES;
  if (maxCompressedLength < 1) {
    return null;
  }

  const stride = width * 3;
  const filtered = Buffer.alloc((stride + 1) * height);
  for (let y = 0; y < height; y++) {
    const rowStart = y * (stride + 1);
    const source = y * stride;
    filtered[rowStart] = OUTPUT_FILTER_UP;
    for (let i = 0; i < stride; i++) {
      const up = y > 0 ? pixels[source - stride + i] : 0;
      filtered[rowStart + 1 + i] = (pixels[source + i] - up) & 0xff;
    }
    if ((y + 1) % ROWS_PER_YIELD === 0) {
      await yieldAndCheck(signal);
    }
  }

  let compressed: Buffer;
  try {
    compressed = await deflateAsync(filtered, { maxOutputLength: maxCompressedLength });
  } catch (error) {
    // zlib stops with a RangeError as soon as the output passes maxOutputLength.
    if (error instanceof RangeError) {
      return null;
    }
    throw error;
  }
  throwIfAborted(signal);

  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8;
  ihdr[9] = COLOR_TYPE_RGB;
  ihdr[10] = 0;
  ihdr[11] = 0;
  ihdr[12] = 0;
  const png = Buffer.concat([
    PNG_SIGNATURE,
    encodeChunk('IHDR', ihdr),
    encodeChunk('IDAT', compressed),
    encodeChunk('IEND', Buffer.alloc(0)),
  ]);
  return png.length <= limitBytes ? png : null;
}

/** Frames `data` as one PNG chunk: length, type, data and the CRC of type and data. */
function encodeChunk(type: string, data: Buffer): Buffer {
  const chunk = Buffer.alloc(12 + data.length);
  chunk.writeUInt32BE(data.length, 0);
  chunk.write(type, 4, 4, 'latin1');
  data.copy(chunk, 8);
  chunk.writeUInt32BE(crc32(chunk.subarray(4, 8 + data.length)), 8 + data.length);
  return chunk;
}

// Lookup table of the CRC-32 used by PNG (polynomial 0xEDB88320), built on first use.
let crcTable: Uint32Array | undefined;

/** CRC-32 as PNG defines it. Kept local so the plugin does not depend on the Node version having zlib.crc32. */
function crc32(data: Uint8Array): number {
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
