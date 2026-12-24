"""The GAM sidebar panel in the 3D viewport."""
from bpy.types import Panel

from . import props


class GAM_PT_panel(Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "GAM"
    bl_label = "Game Asset Manager"

    def draw(self, context):
        layout = self.layout
        state = context.scene.gam

        col = layout.column(align=True)
        col.prop(state, "tab")
        col.prop(state, "subtab")
        col.prop(state, "asset")
        layout.operator("gam.refresh", text="Refresh", icon='FILE_REFRESH')
        if props.CACHE["error"]:
            layout.label(text=props.CACHE["error"], icon='ERROR')

        box = layout.box()
        box.label(text="Import", icon='IMPORT')
        box.prop(state, "as_plane")
        op = box.operator("gam.import_asset", text="Import game art",
                          icon='IMAGE_DATA')
        op.role = "final"
        op = box.operator("gam.import_asset", text="Import reference",
                          icon='IMAGE_REFERENCE')
        op.role = "reference"

        box = layout.box()
        box.label(text="Save", icon='EXPORT')
        box.operator("gam.save_render", text="Save render as game art",
                     icon='RENDER_STILL')
        box.operator("gam.save_source", text="Save .blend as document",
                     icon='FILE_BLEND')

        box = layout.box()
        box.label(text="Asset", icon='ASSET_MANAGER')
        box.prop(state, "new_name")
        box.operator("gam.rename", text="Rename", icon='OUTLINER_OB_FONT')
        box.operator("gam.release", text="Release checkout", icon='LOCKED')


CLASSES = (GAM_PT_panel,)
