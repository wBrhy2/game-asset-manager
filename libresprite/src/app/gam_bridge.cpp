// GAM bridge (GAM fork, see GAM-FORK.md).
//
// The host page (frontend/libresprite-edit.html in GAM) owns the network
// session. It writes the asset's document into the Emscripten file system
// before the editor asks to open it, and reads a saved file back out:
//
//   Module.GAM = {
//     openPath: "/gam/in.aseprite",   // prepared by the host
//     savePath: "/gam/out.aseprite",   // where Save As writes
//     saveDone(path, bytes) { ... },   // uploads to GAM
//     executeOp(op, args) { ... }      // the editor MCP relay
//   }
//
// No synchronous wait is needed: both paths exist before the dialog runs.
//
// executeOp is the JS front of gam_execute_op, the op dispatcher at the
// bottom of this file (docs/plans/editor-mcp-plan.md). Ops use the app's own
// commands and document history, so the editor's undo stack covers agent
// edits the same way it covers mouse edits.
#ifdef HAVE_CONFIG_H
#include "config.h"
#endif

#include "app/gam_bridge.h"

#include "app/app.h"
#include "app/commands/command.h"
#include "app/commands/commands.h"
#include "app/commands/params.h"
#include "app/document.h"
#include "app/document_undo.h"
#include "app/modules/gui.h"
#include "app/ui_context.h"
#include "base/base64.h"
#include "base/buffer.h"
#include "base/path.h"
#include "delta/JSON.hpp"
#include "doc/image.h"
#include "doc/primitives.h"
#include "doc/site.h"
#include "doc/sprite.h"
#include "gfx/clip.h"
#include "render/render.h"

#include <cstdint>
#include <fstream>
#include <functional>
#include <iterator>
#include <map>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

#include "png.h"

#ifdef __EMSCRIPTEN__
#include <emscripten.h>
#endif

namespace app {
namespace gam {

#ifdef __EMSCRIPTEN__

EM_JS(bool, gam_bridge_active_js, (), {
  return !!(Module.GAM && (Module.GAM.openPath || Module.GAM.savePath));
});

EM_JS(char*, gam_bridge_path_js, (bool save), {
  const path = save ? Module.GAM.savePath : Module.GAM.openPath;
  return path ? stringToNewUTF8(path) : 0;
});

EM_JS(void, gam_bridge_saved_js, (const char* path, const char* data, int len), {
  if (!Module.GAM || !Module.GAM.saveDone) return;
  Module.GAM.saveDone(UTF8ToString(path), HEAPU8.slice(data, data + len));
});

#endif

bool active() {
#ifdef __EMSCRIPTEN__
  return gam_bridge_active_js();
#else
  return false;
#endif
}

std::string pick_path(bool save) {
#ifdef __EMSCRIPTEN__
  char* raw = gam_bridge_path_js(save);
  if (!raw)
    return {};
  std::string path(raw);
  free(raw);
  return path;
#else
  (void)save;
  return {};
#endif
}

void after_save(const std::string& path) {
#ifdef __EMSCRIPTEN__
  std::ifstream in(path, std::ios::binary);
  if (!in)
    return;
  const std::string data((std::istreambuf_iterator<char>(in)),
                        std::istreambuf_iterator<char>());
  gam_bridge_saved_js(path.c_str(), data.data(), static_cast<int>(data.size()));
#else
  (void)path;
#endif
}

/* ------------------------------------------------------------ op dispatcher
 * One entry per op the relay may send. Every handler returns the JSON value
 * reported as "result", or throws and lets the caller answer with "error".
 */
namespace {

using OpHandler = std::function<JSON::Value(JSON::Value&)>;

app::Document* require_document() {
  app::UIContext* ctx = app::UIContext::instance();
  app::Document* document = ctx ? ctx->activeDocument() : nullptr;
  if (!document || !document->sprite())
    throw std::runtime_error("no document is open");
  return document;
}

/* Run an app command by name. The context silently skips a disabled
 * command, so it is checked first to give the relay a real error. */
void run_command(const char* name, const app::Params& params = app::Params()) {
  app::UIContext* ctx = app::UIContext::instance();
  if (!ctx)
    throw std::runtime_error("the app is not running with a UI");
  app::Command* command = app::CommandsModule::instance()->getCommandByName(name);
  if (!command)
    throw std::runtime_error(std::string("unknown command: ") + name);
  ctx->updateFlags();
  if (!command->isEnabled(ctx))
    throw std::runtime_error(std::string(name) + " is not available now");
  ctx->executeCommand(command, params);
}

JSON::Value status_result() {
  app::Document* document = require_document();
  app::UIContext* ctx = app::UIContext::instance();
  doc::Sprite* sprite = document->sprite();
  doc::Site site = ctx->activeSite();

  JSON::Value status;
  auto& out = status.object();
  out["width"] = double(sprite->width());
  out["height"] = double(sprite->height());
  out["frames"] = double(sprite->totalFrames());
  out["layers"] = double(int(sprite->countLayers()));
  out["frame"] = double(site.frame());
  out["layer"] = double(int(site.layerIndex()));
  return status;
}

std::string read_string_arg(JSON::Value& args, const char* key) {
  if (!args.isObject())
    return {};
  auto& fields = args.object();
  auto it = fields.find(key);
  if (it == fields.end() || !it->second.isString())
    return {};
  return static_cast<const std::string&>(it->second);
}

JSON::Value op_status(JSON::Value&) {
  return status_result();
}

/* Undo runs on the history directly, not through the Undo command: that
 * command sleeps briefly to sync the editor view, and a sleep inside a JS
 * callback would unwind the suspended main loop. Observers repaint the UI. */
void refresh_document(app::Document* document) {
  document->generateMaskBoundaries();
  document->setExtraCel(app::ExtraCelRef(nullptr));
  app::update_screen_for_document(document);
}

JSON::Value op_undo(JSON::Value&) {
  app::Document* document = require_document();
  app::DocumentUndo* history = document->undoHistory();
  const bool changed = history->canUndo();
  if (changed) {
    history->undo();
    refresh_document(document);
  }
  JSON::Value result = status_result();
  result.object()["changed"] = changed;
  return result;
}

JSON::Value op_redo(JSON::Value&) {
  app::Document* document = require_document();
  app::DocumentUndo* history = document->undoHistory();
  const bool changed = history->canRedo();
  if (changed) {
    history->redo();
    refresh_document(document);
  }
  JSON::Value result = status_result();
  result.object()["changed"] = changed;
  return result;
}

JSON::Value op_add_frame(JSON::Value&) {
  require_document();
  app::Params params;
  params.set("content", "empty");
  run_command("NewFrame", params);
  return status_result();
}

JSON::Value op_add_layer(JSON::Value& args) {
  require_document();
  app::Params params;
  const std::string name = read_string_arg(args, "name");
  if (!name.empty())
    params.set("name", name.c_str());
  run_command("NewLayer", params);
  return status_result();
}

/* ------------------------------------------------------------------ PNG out */

void write_png_bytes(png_structp png, png_bytep data, png_size_t size) {
  auto* out = static_cast<std::vector<unsigned char>*>(png_get_io_ptr(png));
  out->insert(out->end(), data, data + size);
}

void flush_png(png_structp) {
}

/* All frames side by side in one row, flattened through the normal
 * renderer (layer visibility and opacity apply). */
std::vector<unsigned char> render_frames_png(doc::Sprite* sprite) {
  const int width = sprite->width();
  const int height = sprite->height();
  const int frames = int(sprite->totalFrames());
  if (int64_t(width) * frames > 16384)
    throw std::runtime_error("too many frames to fit in one PNG sheet");

  std::unique_ptr<doc::Image> sheet(
    doc::Image::create(doc::IMAGE_RGB, width * frames, height));
  doc::clear_image(sheet.get(), 0);

  render::Render render;
  render.setBgType(render::BgType::TRANSPARENT);
  for (int i = 0; i < frames; ++i)
    render.renderSprite(sheet.get(), sprite, frame_t(i),
                        gfx::Clip(i * width, 0, 0, 0, width, height));

  std::vector<unsigned char> png;
  png_structp png_ptr = png_create_write_struct(
    PNG_LIBPNG_VER_STRING, nullptr, nullptr, nullptr);
  if (!png_ptr)
    throw std::runtime_error("could not start the PNG encoder");
  png_infop info_ptr = png_create_info_struct(png_ptr);
  if (!info_ptr) {
    png_destroy_write_struct(&png_ptr, nullptr);
    throw std::runtime_error("could not start the PNG encoder");
  }
  if (setjmp(png_jmpbuf(png_ptr))) {
    png_destroy_write_struct(&png_ptr, &info_ptr);
    throw std::runtime_error("the PNG encoder failed");
  }

  png_set_write_fn(png_ptr, &png, write_png_bytes, flush_png);
  png_set_IHDR(png_ptr, info_ptr, sheet->width(), sheet->height(), 8,
               PNG_COLOR_TYPE_RGBA, PNG_INTERLACE_NONE,
               PNG_COMPRESSION_TYPE_DEFAULT, PNG_FILTER_TYPE_DEFAULT);
  png_write_info(png_ptr, info_ptr);

  std::vector<unsigned char> row(size_t(sheet->width()) * 4);
  for (int y = 0; y < sheet->height(); ++y) {
    for (int x = 0; x < sheet->width(); ++x) {
      const doc::color_t color = sheet->getPixel(x, y);
      unsigned char* pixel = &row[size_t(x) * 4];
      pixel[0] = doc::rgba_getr(color);
      pixel[1] = doc::rgba_getg(color);
      pixel[2] = doc::rgba_getb(color);
      pixel[3] = doc::rgba_geta(color);
    }
    png_write_row(png_ptr, row.data());
  }
  png_write_end(png_ptr, info_ptr);
  png_destroy_write_struct(&png_ptr, &info_ptr);
  return png;
}

JSON::Value op_export_png(JSON::Value&) {
  app::Document* document = require_document();
  doc::Sprite* sprite = document->sprite();

  const std::vector<unsigned char> bytes = render_frames_png(sprite);
  base::buffer input(bytes.begin(), bytes.end());
  std::string encoded;
  base::encode_base64(input, encoded);

  JSON::Value result;
  auto& out = result.object();
  out["mime"] = "image/png";
  out["png"] = encoded;
  out["width"] = double(sprite->width() * int(sprite->totalFrames()));
  out["height"] = double(sprite->height());
  out["frames"] = double(sprite->totalFrames());
  return result;
}

/* Save through Save As at the host's path. The command's own post-save hook
 * (after_save) hands the bytes to the page, and the answer carries them too
 * for the server-side /api/editor/{id}/save route. */
JSON::Value op_save(JSON::Value&) {
  app::Document* document = require_document();
  const std::string path = pick_path(true);
  if (path.empty())
    throw std::runtime_error("the host did not provide a save path");

  app::Params params;
  params.set("filename", path.c_str());
  run_command("SaveFileAs", params);
  if (document->isModified())
    throw std::runtime_error("the editor could not save the document");

  std::ifstream in(path, std::ios::binary);
  if (!in)
    throw std::runtime_error("the saved file is missing: " + path);
  const std::string bytes((std::istreambuf_iterator<char>(in)),
                          std::istreambuf_iterator<char>());
  base::buffer input(bytes.begin(), bytes.end());
  std::string encoded;
  base::encode_base64(input, encoded);

  JSON::Value result;
  auto& out = result.object();
  out["data"] = encoded;
  out["filename"] = base::get_file_name(path);
  out["ext"] = "." + base::get_file_extension(path);
  out["bytes"] = double(bytes.size());
  return result;
}

const std::map<std::string, OpHandler>& op_table() {
  static const std::map<std::string, OpHandler> table{
    {"status", op_status},
    {"undo", op_undo},
    {"redo", op_redo},
    {"add_frame", op_add_frame},
    {"add_layer", op_add_layer},
    {"export_png", op_export_png},
    {"save", op_save},
  };
  return table;
}

} // namespace

/* The wasm export behind Module.GAM.executeOp. The answer lives in a static
 * string, and the JS side copies it before the next call. */
extern "C" const char* gam_execute_op(const char* op_name,
                                     const char* args_json) {
  static std::string answer;
  JSON::Value out;
  auto& fields = out.object();
  try {
    const std::string op = op_name ? op_name : "";
    JSON::Value args;
    if (args_json && *args_json)
      args = JSON::parse(args_json);
    auto it = op_table().find(op);
    if (it == op_table().end())
      throw std::runtime_error("unknown op: " + op);
    fields["ok"] = true;
    fields["result"] = it->second(args);
  }
  catch (const std::exception& e) {
    fields["ok"] = false;
    fields["error"] = e.what();
  }
  catch (...) {
    fields["ok"] = false;
    fields["error"] = "the op failed";
  }
  answer = out.toJSON();
  return answer.c_str();
}

} // namespace gam
} // namespace app
