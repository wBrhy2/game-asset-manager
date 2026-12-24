/**
 * GAM integration - the only custom entry point of this fork.
 *
 * GAM serves this editor in an iframe and talks to it through window.GAM:
 * - loadModel(json): open a saved .piskel source, or a model GAM built from
 *   the asset's final PNG (a sprite strip is split into frames using the
 *   asset's own strip settings before it gets here).
 * - serialize(): the current sprite as a .piskel JSON string.
 * - getSize(): {width, height, frames} of the current sprite.
 * - download: assigned by the host. Every file the editor wants to download
 *   passes through it; return true when the host took the file (source save),
 *   false to keep the normal browser download (exports stay native).
 * - publishFinal: assigned by the host. The save menu's "Save spritesheet as .png"
 *   renders the framesheet and hands it over as the asset's new final art.
 * - ops and executeOp: the editor MCP relay surface. The host page forwards
 *   ops from GAM and advertises exactly the names in ops. The implementation
 *   lives in gam-editor-ops.ts.
 *
 * Keep GAM-specific code in this file so upstream updates stay mergeable.
 */
import { app } from "@/app";
import {
  EDITOR_OPS,
  type EditorOpOutcome,
  executeEditorOp
} from "@/gam-editor-ops";
import type { Piskel } from "@/model/Piskel";
import { RenderedFrame } from "@/model/frame/RenderedFrame";
import { PiskelRenderer } from "@/rendering/PiskelRenderer";
import { BlobUtils } from "@/utils/BlobUtils";
import { CanvasUtils } from "@/utils/CanvasUtils";
import { FrameUtils } from "@/utils/FrameUtils";
import { LayerUtils } from "@/utils/LayerUtils";
import type { SerializedPiskel } from "@/utils/serialization/Deserializer";
import { Deserializer } from "@/utils/serialization/Deserializer";
import { Serializer } from "@/utils/serialization/Serializer";

type DownloadHook = (content: Blob, filename: string) => boolean;

export type GamBridge = {
  ready: boolean;
  ops: string[];
  download?: DownloadHook;
  publishFinal?: (pngDataUrl: string) => void;
  loadModel(json: string): Promise<void>;
  serialize(): string;
  getSize(): { width: number; height: number; frames: number };
  executeOp(
    op: string,
    args?: Record<string, unknown>
  ): Promise<EditorOpOutcome>;
};

const gam: GamBridge = {
  ready: false,
  ops: EDITOR_OPS,

  executeOp(
    op: string,
    args?: Record<string, unknown>
  ): Promise<EditorOpOutcome> {
    return executeEditorOp(op, args);
  },

  loadModel(json: string): Promise<void> {
    return new Promise((resolve, reject) => {
      let data: SerializedPiskel;
      try {
        data = JSON.parse(json) as SerializedPiskel;
      } catch (e) {
        reject(e);
        return;
      }
      Deserializer.deserialize(
        data,
        (piskel) => {
          const controller = app.piskelController;
          if (!controller) {
            reject(new Error("editor not ready"));
            return;
          }
          controller.setPiskel(piskel);
          resolve();
        },
        reject
      );
    });
  },

  serialize(): string {
    const controller = app.piskelController;
    if (!controller) {
      throw new Error("editor not ready");
    }
    return Serializer.serialize(controller.getPiskel());
  },

  getSize(): { width: number; height: number; frames: number } {
    const controller = app.piskelController;
    if (!controller) {
      return { width: 0, height: 0, frames: 0 };
    }
    return {
      width: controller.getWidth(),
      height: controller.getHeight(),
      frames: controller.getFrameCount()
    };
  }
};

const win = window as unknown as {
  GAM?: GamBridge;
  piskelReadyCallbacks?: Array<() => void>;
};

/* One shared spritesheet layout value: the export panel and the save menu
 * both edit it, so the two UIs can never disagree. */
let sheetColumns: number | null = null;

export function getSheetColumns(): number | null {
  return sheetColumns;
}

export function setSheetColumns(columns: number | null): void {
  sheetColumns = columns;
}

/** Piskel's best-fit column count, the export panel's default layout. */
export function bestFitColumns(
  frames: number,
  width: number,
  height: number
): number {
  if (!frames || !width || !height) {
    return 1;
  }
  const ratio = width / height;
  const best = Math.round(Math.sqrt(frames / ratio));
  return Math.min(Math.max(best, 1), frames);
}

/**
 * Route a plain save to the host: the serialized .piskel goes through the
 * same download hook as the "save to file" menu. Returns false when the
 * editor is not hosted so callers keep their normal behavior.
 */
export function saveToGam(piskel: Piskel): boolean {
  const gam = win.GAM;
  if (!gam?.download) {
    return false;
  }
  const name = piskel.getDescriptor().name;
  BlobUtils.stringToBlob(
    Serializer.serialize(piskel),
    (blob: Blob) => gam.download?.(blob, name + ".piskel"),
    "application/piskel+json"
  );
  return true;
}

/**
 * The save menu's "Save spritesheet as .png": render the framesheet with the chosen
 * columns and hand it to the host as the asset's new final art. False when
 * not hosted (standalone Piskel uses its export panel instead).
 */
export function saveFinalPng(columns?: number): boolean {
  const controller = app.piskelController;
  const host = win.GAM;
  if (!controller || !host?.publishFinal) {
    return false;
  }
  const renderer = new PiskelRenderer(controller);
  const canvas = renderer.renderAsCanvas(
    columns && columns > 0 ? columns : undefined
  );
  host.publishFinal(canvas.toDataURL("image/png"));
  return true;
}

/**
 * The save menu's "Save frame as .png": the frame currently in view (all its
 * layers merged), published exactly like the sheet save.
 */
export function saveCurrentFramePng(): boolean {
  const controller = app.piskelController;
  const host = win.GAM;
  if (!controller || !host?.publishFinal) {
    return false;
  }
  const merged = LayerUtils.mergeFrameAt(
    controller.getLayers(),
    controller.getCurrentFrameIndex()
  );
  const canvas =
    merged instanceof RenderedFrame
      ? CanvasUtils.createFromImage(merged.getRenderedFrame())
      : FrameUtils.toImage(merged);
  host.publishFinal(canvas.toDataURL("image/png"));
  return true;
}

win.GAM = gam;
win.piskelReadyCallbacks = win.piskelReadyCallbacks || [];
win.piskelReadyCallbacks.push(() => {
  gam.ready = true;
});
