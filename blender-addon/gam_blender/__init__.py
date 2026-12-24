"""GAM (Game Asset Manager) integration for Blender.

A sidebar panel browses a GAM server, imports an asset's image, and saves
renders or the current .blend back. The REST half lives in gam_client.py
(vendored from the Krita plugin, standard library only); everything that
touches bpy lives in props.py / ops.py / ui.py.
"""
import bpy

from . import ops, props, ui

bl_info = {
    "name": "GAM (Game Asset Manager)",
    "author": "Beacon Dark",
    "version": (0, 1, 0),
    "blender": (3, 6, 0),
    "location": "View3D > Sidebar > GAM",
    "description": "Browse a GAM server, import assets, save renders and .blend documents",
    "category": "Import-Export",
}

CLASSES = (*props.CLASSES, *ops.CLASSES, *ui.CLASSES)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.gam = bpy.props.PointerProperty(type=props.GAMState)


def unregister():
    del bpy.types.Scene.gam
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
