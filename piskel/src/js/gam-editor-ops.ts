/**
 * GAM editor ops - the Piskel side of the editor MCP relay.
 *
 * The host page (frontend/js/piskel-edit.js) forwards ops from GAM over a
 * WebSocket and reads this bridge through window.GAM. Every op that changes
 * the sprite goes through Piskel's own history, so the editor's undo and
 * redo work on agent edits the same way they work on mouse edits.
 *
 * Ops run on the active layer and frame. An agent selects first when it
 * wants another cell.
 */
import { Constants } from "@/Constants";
import { Events, type Replayable } from "@/Events";
import { app } from "@/app";
import type { Frame } from "@/model/Frame";
import { Palette } from "@/model/Palette";
import { PiskelRenderer } from "@/rendering/PiskelRenderer";
import { HistoryService } from "@/service/HistoryService";
import { PixelUtils } from "@/utils/PixelUtils";
import { UserSettings } from "@/utils/UserSettings";
import { assertInitialized, colorToInt } from "@/utils/core";
import { Serializer } from "@/utils/serialization/Serializer";

export type EditorOpArgs = Record<string, unknown>;

export type EditorOpOutcome =
  | { ok: true; result: unknown }
  | { ok: false; error: string };

type OpHandler = (args: EditorOpArgs) => Promise<unknown> | unknown;

type PixelEdit = { x: number; y: number; color: string };

type PublicController = NonNullable<typeof app.piskelController>;

function controller(): PublicController {
  return assertInitialized(app.piskelController, "piskelController");
}

function readInteger(
  args: EditorOpArgs,
  key: string,
  fallback?: number
): number {
  const raw = args[key];
  if (raw === undefined || raw === null) {
    if (fallback === undefined) {
      throw new Error("missing argument: " + key);
    }
    return fallback;
  }
  const value = typeof raw === "number" ? raw : Number(raw);
  if (!Number.isFinite(value)) {
    throw new Error("invalid number for " + key + ": " + String(raw));
  }
  return Math.trunc(value);
}

/** null, "" and a missing key all mean transparent. */
function readColor(args: EditorOpArgs, key: string): string {
  const raw = args[key];
  if (raw === undefined || raw === null || raw === "") {
    return Constants.TRANSPARENT_COLOR;
  }
  if (typeof raw !== "string" || !window.tinycolor(raw).ok) {
    throw new Error("invalid color for " + key + ": " + String(raw));
  }
  return raw;
}

function statusResult(): Record<string, unknown> {
  const piskel = controller();
  return {
    width: piskel.getWidth(),
    height: piskel.getHeight(),
    frames: piskel.getFrameCount(),
    layers: piskel.getLayers().length,
    frame: piskel.getCurrentFrameIndex(),
    layer: piskel.getCurrentLayerIndex(),
    fps: piskel.getFPS()
  };
}

/* ------------------------------------------------------------ pixel edits */

const pixelReplay: Replayable = {
  replay(frame: Frame, replayData: unknown): void {
    const data = replayData as { pixels: PixelEdit[] };
    for (const pixel of data.pixels) {
      frame.setPixel(pixel.x, pixel.y, pixel.color);
    }
  }
};

/**
 * Apply pixels to the active frame and record one history state. The state
 * replays the exact pixel list, not a tool gesture, so undo is deterministic.
 */
function commitPixelEdits(pixels: PixelEdit[]): void {
  if (!pixels.length) {
    return;
  }
  const frame = controller().getCurrentFrame();
  for (const pixel of pixels) {
    frame.setPixel(pixel.x, pixel.y, pixel.color);
  }
  $.publish(Events.PISKEL_SAVE_STATE, {
    type: HistoryService.REPLAY,
    scope: pixelReplay,
    replay: { pixels: pixels.map((p) => ({ ...p })) }
  });
}

function opStatus(): Record<string, unknown> {
  return statusResult();
}

function opSetPixels(args: EditorOpArgs): Record<string, unknown> {
  const raw = args.pixels;
  if (!Array.isArray(raw)) {
    throw new Error("set_pixels needs a pixels array of {x, y, color}");
  }
  const pixels: PixelEdit[] = raw.map((entry, index) => {
    if (!entry || typeof entry !== "object") {
      throw new Error("pixel " + index + " is not an object");
    }
    const obj = entry as EditorOpArgs;
    return {
      x: readInteger(obj, "x"),
      y: readInteger(obj, "y"),
      color: readColor(obj, "color")
    };
  });
  commitPixelEdits(pixels);
  return { applied: pixels.length };
}

function opFillRect(args: EditorOpArgs): Record<string, unknown> {
  const x = readInteger(args, "x");
  const y = readInteger(args, "y");
  const w = readInteger(args, "w");
  const h = readInteger(args, "h");
  if (w <= 0 || h <= 0) {
    throw new Error("fill_rect needs positive w and h");
  }
  const color = readColor(args, "color");
  const frame = controller().getCurrentFrame();
  const pixels: PixelEdit[] = [];
  for (let dy = 0; dy < h; dy++) {
    for (let dx = 0; dx < w; dx++) {
      const px = x + dx;
      const py = y + dy;
      if (frame.containsPixel(px, py)) {
        pixels.push({ x: px, y: py, color });
      }
    }
  }
  commitPixelEdits(pixels);
  return { applied: pixels.length };
}

function opFillRegion(args: EditorOpArgs): Record<string, unknown> {
  const frame = controller().getCurrentFrame();
  const x = readInteger(args, "x");
  const y = readInteger(args, "y");
  const color = readColor(args, "color");
  if (!frame.containsPixel(x, y)) {
    throw new Error("pixel out of bounds: " + x + "," + y);
  }
  if (frame.getPixel(x, y) === colorToInt(color)) {
    return { applied: 0 };
  }
  const pixels: PixelEdit[] = PixelUtils.getSimilarConnectedPixelsFromFrame(
    frame,
    x,
    y
  ).map((p) => ({ x: p.col, y: p.row, color }));
  commitPixelEdits(pixels);
  return { applied: pixels.length };
}

/* --------------------------------------------------------------- structure */

function opAddFrame(args: EditorOpArgs): Record<string, unknown> {
  const piskel = controller();
  const index = readInteger(args, "index", piskel.getCurrentFrameIndex() + 1);
  if (index < 0 || index > piskel.getFrameCount()) {
    throw new Error("frame index out of range: " + index);
  }
  piskel.addFrameAt(index);
  return statusResult();
}

function opRemoveFrame(args: EditorOpArgs): Record<string, unknown> {
  const piskel = controller();
  if (piskel.getFrameCount() <= 1) {
    throw new Error("cannot remove the last frame");
  }
  const index = readInteger(args, "index", piskel.getCurrentFrameIndex());
  if (index < 0 || index >= piskel.getFrameCount()) {
    throw new Error("frame index out of range: " + index);
  }
  piskel.removeFrameAt(index);
  return statusResult();
}

function opAddLayer(args: EditorOpArgs): Record<string, unknown> {
  const name =
    typeof args.name === "string" && args.name.trim()
      ? args.name.trim()
      : undefined;
  controller().createLayer(name);
  return statusResult();
}

function opRemoveLayer(args: EditorOpArgs): Record<string, unknown> {
  const piskel = controller();
  if (piskel.getLayers().length <= 1) {
    throw new Error("cannot remove the last layer");
  }
  const index = readInteger(args, "index", piskel.getCurrentLayerIndex());
  if (!piskel.hasLayerAt(index)) {
    throw new Error("layer index out of range: " + index);
  }
  piskel.setCurrentLayerIndex(index);
  piskel.removeCurrentLayer();
  return statusResult();
}

function opSelect(args: EditorOpArgs): Record<string, unknown> {
  const piskel = controller();
  if (args.frame !== undefined) {
    const index = readInteger(args, "frame");
    if (!piskel.hasFrameAt(index)) {
      throw new Error("frame index out of range: " + index);
    }
    piskel.setCurrentFrameIndex(index);
  }
  if (args.layer !== undefined) {
    const index = readInteger(args, "layer");
    if (!piskel.hasLayerAt(index)) {
      throw new Error("layer index out of range: " + index);
    }
    piskel.setCurrentLayerIndex(index);
  }
  return statusResult();
}

/* ----------------------------------------------------------------- palette */

const AGENT_PALETTE_ID = "gam-agent-palette";
const AGENT_PALETTE_NAME = "GAM agent";

function opSetPalette(args: EditorOpArgs): Record<string, unknown> {
  const raw = args.colors;
  if (!Array.isArray(raw)) {
    throw new Error("set_palette needs a colors array");
  }
  const colors: string[] = raw.map((value, index) => {
    if (typeof value !== "string" || !window.tinycolor(value).ok) {
      throw new Error("invalid color at index " + index + ": " + String(value));
    }
    return value;
  });
  const palettes = assertInitialized(app.paletteService, "paletteService");
  palettes.savePalette(
    new Palette(AGENT_PALETTE_ID, AGENT_PALETTE_NAME, colors)
  );
  UserSettings.set(UserSettings.SELECTED_PALETTE, AGENT_PALETTE_ID);
  return { palette: AGENT_PALETTE_NAME, colors: colors.length };
}

/* ----------------------------------------------------------------- history */

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => {
    window.setTimeout(resolve, ms);
  });
}

/** Resolve on the next history load, or after the timeout. */
function waitForHistoryLoaded(timeoutMs: number): Promise<void> {
  return new Promise((resolve) => {
    let settled = false;
    const finish = (): void => {
      if (settled) {
        return;
      }
      settled = true;
      $.unsubscribe(Events.HISTORY_STATE_LOADED, finish);
      resolve();
    };
    $.subscribe(Events.HISTORY_STATE_LOADED, finish);
    window.setTimeout(finish, timeoutMs);
  });
}

async function moveHistory(undo: boolean): Promise<Record<string, unknown>> {
  const history = assertInitialized(app.historyService, "historyService");
  const target = history.currentIndex + (undo ? -1 : 1);
  if (target < 0 || target >= history.stateQueue.length) {
    return { index: history.currentIndex, changed: false };
  }
  // Loads are throttled, a burst of ops must not silently drop one.
  const wait =
    HistoryService.LOAD_STATE_INTERVAL +
    10 -
    (Date.now() - history.lastLoadState);
  if (wait > 0) {
    await delay(wait);
  }
  const loaded = waitForHistoryLoaded(1500);
  if (undo) {
    history.undo();
  } else {
    history.redo();
  }
  await loaded;
  return {
    index: history.currentIndex,
    changed: history.currentIndex === target
  };
}

/* ---------------------------------------------------------------- document */

/** UTF-8 text to standard base64, the shape GAM's upload pipeline reads. */
function toBase64(text: string): string {
  const bytes = new TextEncoder().encode(text);
  let binary = "";
  for (const byte of bytes) {
    binary += String.fromCharCode(byte);
  }
  return window.btoa(binary);
}

/**
 * The current document as a .piskel source, base64 under `data`.
 * GAM's editor_save reads filename and ext, then pushes the bytes through
 * the normal upload path. Read-only, so it adds nothing to the history.
 */
function opSave(): Record<string, unknown> {
  const piskel = controller().getPiskel();
  const json = Serializer.serialize(piskel);
  return {
    filename: (piskel.getDescriptor().name || "sprite") + ".piskel",
    ext: ".piskel",
    mime: "application/piskel+json",
    data: toBase64(json)
  };
}

/* ------------------------------------------------------------------ export */

function opExportPng(args: EditorOpArgs): Record<string, unknown> {
  const piskel = controller();
  const columns =
    args.columns === undefined ? undefined : readInteger(args, "columns");
  const canvas = new PiskelRenderer(piskel).renderAsCanvas(
    columns && columns > 0 ? columns : undefined
  );
  const dataUrl = canvas.toDataURL("image/png");
  return {
    mime: "image/png",
    png: dataUrl.slice(dataUrl.indexOf(",") + 1),
    width: canvas.width,
    height: canvas.height,
    frames: piskel.getFrameCount()
  };
}

/* ------------------------------------------------------------------- table */

const OPS: Record<string, OpHandler> = {
  status: opStatus,
  set_pixels: opSetPixels,
  fill_rect: opFillRect,
  fill_region: opFillRegion,
  add_frame: opAddFrame,
  remove_frame: opRemoveFrame,
  add_layer: opAddLayer,
  remove_layer: opRemoveLayer,
  select: opSelect,
  set_palette: opSetPalette,
  undo: () => moveHistory(true),
  redo: () => moveHistory(false),
  export_png: opExportPng,
  save: opSave
};

/** Exactly the ops this editor answers, advertised in the relay hello. */
export const EDITOR_OPS: string[] = Object.keys(OPS);

export async function executeEditorOp(
  op: string,
  args?: EditorOpArgs
): Promise<EditorOpOutcome> {
  const handler = OPS[op];
  if (!handler) {
    return { ok: false, error: "unknown op: " + op };
  }
  try {
    const result = await handler(args ?? {});
    return { ok: true, result: result ?? null };
  } catch (error) {
    return {
      ok: false,
      error: error instanceof Error ? error.message : String(error)
    };
  }
}
