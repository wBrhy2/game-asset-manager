# --- Piskel editor: our fork under piskel/ is built with Node and ships as
# plain static files inside the app image (served like any frontend file) ---
FROM node:22-slim AS piskel-build
WORKDIR /piskel
COPY piskel/package.json piskel/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY piskel/ ./
RUN npm run build


# --- Pixelorama editor: our fork under pixelorama/ is a Godot project, so the
# web export is produced here with the exact Godot version it targets and
# ships as static files. The export templates are one ~1 GB download for all
# platforms (Godot publishes no per-platform split); the layer caches on the
# version argument. Upstream CI builds this same export the same way. ---
FROM debian:bookworm-slim AS pixelorama-build
ARG PIXELORAMA_GODOT_VERSION=4.7.1
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl unzip \
    && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL -o /tmp/godot.zip \
      "https://github.com/godotengine/godot/releases/download/${PIXELORAMA_GODOT_VERSION}-stable/Godot_v${PIXELORAMA_GODOT_VERSION}-stable_linux.x86_64.zip" \
    && unzip -q /tmp/godot.zip -d /opt/godot \
    && mv /opt/godot/Godot_v*_linux.x86_64 /opt/godot/godot \
    && rm /tmp/godot.zip
RUN curl -fsSL -o /tmp/templates.tpz \
      "https://github.com/godotengine/godot/releases/download/${PIXELORAMA_GODOT_VERSION}-stable/Godot_v${PIXELORAMA_GODOT_VERSION}-stable_export_templates.tpz" \
    && unzip -q /tmp/templates.tpz -d /tmp/tpl \
    && mkdir -p /root/.local/share/godot/export_templates \
    && mv /tmp/tpl/templates \
          /root/.local/share/godot/export_templates/${PIXELORAMA_GODOT_VERSION}.stable \
    && rm -rf /tmp/tpl /tmp/templates.tpz
COPY pixelorama/ /pixelorama/
WORKDIR /pixelorama
# The first import pass is noisy by design (dependencies parse before their
# classes register); upstream CI marks it continue-on-error for the same
# reason. The export run is the real gate.
RUN /opt/godot/godot --headless --import || true
RUN mkdir -p /pixelorama/build/web \
    && /opt/godot/godot --headless --export-release "Web" \
         /pixelorama/build/web/index.html
# GAM runs over plain HTTP on the LAN (not a "secure context"): drop only that
# gate from the exported shell, see pixelorama/gam_web_patch.sh. Invoked via
# sh so the build never depends on the file's executable bit.
RUN sh /pixelorama/gam_web_patch.sh /pixelorama/build/web/index.html


# --- Blockbench editor: our fork under blockbench/ is a JS app bundled with
# esbuild; only the web bundle and its static tree ship ---
FROM node:22-slim AS blockbench-build
WORKDIR /blockbench
COPY blockbench/package.json blockbench/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY blockbench/ ./
RUN npm run build-web


# --- LibreSprite editor: our fork under libresprite/ is a C++ app built for
# the web with Emscripten, following upstream's own recipe (INSTALL.md). The
# native build runs first: the web build reuses its generated sources and
# data. The runtime uses pthreads, so the served page needs cross-origin
# isolation (app/gam/main.py sends the headers only there). ---
FROM debian:bookworm-slim AS libresprite-build
ARG EMSDK_VERSION=6.0.10
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential ca-certificates curl git ninja-build python3 \
        libarchive-dev libfreetype6-dev libgif-dev libjpeg-dev \
        libpixman-1-dev libpng-dev libsdl2-dev libsdl2-image-dev \
        libtinyxml2-dev libwebp-dev libx11-dev libxcursor-dev zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*
# bookworm's cmake is too old (the project needs >= 4.1): mirror upstream CI
RUN curl -fsSL -o /tmp/cmake.tar.gz \
      https://github.com/Kitware/CMake/releases/download/v4.4.3/cmake-4.4.3-linux-x86_64.tar.gz \
    && tar -xzf /tmp/cmake.tar.gz -C /usr/local --strip-components=1 \
    && rm /tmp/cmake.tar.gz
# emsdk BEFORE the source copy: this layer only depends on the base image and
# EMSDK_VERSION, so a source change reuses it instead of re-downloading the
# ~330 MB toolchain (a slow NAS link once ate the whole job timeout here).
RUN git clone --depth 1 https://github.com/emscripten-core/emsdk.git /emsdk \
    && cd /emsdk \
    && ./emsdk install ${EMSDK_VERSION} \
    && ./emsdk activate ${EMSDK_VERSION}
COPY libresprite/ /libresprite/
WORKDIR /libresprite
RUN mkdir -p build && cd build \
    && cmake -G Ninja -DCMAKE_BUILD_TYPE=Release .. \
    && ninja libresprite
# A fresh emsdk cache hits a port assertion on the first link; upstream CI
# pre-builds the freetype port once (emscripten-core/emscripten#20204).
# bash: emsdk_env.sh is written for it, and Docker's RUN uses /bin/sh.
RUN bash -c ". /emsdk/emsdk_env.sh \
    && printf 'int main(){}\n' > /tmp/dummy.c \
    && emcc -O2 -sUSE_FREETYPE /tmp/dummy.c -o /tmp/dummy.js"
RUN bash -c ". /emsdk/emsdk_env.sh \
    && emcmake cmake -S emscripten -B emscripten/build -G Ninja \
         -DCMAKE_BUILD_TYPE=Release \
    && ninja -C emscripten/build"


FROM python:3.12-slim

# Link the published package to the public repo on GitHub (GHCR reads
# this label and shows the package under the repository).
LABEL org.opencontainers.image.source="https://github.com/wBrhy2/game-asset-manager"

# --- system tools: godot headless runtime + image/video post-processing ---
ARG GODOT_VERSION=4.7
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl unzip \
        xvfb xauth libgl1 libglx-mesa0 libx11-6 libx11-xcb1 libxcursor1 libxinerama1 \
        libxrandr2 libxi6 libxkbcommon0 libasound2t64 \
        imagemagick ffmpeg \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL -o /tmp/godot.zip \
      "https://github.com/godotengine/godot/releases/download/${GODOT_VERSION}-stable/Godot_v${GODOT_VERSION}-stable_linux.x86_64.zip" \
    && mkdir -p /opt/godot \
    && unzip -q /tmp/godot.zip -d /opt/godot \
    && mv /opt/godot/Godot_v*_linux.x86_64 /opt/godot/godot \
    && rm /tmp/godot.zip

WORKDIR /srv/gam

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# release version anchor (gam/__init__.py and the tag pipeline read this)
COPY __version__.py .

# app source
COPY app/ app/
COPY frontend/ frontend/
# agent skill, served read-only at /skill/ and shipped for local loading
COPY skill/ skill/

# editor plugin sources, packaged for the Manual's plugin pages (below)
COPY blender-addon/ blender-addon/
COPY fontforge-addon/ fontforge-addon/
COPY gimp-addon/ gimp-addon/
COPY inkscape-addon/ inkscape-addon/
COPY krita-addon/ krita-addon/
COPY tiled-addon/ tiled-addon/
RUN mkdir -p frontend/plugins \
    && python -c "import shutil; \
[shutil.make_archive('frontend/plugins/' + n + '-addon', 'zip', '.', n + '-addon') \
 for n in ('blender', 'fontforge', 'gimp', 'inkscape', 'krita', 'tiled')]"

# Piskel editor bundle (built above from piskel/), next to the GAM wrapper
# page that hosts it (frontend/piskel-edit.html)
COPY --from=piskel-build /piskel/dest/prod frontend/piskel/

# Pixelorama editor web export (built above from pixelorama/), next to
# frontend/pixelorama-edit.html
COPY --from=pixelorama-build /pixelorama/build/web frontend/pixelorama/

# Blockbench editor web build (built above from blockbench/), next to
# frontend/blockbench-edit.html. The static tree is upstream's; the bundle
# and the GAM bridge plugin are the local parts.
COPY --from=blockbench-build /blockbench/index.html \
     /blockbench/favicon.png /blockbench/manifest.webmanifest \
     /blockbench/assets /blockbench/css /blockbench/font /blockbench/icons \
     /blockbench/lang /blockbench/lib /blockbench/themes \
     /blockbench/plugins frontend/blockbench/
COPY --from=blockbench-build /blockbench/dist/bundle.js frontend/blockbench/dist/

# LibreSprite editor web build (built above from libresprite/), hosted by
# frontend/libresprite-edit.html. The glob brings every runtime artifact
# (js, wasm, data, and any pthread worker file).
COPY --from=libresprite-build /libresprite/emscripten/build/libresprite.* frontend/libresprite/

# tailscale sidecar payload (PLAN §38): the compose init service copies these
# from the image into its own named volume, so a pasted compose YAML works on
# any host with no ./remote folder to prepare first.
COPY remote/ remote/

# editor worker payload (editor-mcp plan): same pattern, the
# editor-worker-init compose service fills its volume from /srv/gam/editor-worker
COPY editor-worker/ editor-worker/

# godot runner project (project.godot + canary.gd)
RUN cp -r app/runner /srv/gam/runner

# The app runs as a host-configurable uid (APP_UID in compose), so the
# runner jobs scratch dir cannot be chowned at build time. It only holds
# transient per-run script and context files, so it is world writable.
RUN mkdir -p /srv/gam/runner/jobs && chmod 0777 /srv/gam/runner/jobs

# library / output / runtime dirs (bind-mounted over at run time)
RUN mkdir -p library output data

# --- M0 acceptance: the canary GDScript must render a PNG inside this image ---
RUN cd /srv/gam/runner \
    && xvfb-run -a /opt/godot/godot --headless --path . \
         --display-driver x11 --rendering-method gl_compatibility \
         --script res://canary.gd -- --out /tmp/canary.png \
    && test -s /tmp/canary.png \
    && echo "GAM build: godot canary PNG rendered OK" \
    && rm /tmp/canary.png

ENV GAM_LIBRARY_ROOT=/srv/gam/library \
    GAM_OUTPUT_ROOT=/srv/gam/output \
    GAM_RUNNER_ROOT=/srv/gam/runner \
    DB_HOST=db DB_PORT=5432 DB_NAME=gam DB_USER=gam \
    PYTHONUNBUFFERED=1

EXPOSE 8420
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8420/api/health', timeout=4).status==200 else 1)"

CMD ["uvicorn", "gam.main:app", "--app-dir", "app", "--host", "0.0.0.0", "--port", "8420"]
