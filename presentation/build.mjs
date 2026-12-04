#!/usr/bin/env node
// Builds index.html, the one self-contained page of the film, from the parts in src/.
// The page needs nothing else: no server, no network, no audio or image files.
// Usage: node presentation/build.mjs
import { readFileSync, writeFileSync } from 'node:fs';
import { Script } from 'node:vm';

const here = new URL('.', import.meta.url);
const part = name => readFileSync(new URL('src/' + name, here));
const scripts = ['engine.js', 'audio.js', 'scenes1.js', 'scenes2.js', 'scenes3.js', 'boot.js'].map(part);
const page = Buffer.concat([part('head.html'), ...scripts]);
writeFileSync(new URL('index.html', here), page);

// The page's script is everything before the closing tag in boot.js: it has to parse.
const code = Buffer.concat(scripts).toString('utf8').split(/^<\/script>/m)[0];
new Script(code, { filename: 'film.js' });
console.log(`index.html built (${page.length} bytes), script syntax ok`);
