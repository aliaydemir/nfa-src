#!/bin/bash
# Builds index.html, the one self-contained page of the film, from the parts in src/.
# The page needs nothing else: no server, no network, no audio or image files.
set -e
cd "$(dirname "$0")"
cat src/head.html src/engine.js src/audio.js src/scenes1.js src/scenes2.js src/scenes3.js src/boot.js > index.html
size="$(wc -c < index.html | tr -d ' ')"
if command -v node >/dev/null 2>&1; then
    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT
    cat src/engine.js src/audio.js src/scenes1.js src/scenes2.js src/scenes3.js src/boot.js | sed '/^<\/script>/,$d' > "$tmp/film.js"
    node --check "$tmp/film.js"
    echo "index.html built ($size bytes), script syntax ok"
else
    echo "index.html built ($size bytes); node not found, syntax not checked"
fi
