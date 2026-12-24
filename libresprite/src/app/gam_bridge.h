// GAM bridge (GAM fork, see GAM-FORK.md): when the editor runs inside GAM's
// web wrapper, the file dialogs are answered by the host page instead of the
// in-app selector, and a save is handed back to it.
#pragma once

#include <string>

namespace app {
namespace gam {

// True when the host page provided Module.GAM with an open or save path.
bool active();

// The path the host prepared: the downloaded document for open, the target
// for save. Empty means "fall back to the normal dialog".
std::string pick_path(bool save);

// After a successful save to a bridged path, hand the written bytes to the
// host (it uploads them to GAM).
void after_save(const std::string& path);

} // namespace gam
} // namespace app

extern "C" {
// The op dispatcher behind Module.GAM.executeOp (gam_bridge.cpp): the editor
// MCP relay's ops, answered as {"ok":true,"result":...} or
// {"ok":false,"error":"..."}. Exported to JS by emscripten/CMakeLists.txt.
const char* gam_execute_op(const char* op_name, const char* args_json);
}
