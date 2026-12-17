import { open, readFile } from 'node:fs/promises';
import * as path from 'node:path';
import { fileURLToPath } from 'node:url';
import * as zlib from 'node:zlib';
import { describe, expect, it } from 'vitest';
import { shrinkPng, type PngByteSource, type PngShrinkResult, type PngVariant } from '../server/png-stream';
import {
  assemblePng,
  boxShrinkReference,
  buildPng,
  decodePngReference,
  encodeChunk,
  encodeChunkWithLength,
  filterScanlines,
  ihdrData,
  noiseImage,
  patternImage,
  readIhdr,
  seededBytes,
  toRgb,
  type RawImage,
} from './fixtures/png-builder';

const FIXTURE_DIRECTORY = path.join(path.dirname(fileURLToPath(import.meta.url)), 'fixtures');

/** One read the decoder made: where it started and how many bytes it got. */
interface ReadRecord {
  position: number;
  bytesRead: number;
}

/** A byte source over a buffer that records every read. */
interface RecordingSource extends PngByteSource {
  reads: ReadRecord[];
}

/**
 * Serves `data` as the file. `onRead` runs after each read is served, before its result is returned,
 * so a test can fire the abort signal at a chosen point.
 */
function memorySource(data: Buffer, onRead?: (readIndex: number) => void): RecordingSource {
  const reads: ReadRecord[] = [];
  return {
    reads,
    async read(buffer, offset, length, position) {
      const bytesRead = Math.max(0, Math.min(length, data.length - position));
      data.copy(buffer, offset, position, position + bytesRead);
      reads.push({ position, bytesRead });
      onRead?.(reads.length - 1);
      return { bytesRead };
    },
  };
}

function totalBytesRead(source: RecordingSource): number {
  return source.reads.reduce((sum, read) => sum + read.bytesRead, 0);
}

/** True when no byte of the file was handed out by two different reads. */
function readsDoNotOverlap(source: RecordingSource): boolean {
  const ranges = [...source.reads].sort((a, b) => a.position - b.position);
  for (let i = 1; i < ranges.length; i++) {
    if (ranges[i].position < ranges[i - 1].position + ranges[i - 1].bytesRead) {
      return false;
    }
  }
  return true;
}

async function shrink(
  png: Buffer,
  variant: PngVariant = 'preview',
  outputLimitBytes?: Partial<Record<PngVariant, number>>,
): Promise<PngShrinkResult> {
  return shrinkPng(memorySource(png), png.length, variant, new AbortController().signal, { outputLimitBytes });
}

/** Narrows a result to success, failing the test with the status otherwise. */
function expectOk(result: PngShrinkResult): { png: Buffer; width: number; height: number } {
  if (result.status !== 'ok') {
    throw new Error(`expected ok, got ${result.status}`);
  }
  return result;
}

/** The output must be an 8-bit RGB PNG of the reported size; returns its decoded pixels. */
function decodeOutput(result: { png: Buffer; width: number; height: number }): RawImage {
  const header = readIhdr(result.png);
  expect(header.bitDepth).toBe(8);
  expect(header.colorType).toBe(2);
  const decoded = decodePngReference(result.png);
  expect(decoded.width).toBe(result.width);
  expect(decoded.height).toBe(result.height);
  expect(decoded.channels).toBe(3);
  return decoded;
}

describe('filters and color types', () => {
  const filterCases: Array<[string, number | number[]]> = [
    ['None', 0],
    ['Sub', 1],
    ['Up', 2],
    ['Average', 3],
    ['Paeth', 4],
    ['all five mixed by row', [0, 1, 2, 3, 4]],
  ];

  for (const channels of [3, 4] as const) {
    for (const [name, filter] of filterCases) {
      it(`restores ${channels === 3 ? 'RGB' : 'RGBA'} rows filtered with ${name}`, async () => {
        const image = patternImage(13, 11, channels);
        const result = expectOk(await shrink(buildPng(image, { filter })));
        expect([result.width, result.height]).toEqual([13, 11]);
        expect(decodeOutput(result).pixels.equals(toRgb(image))).toBe(true);
      });
    }
  }

  it('drops alpha instead of blending it, so fully transparent pixels keep their color', async () => {
    const image = patternImage(9, 5, 4);
    for (let p = 0; p < 9 * 5; p++) {
      image.pixels[p * 4 + 3] = p % 2 === 0 ? 0 : 128;
    }
    const result = expectOk(await shrink(buildPng(image, { filter: 4 })));
    expect(decodeOutput(result).pixels.equals(toRgb(image))).toBe(true);
  });

  it('writes an RGB PNG even when the input is RGBA', async () => {
    const result = expectOk(await shrink(buildPng(patternImage(4, 4, 4))));
    expect(readIhdr(result.png).colorType).toBe(2);
  });
});

describe('a real UE capture', () => {
  async function shrinkFixture(variant: PngVariant): Promise<{ result: PngShrinkResult; reference: RawImage }> {
    const file = path.join(FIXTURE_DIRECTORY, 'capture-sample.png');
    const handle = await open(file, 'r');
    try {
      const size = (await handle.stat()).size;
      const reference = decodePngReference(await readFile(file));
      // The opened FileHandle is passed as the byte source, as the server does.
      const result = await shrinkPng(handle, size, variant, new AbortController().signal);
      return { result, reference };
    } finally {
      await handle.close();
    }
  }

  it('decodes the capture at its own size when it is within the preview size', async () => {
    const { result, reference } = await shrinkFixture('preview');
    const ok = expectOk(result);
    expect([ok.width, ok.height]).toEqual([reference.width, reference.height]);
    expect(decodeOutput(ok).pixels.equals(toRgb(reference))).toBe(true);
  });

  it('shrinks the capture to a 320 long side for the thumbnail with the box filter', async () => {
    const { result, reference } = await shrinkFixture('thumbnail');
    const ok = expectOk(result);
    const expectedWidth = Math.max(1, Math.round((reference.width * 320) / reference.height));
    expect([ok.width, ok.height]).toEqual([expectedWidth, 320]);
    expect(decodeOutput(ok).pixels.equals(boxShrinkReference(reference, ok.width, ok.height))).toBe(true);
  });
});

describe('output size', () => {
  it('fits the long side to 320 for a wide thumbnail and keeps the aspect ratio', async () => {
    const result = expectOk(await shrink(buildPng(patternImage(1000, 500, 3)), 'thumbnail'));
    expect([result.width, result.height]).toEqual([320, 160]);
  });

  it('fits the long side to 320 for a tall thumbnail', async () => {
    const result = expectOk(await shrink(buildPng(patternImage(500, 1000, 3)), 'thumbnail'));
    expect([result.width, result.height]).toEqual([160, 320]);
  });

  it('shrinks by a non-integer factor with the box filter', async () => {
    const image = patternImage(500, 300, 4);
    const result = expectOk(await shrink(buildPng(image, { filter: [0, 1, 2, 3, 4] }), 'thumbnail'));
    expect([result.width, result.height]).toEqual([320, 192]);
    expect(decodeOutput(result).pixels.equals(boxShrinkReference(image, 320, 192))).toBe(true);
  });

  it('fits the long side to 2048 for the preview and rounds the short side', async () => {
    const image = patternImage(3000, 1000, 3);
    const result = expectOk(await shrink(buildPng(image)));
    expect([result.width, result.height]).toEqual([2048, 683]);
    expect(decodeOutput(result).pixels.equals(boxShrinkReference(image, 2048, 683))).toBe(true);
  });

  it('keeps an image smaller than the long side at its own size, but re-encodes it', async () => {
    const png = buildPng(patternImage(100, 50, 4));
    const result = expectOk(await shrink(png, 'thumbnail'));
    expect([result.width, result.height]).toEqual([100, 50]);
    expect(result.png.equals(png)).toBe(false);
  });

  const extremeCases: Array<[number, number, PngVariant, number, number]> = [
    [4000, 1, 'thumbnail', 320, 1],
    [1, 4000, 'thumbnail', 1, 320],
    [8192, 3, 'thumbnail', 320, 1],
    [3, 8192, 'preview', 1, 2048],
  ];
  for (const [width, height, variant, outWidth, outHeight] of extremeCases) {
    it(`keeps the short side at least 1 for a ${width}x${height} ${variant}`, async () => {
      const image = patternImage(width, height, 3);
      const result = expectOk(await shrink(buildPng(image), variant));
      expect([result.width, result.height]).toEqual([outWidth, outHeight]);
      expect(decodeOutput(result).pixels.equals(boxShrinkReference(image, outWidth, outHeight))).toBe(true);
    });
  }
});

describe('formats not decoded', () => {
  const image = patternImage(4, 4, 3);
  const unsupportedCases: Array<[string, Parameters<typeof buildPng>[1]]> = [
    ['16-bit RGB', { ihdr: { bitDepth: 16 } }],
    ['16-bit RGBA', { ihdr: { bitDepth: 16, colorType: 6 } }],
    ['a palette', { ihdr: { colorType: 3 } }],
    ['gray', { ihdr: { colorType: 0 } }],
    ['gray with alpha', { ihdr: { colorType: 4 } }],
    ['interlacing', { ihdr: { interlaceMethod: 1 } }],
  ];
  for (const [name, options] of unsupportedCases) {
    it(`answers unsupported for ${name}`, async () => {
      expect(await shrink(buildPng(image, options))).toEqual({ status: 'unsupported' });
    });
  }
});

describe('IHDR limits', () => {
  it('answers too-large for a width over 8192', async () => {
    const png = buildPng(patternImage(4, 4, 3), { ihdr: { width: 8193 } });
    expect(await shrink(png)).toEqual({ status: 'too-large' });
  });

  it('answers too-large for a height over 8192', async () => {
    const png = buildPng(patternImage(4, 4, 3), { ihdr: { height: 8193 } });
    expect(await shrink(png)).toEqual({ status: 'too-large' });
  });

  it('accepts a width of exactly 8192', async () => {
    const result = expectOk(await shrink(buildPng(patternImage(8192, 2, 3)), 'thumbnail'));
    expect([result.width, result.height]).toEqual([320, 1]);
  });

  it('answers corrupt for a zero width', async () => {
    expect(await shrink(buildPng(patternImage(4, 4, 3), { ihdr: { width: 0 } }))).toEqual({ status: 'corrupt' });
  });

  it('answers corrupt for a zero height', async () => {
    expect(await shrink(buildPng(patternImage(4, 4, 3), { ihdr: { height: 0 } }))).toEqual({ status: 'corrupt' });
  });

  it('answers corrupt for a compression method other than 0', async () => {
    const png = buildPng(patternImage(4, 4, 3), { ihdr: { compressionMethod: 1 } });
    expect(await shrink(png)).toEqual({ status: 'corrupt' });
  });
});

describe('broken structure', () => {
  const image = patternImage(6, 5, 3);
  const compressed = zlib.deflateSync(filterScanlines(image));
  const ihdr = encodeChunk('IHDR', ihdrData({ width: 6, height: 5 }));
  const iend = encodeChunk('IEND', Buffer.alloc(0));

  it('answers corrupt for a wrong signature', async () => {
    const png = buildPng(image);
    png[1] = 0x51;
    expect(await shrink(png)).toEqual({ status: 'corrupt' });
  });

  it('answers corrupt for a file shorter than the signature', async () => {
    expect(await shrink(buildPng(image).subarray(0, 5))).toEqual({ status: 'corrupt' });
  });

  it('answers corrupt when the first chunk is not IHDR', async () => {
    const png = assemblePng([encodeChunk('tEXt', Buffer.from('a\0b')), ihdr, encodeChunk('IDAT', compressed), iend]);
    expect(await shrink(png)).toEqual({ status: 'corrupt' });
  });

  it('answers corrupt for an IHDR whose length is not 13', async () => {
    const png = assemblePng([encodeChunk('IHDR', ihdrData({ width: 6, height: 5 }).subarray(0, 12)),
      encodeChunk('IDAT', compressed), iend]);
    expect(await shrink(png)).toEqual({ status: 'corrupt' });
  });

  it('answers corrupt for a second IHDR', async () => {
    const png = assemblePng([ihdr, ihdr, encodeChunk('IDAT', compressed), iend]);
    expect(await shrink(png)).toEqual({ status: 'corrupt' });
  });

  it('answers corrupt for a chunk longer than the rest of the file', async () => {
    const png = assemblePng([ihdr, encodeChunkWithLength('tEXt', Buffer.from('a\0b'), 1_000_000),
      encodeChunk('IDAT', compressed), iend]);
    expect(await shrink(png)).toEqual({ status: 'corrupt' });
  });

  it('answers corrupt for an IDAT cut off by the end of the file', async () => {
    const png = buildPng(noiseImage(64, 64, 3));
    expect(await shrink(png.subarray(0, png.length - 100))).toEqual({ status: 'corrupt' });
  });

  it('answers corrupt when the file is shorter than the size it was opened with', async () => {
    const png = buildPng(image);
    const result = await shrinkPng(memorySource(png), png.length + 64, 'preview', new AbortController().signal);
    expect(result).toEqual({ status: 'corrupt' });
  });

  it('answers corrupt when IEND is missing', async () => {
    expect(await shrink(buildPng(image, { omitIend: true }))).toEqual({ status: 'corrupt' });
  });

  it('answers corrupt when there is no IDAT', async () => {
    expect(await shrink(assemblePng([ihdr, iend]))).toEqual({ status: 'corrupt' });
  });

  it('answers corrupt for IDAT chunks separated by another chunk', async () => {
    const half = Math.floor(compressed.length / 2);
    const png = assemblePng([
      ihdr,
      encodeChunk('IDAT', compressed.subarray(0, half)),
      encodeChunk('tEXt', Buffer.from('a\0b')),
      encodeChunk('IDAT', compressed.subarray(half)),
      iend,
    ]);
    expect(await shrink(png)).toEqual({ status: 'corrupt' });
  });

  it('answers corrupt for a filter type outside 0 to 4', async () => {
    const scanlines = filterScanlines(image);
    scanlines[(6 * 3 + 1) * 2] = 5;
    const png = buildPng(image, { compressedData: zlib.deflateSync(scanlines) });
    expect(await shrink(png)).toEqual({ status: 'corrupt' });
  });

  it('answers corrupt for data zlib cannot inflate', async () => {
    const png = buildPng(image, { compressedData: seededBytes(200, 3) });
    expect(await shrink(png)).toEqual({ status: 'corrupt' });
  });

  it('answers corrupt when the data inflates to fewer rows than the header announces', async () => {
    const png = buildPng(patternImage(6, 4, 3), { ihdr: { height: 5 } });
    expect(await shrink(png)).toEqual({ status: 'corrupt' });
  });

  it('answers corrupt when the data inflates to more rows than the header announces', async () => {
    const png = buildPng(patternImage(6, 6, 3), { ihdr: { height: 5 } });
    expect(await shrink(png)).toEqual({ status: 'corrupt' });
  });

  it('answers corrupt when the data is one byte short of the last row', async () => {
    const scanlines = filterScanlines(image);
    const png = buildPng(image, { compressedData: zlib.deflateSync(scanlines.subarray(0, scanlines.length - 1)) });
    expect(await shrink(png)).toEqual({ status: 'corrupt' });
  });

  it('stops a decompression bomb as soon as the data passes the expected length', async () => {
    // 64 MiB of zeros compresses to about 64 KiB; the header asks for one pixel (4 bytes).
    const bomb = zlib.deflateSync(Buffer.alloc(64 * 1024 * 1024));
    const png = buildPng(patternImage(1, 1, 3), { compressedData: bomb });
    expect(await shrink(png)).toEqual({ status: 'corrupt' });
  });
});

describe('chunk layout that is valid', () => {
  it('reads image data split across many consecutive IDAT chunks', async () => {
    const image = patternImage(40, 30, 4);
    const result = expectOk(await shrink(buildPng(image, { filter: 4, idatSplit: 7 })));
    expect(decodeOutput(result).pixels.equals(toRgb(image))).toBe(true);
  });

  it('skips ancillary chunks before IDAT without reading their data', async () => {
    const image = patternImage(10, 10, 3);
    const largeText = encodeChunk('tEXt', Buffer.alloc(300 * 1024, 0x41));
    const png = buildPng(image, { chunksBeforeIdat: [encodeChunk('PLTE', Buffer.alloc(3)), largeText] });
    const source = memorySource(png);
    const result = expectOk(await shrinkPng(source, png.length, 'preview', new AbortController().signal));
    expect(decodeOutput(result).pixels.equals(toRgb(image))).toBe(true);
    expect(totalBytesRead(source)).toBeLessThan(png.length - 200 * 1024);
  });

  it('does not read past IEND', async () => {
    const image = patternImage(10, 10, 3);
    const png = buildPng(image, { trailingBytes: seededBytes(300 * 1024, 5) });
    const source = memorySource(png);
    expectOk(await shrinkPng(source, png.length, 'preview', new AbortController().signal));
    expect(totalBytesRead(source)).toBeLessThan(png.length - 200 * 1024);
  });

  it('reads a file larger than one read block, never reading a byte twice', async () => {
    const image = noiseImage(300, 300, 3, 11);
    const png = buildPng(image, { idatSplit: 10_000 });
    const source = memorySource(png);
    const result = expectOk(await shrinkPng(source, png.length, 'preview', new AbortController().signal));
    expect(decodeOutput(result).pixels.equals(image.pixels)).toBe(true);
    expect(source.reads.length).toBeGreaterThan(1);
    expect(readsDoNotOverlap(source)).toBe(true);
    expect(totalBytesRead(source)).toBe(png.length);
  });
});

describe('output limit', () => {
  it('answers too-large when the thumbnail output passes the limit, without a second attempt', async () => {
    const png = buildPng(noiseImage(64, 64, 3));
    expect(await shrink(png, 'thumbnail', { thumbnail: 2000 })).toEqual({ status: 'too-large' });
  });

  it('holds the output to exactly the limit given to zlib', async () => {
    const png = buildPng(noiseImage(32, 32, 3));
    const unlimited = expectOk(await shrink(png, 'thumbnail'));
    const exact = await shrink(png, 'thumbnail', { thumbnail: unlimited.png.length });
    expect(exact.status).toBe('ok');
    const under = await shrink(png, 'thumbnail', { thumbnail: unlimited.png.length - 1 });
    expect(under).toEqual({ status: 'too-large' });
  });

  it('remakes a preview over the limit at half the long side without reading the file again', async () => {
    const image = noiseImage(64, 48, 3, 21);
    const png = buildPng(image);
    const source = memorySource(png);
    const result = expectOk(await shrinkPng(source, png.length, 'preview', new AbortController().signal,
      { outputLimitBytes: { preview: 6000 } }));
    expect([result.width, result.height]).toEqual([32, 24]);
    expect(result.png.length).toBeLessThanOrEqual(6000);
    expect(decodeOutput(result).pixels.equals(boxShrinkReference(image, 32, 24))).toBe(true);
    expect(readsDoNotOverlap(source)).toBe(true);
    expect(totalBytesRead(source)).toBe(png.length);
  });

  it('answers too-large when the remade preview is still over the limit', async () => {
    const png = buildPng(noiseImage(64, 64, 3));
    expect(await shrink(png, 'preview', { preview: 500 })).toEqual({ status: 'too-large' });
  });

  it('remakes a 2048 preview of noise that passes 4 MiB at 1024', async () => {
    const png = buildPng(noiseImage(2048, 2048, 3, 33));
    const source = memorySource(png);
    const result = expectOk(await shrinkPng(source, png.length, 'preview', new AbortController().signal));
    expect([result.width, result.height]).toEqual([1024, 1024]);
    expect(result.png.length).toBeLessThanOrEqual(4 * 1024 * 1024);
    expect(totalBytesRead(source)).toBe(png.length);
  }, 120_000);
});

describe('abort and source errors', () => {
  it('answers aborted without reading when the signal has already fired', async () => {
    const png = buildPng(patternImage(8, 8, 3));
    const source = memorySource(png);
    const controller = new AbortController();
    controller.abort();
    expect(await shrinkPng(source, png.length, 'preview', controller.signal)).toEqual({ status: 'aborted' });
    expect(source.reads).toHaveLength(0);
  });

  it('stops reading once the signal fires during a read', async () => {
    const png = buildPng(noiseImage(200, 200, 3));
    const controller = new AbortController();
    const source = memorySource(png, () => controller.abort());
    expect(await shrinkPng(source, png.length, 'preview', controller.signal)).toEqual({ status: 'aborted' });
    expect(source.reads).toHaveLength(1);
  });

  it('notices the signal between rows when the whole file was read in one block', async () => {
    const png = buildPng(patternImage(8, 300, 3));
    expect(png.length).toBeLessThan(64 * 1024);
    const controller = new AbortController();
    const source = memorySource(png, () => setImmediate(() => controller.abort()));
    expect(await shrinkPng(source, png.length, 'preview', controller.signal)).toEqual({ status: 'aborted' });
    expect(source.reads).toHaveLength(1);
  });

  it('checks the signal at least once every 64 decoded rows', async () => {
    // 6400 rows in a single read block; the 1x320 output adds only a handful of checks of its own.
    const png = buildPng(patternImage(2, 6400, 3));
    expect(png.length).toBeLessThan(64 * 1024);
    const controller = new AbortController();
    let checks = 0;
    const countingSignal = new Proxy(controller.signal, {
      get(target, property) {
        if (property === 'aborted') {
          checks += 1;
        }
        const value: unknown = Reflect.get(target, property, target);
        return typeof value === 'function' ? value.bind(target) : value;
      },
    });
    const result = expectOk(await shrinkPng(memorySource(png), png.length, 'thumbnail', countingSignal));
    expect([result.width, result.height]).toEqual([1, 320]);
    expect(checks).toBeGreaterThanOrEqual(6400 / 64);
  });

  it('passes a read error of the source through unchanged', async () => {
    const png = buildPng(noiseImage(200, 200, 3));
    const failure = Object.assign(new Error('permission denied'), { code: 'EACCES' });
    let calls = 0;
    const source: PngByteSource = {
      async read(buffer, offset, length, position) {
        calls += 1;
        if (calls === 2) {
          throw failure;
        }
        const bytesRead = Math.min(length, png.length - position);
        png.copy(buffer, offset, position, position + bytesRead);
        return { bytesRead };
      },
    };
    await expect(shrinkPng(source, png.length, 'preview', new AbortController().signal)).rejects.toBe(failure);
  });
});
