import { Events } from "@/Events";
import { app } from "@/app";
import {
  bestFitColumns,
  getSheetColumns,
  saveCurrentFramePng,
  saveFinalPng,
  saveToGam,
  setSheetColumns
} from "@/gam-bridge";
import { Descriptor } from "@/model/piskel/Descriptor";
import { Dom } from "@/utils/Dom";
import { Environment } from "@/utils/Environment";
import type { ListenerCallback } from "@/utils/Event";
import { Template } from "@/utils/Template";
import { assertInitialized } from "@/utils/core";
import type { PublicPiskelController } from "@/controller/piskel/PublicPiskelController";
import { AbstractSettingController } from "./AbstractSettingController";

const PARTIALS = {
  DESKTOP: "save-desktop-partial",
  LOCALSTORAGE: "save-localstorage-partial",
  FILEDOWNLOAD: "save-file-download-partial"
};

export class SaveController extends AbstractSettingController {
  piskelController: PublicPiskelController;
  saveForm: HTMLElement | undefined;
  piskelName: HTMLElement | undefined;
  descriptionInput: HTMLInputElement | undefined;
  nameInput: HTMLInputElement | undefined;
  saveLocalStorageButton: HTMLElement | null | undefined;
  saveDesktopButton: HTMLElement | null | undefined;
  saveDesktopAsNewButton: HTMLElement | null | undefined;
  saveFileDownloadButton: HTMLElement | null | undefined;
  saveGamPngButton: HTMLElement | null | undefined;
  saveGamFrameButton: HTMLElement | null | undefined;
  saveGamColumnsInput: HTMLElement | null | undefined;
  saveGamRowsInput: HTMLElement | null | undefined;

  constructor(piskelController: PublicPiskelController) {
    super();
    this.piskelController = piskelController;
  }

  /**
   * @public
   */
  init(): void {
    this.saveForm = Dom.getElement<HTMLFormElement>(".save-form");
    this.insertSavePartials_();

    this.piskelName = Dom.getElement<HTMLElement>(".piskel-name");
    this.descriptionInput =
      Dom.getElement<HTMLInputElement>("#save-description");
    this.nameInput = Dom.getElement<HTMLInputElement>("#save-name");
    this.updateDescriptorInputs_();

    this.saveLocalStorageButton = document.querySelector<HTMLElement>(
      "#save-localstorage-button"
    );
    this.saveDesktopButton = document.querySelector<HTMLElement>(
      "#save-desktop-button"
    );
    this.saveDesktopAsNewButton = document.querySelector<HTMLElement>(
      "#save-desktop-as-new-button"
    );
    this.saveFileDownloadButton = document.querySelector<HTMLElement>(
      "#save-file-download-button"
    );
    this.saveGamPngButton = document.querySelector<HTMLElement>(
      "#save-gam-png-button"
    );
    this.saveGamFrameButton = document.querySelector<HTMLElement>(
      "#save-gam-frame-button"
    );
    this.saveGamColumnsInput = document.querySelector<HTMLElement>(
      "#save-gam-columns"
    );
    this.saveGamRowsInput = document.querySelector<HTMLElement>(
      "#save-gam-rows"
    );
    this.initGamLayout_();

    this.safeAddEventListener_(
      this.saveLocalStorageButton,
      "click",
      this.saveToIndexedDb_
    );
    this.safeAddEventListener_(
      this.saveDesktopButton,
      "click",
      this.saveToDesktop_
    );
    this.safeAddEventListener_(
      this.saveDesktopAsNewButton,
      "click",
      this.saveToDesktopAsNew_
    );
    this.safeAddEventListener_(
      this.saveFileDownloadButton,
      "click",
      this.saveToFileDownload_
    );
    this.safeAddEventListener_(
      this.saveGamPngButton,
      "click",
      this.saveFinalPng_
    );
    this.safeAddEventListener_(
      this.saveGamFrameButton,
      "click",
      this.saveCurrentFrame_
    );
    this.safeAddEventListener_(
      this.saveGamColumnsInput,
      "input",
      this.onGamColumnsInput_
    );

    this.addEventListener(this.saveForm, "submit", this.onSaveFormSubmit_);

    if (assertInitialized(app.storageService, "storageService").isSaving()) {
      this.disableSaveButtons_();
    }

    $.subscribe(
      Events.BEFORE_SAVING_PISKEL,
      this.disableSaveButtons_.bind(this)
    );
    $.subscribe(Events.AFTER_SAVING_PISKEL, this.enableSaveButtons_.bind(this));
  }

  insertSavePartials_(): void {
    this.getPartials_().forEach((partial) => {
      assertInitialized(this.saveForm, "saveForm").insertAdjacentHTML(
        "beforeend",
        Template.get(partial)
      );
    });
  }

  getPartials_(): string[] {
    if (Environment.detectNodeWebkit()) {
      return [PARTIALS.DESKTOP, PARTIALS.LOCALSTORAGE];
    }

    return [PARTIALS.FILEDOWNLOAD, PARTIALS.LOCALSTORAGE];
  }

  updateDescriptorInputs_(): void {
    const descriptor = this.piskelController.getPiskel().getDescriptor();
    assertInitialized(this.descriptionInput, "descriptionInput").value =
      descriptor.description;
    assertInitialized(this.nameInput, "nameInput").value = descriptor.name;
  }

  onSaveFormSubmit_(evt: Event): void {
    evt.preventDefault();
    evt.stopPropagation();

    // GAM integration: the save dialog's primary action saves the source
    // into the host when the editor is embedded (gam-bridge.ts)
    if (saveToGam(this.piskelController.getPiskel())) {
      return;
    }
    this.saveToIndexedDb_();
  }

  saveToFileDownload_(): void {
    this.saveTo_("saveToFileDownload", false);
  }

  saveFinalPng_(): void {
    const input = this.saveGamColumnsInput as HTMLInputElement | null;
    const columns = input ? parseInt(input.value, 10) : NaN;
    if (saveFinalPng(isNaN(columns) ? undefined : columns)) {
      return;
    }
    this.noHostPng_();
  }

  saveCurrentFrame_(): void {
    if (saveCurrentFramePng()) {
      return;
    }
    this.noHostPng_();
  }

  noHostPng_(): void {
    // not hosted: there is no GAM asset to save to, the export panel is the
    // native way to get a PNG
    $.publish(Events.SHOW_NOTIFICATION, [
      { content: "Use the export panel to download a PNG.", hideDelay: 4000 }
    ]);
  }

  /* The spritesheet layout is one shared value (gam-bridge.ts): the export
   * panel and this save menu edit the same number. */
  initGamLayout_(): void {
    const frames = this.piskelController.getFrameCount();
    const layout = document.querySelector<HTMLElement>("#save-gam-layout");
    if (layout && frames === 1) {
      layout.style.display = "none";
      return;
    }
    const input = this.saveGamColumnsInput as HTMLInputElement | null;
    if (input) {
      input.setAttribute("max", String(frames));
      input.value = String(
        getSheetColumns() ??
          bestFitColumns(frames, this.piskelController.getWidth(),
                         this.piskelController.getHeight())
      );
    }
    this.updateGamRows_();
  }

  onGamColumnsInput_(): void {
    const input = this.saveGamColumnsInput as HTMLInputElement | null;
    if (!input) {
      return;
    }
    const frames = this.piskelController.getFrameCount();
    let columns = parseInt(input.value, 10);
    if (isNaN(columns)) {
      return;
    }
    columns = Math.min(Math.max(columns, 1), frames);
    input.value = String(columns);
    setSheetColumns(columns);
    this.updateGamRows_();
  }

  updateGamRows_(): void {
    const input = this.saveGamColumnsInput as HTMLInputElement | null;
    const rows = this.saveGamRowsInput as HTMLInputElement | null;
    if (!input || !rows) {
      return;
    }
    const frames = this.piskelController.getFrameCount();
    const columns = parseInt(input.value || "1", 10) || 1;
    rows.value = String(Math.ceil(frames / columns));
  }

  saveToIndexedDb_(): void {
    this.saveTo_("saveToIndexedDb", false);
  }

  saveToDesktop_(): void {
    this.saveTo_("saveToDesktop", false);
  }

  saveToDesktopAsNew_(): void {
    this.saveTo_("saveToDesktop", true);
  }

  saveTo_(
    methodName: "saveToFileDownload" | "saveToIndexedDb" | "saveToDesktop",
    saveAsNew: boolean
  ): void {
    const piskel = this.piskelController.getPiskel();
    piskel.setDescriptor(this.getDescriptor_());
    const storageService = assertInitialized(
      app.storageService,
      "storageService"
    );
    const saving =
      methodName === "saveToDesktop"
        ? storageService.saveToDesktop(piskel, !!saveAsNew)
        : storageService[methodName](piskel);
    saving.then(this.onSaveSuccess_);
  }

  getDescriptor_(): Descriptor {
    const name = assertInitialized(this.nameInput, "nameInput").value;
    const description = assertInitialized(
      this.descriptionInput,
      "descriptionInput"
    ).value;
    return new Descriptor(name, description);
  }

  onSaveSuccess_(): void {
    $.publish(Events.CLOSE_SETTINGS_DRAWER);
  }

  disableSaveButtons_(): void {
    this.setDisabled_(this.saveLocalStorageButton, true);
    this.setDisabled_(this.saveDesktopButton, true);
    this.setDisabled_(this.saveDesktopAsNewButton, true);
    this.setDisabled_(this.saveFileDownloadButton, true);
  }

  enableSaveButtons_(): void {
    this.setDisabled_(this.saveLocalStorageButton, false);
    this.setDisabled_(this.saveDesktopButton, false);
    this.setDisabled_(this.saveDesktopAsNewButton, false);
    this.setDisabled_(this.saveFileDownloadButton, false);
  }

  setDisabled_(
    element: HTMLElement | null | undefined,
    isDisabled: boolean
  ): void {
    if (!element) {
      return;
    }

    if (isDisabled) {
      element.setAttribute("disabled", "disabled");
    } else {
      element.removeAttribute("disabled");
    }
  }

  safeAddEventListener_(
    element: HTMLElement | null | undefined,
    type: string,
    callback: ListenerCallback
  ): void {
    if (element) {
      this.addEventListener(element, type, callback);
    }
  }
}
