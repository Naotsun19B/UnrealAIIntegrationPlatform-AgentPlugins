import { readFileSync, readdirSync } from 'node:fs';
import * as path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

// Paseo builds the server and shared code into one bundle and refuses the whole plugin when that
// bundle reaches a module under client/ ("client-only module cannot be imported into the plugin
// shared bundle"). The type checker and the tests cannot see that rule, so it is checked here.

const PLUGIN_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const CLIENT_ROOT = path.join(PLUGIN_ROOT, 'client');

// Matches the specifier of `import ... from '...'`, `export ... from '...'`, a bare `import '...'`
// and a dynamic `import('...')`.
const IMPORT_SPECIFIER_PATTERN = /(?:\bfrom\s*|\bimport\s*\(?\s*)['"]([^'"]+)['"]/g;

/** The relative import specifiers in a source text, in the order they appear. */
function relativeSpecifiersOf(sourceText: string): string[] {
  const specifiers: string[] = [];
  for (const match of sourceText.matchAll(IMPORT_SPECIFIER_PATTERN)) {
    if (match[1].startsWith('.')) {
      specifiers.push(match[1]);
    }
  }
  return specifiers;
}

/** True when the specifier, imported from `importerPath`, points into the client/ folder. */
function reachesClient(importerPath: string, specifier: string): boolean {
  const target = path.resolve(path.dirname(importerPath), specifier);
  const fromClient = path.relative(CLIENT_ROOT, target);
  return fromClient === '' || (!fromClient.startsWith('..') && !path.isAbsolute(fromClient));
}

/** Every .ts and .tsx file under a folder of the plugin, searched recursively. */
function sourceFilesUnder(folder: string): string[] {
  return readdirSync(folder, { recursive: true, withFileTypes: true })
    .filter((entry) => entry.isFile() && /\.tsx?$/.test(entry.name))
    .map((entry) => path.join(entry.parentPath, entry.name));
}

/** The files Paseo puts into the shared bundle: the server entry and everything under server/ and shared/. */
function sharedBundleSources(): string[] {
  return [
    path.join(PLUGIN_ROOT, 'index.server.ts'),
    ...sourceFilesUnder(path.join(PLUGIN_ROOT, 'server')),
    ...sourceFilesUnder(path.join(PLUGIN_ROOT, 'shared')),
  ];
}

describe('the shared bundle stays out of client/', () => {
  it('finds the relative imports of every form and tells which reach client/', () => {
    // The control: the check has to flag each form it claims to see, or a pass says nothing.
    const importer = path.join(PLUGIN_ROOT, 'shared', 'contracts.ts');
    const sourceText = [
      "import { a } from '../client/vendored/summary';",
      "export { b } from './vendored/summary';",
      "import '../client/side-effect';",
      "const lazy = import('../client/lazy');",
      "import { z } from 'zod';",
    ].join('\n');

    const specifiers = relativeSpecifiersOf(sourceText);

    expect(specifiers).toEqual([
      '../client/vendored/summary',
      './vendored/summary',
      '../client/side-effect',
      '../client/lazy',
    ]);
    expect(specifiers.map((specifier) => reachesClient(importer, specifier))).toEqual([true, false, true, true]);
  });

  it('has no file of the server entry, server/ or shared/ that imports from client/', () => {
    const sources = sharedBundleSources();
    const offenders = sources.flatMap((sourcePath) =>
      relativeSpecifiersOf(readFileSync(sourcePath, 'utf8'))
        .filter((specifier) => reachesClient(sourcePath, specifier))
        .map((specifier) => `${path.relative(PLUGIN_ROOT, sourcePath)} imports ${specifier}`),
    );

    // Seeing no file at all would pass for the wrong reason.
    expect(sources.length).toBeGreaterThan(5);
    expect(offenders).toEqual([]);
  });
});
