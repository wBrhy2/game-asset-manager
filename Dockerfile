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

# Piskel editor bundle (built above from piskel/), next to the GAM wrapper
# page that hosts it (frontend/piskel-edit.html)
COPY --from=piskel-build /piskel/dest/prod frontend/piskel/

# Pixelorama editor web export (built above from pixelorama/), next to
# frontend/pixelorama-edit.html
COPY --from=pixelorama-build /pixelorama/build/web frontend/pixelorama/

# tailscale sidecar payload (PLAN §38): the compose init service copies these
# from the image into its own named volume, so a pasted compose YAML works on
# any host with no ./remote folder to prepare first.
COPY remote/ remote/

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
