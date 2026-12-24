# GAM fork of LibreSprite

Upstream: https://github.com/LibreSprite/LibreSprite
Base: master at commit c8009f7 (2026-12-12), GPL-2.0 (LICENSE.txt kept)
Purpose: the hosted pixel-art editor inside GAM (PLAN §79).

## Local changes

1. `src/app/gam_bridge.h` + `src/app/gam_bridge.cpp` - new. In the
   Emscripten build, reads `Module.GAM` from the host page:
   - `openPath`: a document the host already wrote into the file system,
   - `savePath`: where Save As writes,
   - `saveDone(path, bytes)`: called after a successful save so the host can
     upload it to GAM.
   The native build compiles the inert stubs (every bridge call is guarded by
   `__EMSCRIPTEN__`), so desktop LibreSprite is unaffected.
2. `src/app/file_selector.cpp` - `show_file_selector` asks the bridge first;
   an empty answer falls through to the normal native/in-app selector.
3. `src/app/commands/cmd_save_file.cpp` - after a successful save to a
   bridged path, `gam::after_save()` hands the written bytes back.
4. `emscripten/CMakeLists.txt` - `gam_bridge.cpp` added to the source list,
   and `app/cmd/set_pixel.cpp` (upstream's hand-maintained list had drifted
   from the native one, failing the wasm link on image_script's SetPixel).
   The linker flags also export `_gam_execute_op`, the relay dispatcher.
5. Single-threaded web build (`GAM_WEB_SINGLETHREAD`), because GAM must run
   on unknown plain-HTTP hosts where browsers never grant
   SharedArrayBuffer:
   - `she/sdl2/she.cpp`: no pthread on the web. The blocking app loop runs on
     the browser thread, waits for `cfginit()` (IndexedDB loads
     asynchronously), and `sleep()` yields with `emscripten_sleep`
     UNCONDITIONALLY (Asyncify resumes right after), so nested modal loops
     (the script permission dialog, alerts) still receive input and a slow
     frame can never starve the browser.
   - `app/job.cpp`, `app/thumbnail_generator.cpp`: no worker threads on the
     web, the work runs inline.
   - `cfg/cfg.cpp`: `cfgwrite` refuses to overwrite saved settings that were
     never loaded (the empty `JSON.parse` crash).
   - `emscripten/CMakeLists.txt`: no `-pthread`/`USE_PTHREADS`/pool settings,
     `-s ASYNCIFY=1` with an 8 MB asyncify buffer, `-s STACK_SIZE=8388608`
      (the wasm call stack: the default 64 KB overflows while the quickjs
      extensions boot under Asyncify), and JS-lowered exceptions
     (`-fexceptions`, `SUPPORT_LONGJMP=emscripten`): Asyncify cannot unwind
     wasm exceptions.
6. `src/she/sdl2/sdl2_display.cpp` - `flip()` always blits into
   `m_doublebuffer` on Emscripten, because `present()` only ever uploads that
   buffer. The old `isGfxThread()` shortcut uploaded `m_surface` directly, which
   was harmless while the app ran on its own thread (never the gfx thread) but
   presented a stale black buffer once everything ran on one thread.
7. Single-thread follow-ups:
   - `src/app/task_manager.h`: no worker threads. `onTick()` runs one slice
     of the next pending task inline and re-queues tasks that stay alive, so
     permanent workers cannot hang the UI. `std::thread` throws
     "not supported" without pthreads (the Presets crash).
   - `src/she/sdl2/she.cpp`: `refresh()` syncs the SDL window to the canvas
     box even without the sleep/wake phase, so the wrapper's top bar does not
     leave the fixed-size buffer CSS-stretched.
8. `src/app/gam_bridge.h` + `src/app/gam_bridge.cpp` - the editor MCP relay
   dispatcher (`gam_execute_op`, bound to `Module.GAM.executeOp` by
   `frontend/js/libresprite-edit.js`). One op per call, answered as
   `{"ok":true,"result":...}` or `{"ok":false,"error":"..."}`. The v1 ops are
   `status`, `undo`, `redo`, `add_frame`, `add_layer`, `export_png` and
   `save`. Structure ops run the app's own commands and undo runs the
   document history, so undo covers agent edits. `export_png` renders every
   frame into one horizontal sheet and encodes it with libpng. `save` writes
   through Save As to `Module.GAM.savePath` (which fires `saveDone`) and
   returns the bytes as base64 for the server-side save route. `set_pixels`
   and `fill_rect` are not offered yet: they need format-specific image
   writes wrapped in `cmd::PatchCel`, more than a v1 dispatcher entry.

## Building the web editor

Upstream's own recipe (`INSTALL.md`, "Web (emscripten)"): a native build
first (generated sources and data), then

    emcmake cmake -S emscripten -B emscripten/build -G Ninja -DCMAKE_BUILD_TYPE=Release
    ninja -C emscripten/build

It uses pthreads, so the served page needs cross-origin isolation (COOP
`same-origin` + COEP `require-corp`); GAM sends those headers only for
`/libresprite-edit.html` and `/libresprite/` (`app/gam/main.py`).

GAM's Dockerfile has the build stage; the runtime artifacts land in
`frontend/libresprite/`. The GAM wrapper is `frontend/libresprite-edit.html`
plus `frontend/js/libresprite-edit.js`.
