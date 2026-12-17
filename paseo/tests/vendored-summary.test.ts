import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const testsDir = path.dirname(fileURLToPath(import.meta.url));

describe('vendored summary.ts', () => {
  it("is a byte-for-byte copy of the Claude Code Mod's file", () => {
    const vendored = readFileSync(path.join(testsDir, '../shared/vendored/summary.ts'));
    const source = readFileSync(
      path.join(testsDir, '../../plugins/uaip-result-view/hooks/helpers/summary.ts'),
    );
    expect(vendored.equals(source)).toBe(true);
  });
});
