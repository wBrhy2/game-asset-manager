#!/bin/sh
# GAM post-export patch for the Pixelorama web build (see GAM-FORK.md).
#
# Godot's web shell refuses to start outside a "secure context" (HTTPS or
# localhost). GAM is normally served over plain HTTP on the LAN, where WebGL2
# and WebAssembly work fine but the secure-context extras do not. Two edits:
#   1. keep every real capability check, drop only the Secure Context entry
#      from Engine.getMissingFeatures();
#   2. force Godot's Dummy audio driver there - the AudioWorklet does not
#      exist outside a secure context and the web audio driver would throw
#      instead of falling back (audio is optional by design).
# Over HTTPS/localhost (e.g. the Tailscale remote path) nothing is changed.
#
# Usage: gam_web_patch.sh [path/to/index.html]   (default build/web/index.html)
set -eu

html="${1:-build/web/index.html}"

if grep -q "GAM web patch" "$html" 2>/dev/null; then
    exit 0
fi
if ! grep -q '<script src="index.js"></script>' "$html" \
        || ! grep -q 'new Engine(GODOT_CONFIG)' "$html"; then
    echo "gam_web_patch: expected shell markup not found in $html" >&2
    exit 1
fi

sed -i 's#<script src="index.js"></script>#<script src="index.js"></script><script>/* GAM web patch: no secure context needed on the LAN */ (function(){var g=Engine.getMissingFeatures.bind(Engine);Engine.getMissingFeatures=function(o){return g(o).filter(function(m){return String(m).indexOf("Secure Context")!==0;});};})();</script>#' "$html"

sed -i 's#const engine = new Engine(GODOT_CONFIG);#/* GAM web patch: no AudioWorklet without a secure context */\n\tif (!window.isSecureContext) { GODOT_CONFIG.args.push("--audio-driver", "Dummy"); }\n\tconst engine = new Engine(GODOT_CONFIG);#' "$html"

grep -q "GAM web patch" "$html"
