"""Operators: import an asset's image, save renders/.blend back, rename.

Every operator reports GAM failures into the shared cache so the panel can
show the last error, and takes the advisory checkout on import.
"""
import os
import tempfile

import bpy
from bpy.props import EnumProperty
from bpy.types import Operator

from . import props
from .gam_client import GamError

WORKDIR = tempfile.mkdtemp(prefix="gam-blender-")


def _temp_path(name, suffix):
    safe = "".join(c for c in name if c.isalnum() or c in " -_").strip() or "asset"
    fd, path = tempfile.mkstemp(prefix=safe + "-", suffix=suffix, dir=WORKDIR)
    os.close(fd)
    return path


def _write(path, data):
    with open(path, "wb") as fh:
        fh.write(data)


def _fail(op, exc):
    props.CACHE["error"] = str(exc)
    op.report({'ERROR'}, str(exc))
    return {'CANCELLED'}


def _checkout(context, asset_id):
    try:
        props.client_for(context).checkout(asset_id)
    except GamError:
        pass  # advisory: someone else holds it, editing anyway


def _add_plane(img):
    """A textured plane sized to the image aspect ratio."""
    bpy.ops.mesh.primitive_plane_add(size=1)
    obj = bpy.context.active_object
    obj.name = f"GAM {img.name}"
    w, h = img.size
    if w and h:
        scale = w / max(w, h)
        obj.scale = (scale, scale * h / w, 1)
    mat = bpy.data.materials.new(f"GAM {img.name}")
    mat.use_nodes = True
    tex = mat.node_tree.nodes.new("ShaderNodeTexImage")
    tex.image = img
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf is not None:
        links = mat.node_tree.links
        links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
        if "Alpha" in bsdf.inputs:
            links.new(tex.outputs["Alpha"], bsdf.inputs["Alpha"])
    try:
        mat.blend_method = 'BLEND'  # EEVEE legacy; EEVEE Next ignores it
    except AttributeError:
        pass
    obj.data.materials.append(mat)
    return obj


class GAM_OT_refresh(Operator):
    bl_idname = "gam.refresh"
    bl_label = "Refresh"
    bl_description = "Re-read tabs, subtabs and assets from the GAM server"

    def execute(self, context):
        props.invalidate()
        return {'FINISHED'}


class GAM_OT_import(Operator):
    bl_idname = "gam.import_asset"
    bl_label = "Import from GAM"
    bl_description = "Download an image of the picked asset"
    bl_options = {'REGISTER', 'UNDO'}

    role: EnumProperty(
        name="Role",
        items=[("final", "Game art", "The asset's game art image"),
               ("reference", "Reference", "One of the asset's reference images")],
        default="final")

    def execute(self, context):
        try:
            asset = props.selected_asset(context)
            client = props.client_for(context)
            rows = client.files(asset["id"])
            row = next((f for f in rows if f.get("role") == self.role), None)
            if row is None:
                raise GamError(f"this asset has no {self.role} file")
            data = client.file_raw(row["id"])
            ext = os.path.splitext(row.get("path") or "")[1] or ".png"
            path = _temp_path(asset["name"], ext)
            _write(path, data)
            img = bpy.data.images.load(path, check_existing=True)
            _checkout(context, asset["id"])
            if context.scene.gam.as_plane:
                _add_plane(img)
            props.CACHE["error"] = ""
            self.report({'INFO'}, f"imported {asset['name']} ({self.role})")
            return {'FINISHED'}
        except (GamError, OSError) as exc:
            return _fail(self, exc)


class GAM_OT_save_render(Operator):
    bl_idname = "gam.save_render"
    bl_label = "Save render as game art"
    bl_description = ("Render the current frame and upload it as the asset's "
                      "game art, with the .blend as its document")
    bl_options = {'REGISTER'}

    def execute(self, context):
        try:
            asset = props.selected_asset(context)
            client = props.client_for(context)
            scene = context.scene
            png_path = _temp_path(asset["name"], ".png")
            scene.render.filepath = png_path
            scene.render.image_settings.file_format = 'PNG'
            bpy.ops.render.render(write_still=True)
            if not os.path.exists(png_path):
                raise GamError("the render produced no image (is there a camera?)")
            with open(png_path, "rb") as fh:
                png = fh.read()
            blend_path = _temp_path(asset["name"], ".blend")
            bpy.ops.wm.save_as_mainfile(filepath=blend_path, copy=True,
                                       check_existing=False)
            with open(blend_path, "rb") as fh:
                blend = fh.read()
            client.publish_final(asset["id"], png, source=blend,
                                 filename=f"{asset['name']}.png",
                                 source_name=f"{asset['name']}.blend")
            props.CACHE["error"] = ""
            self.report({'INFO'}, f"saved {asset['name']} to GAM")
            return {'FINISHED'}
        except (GamError, OSError, RuntimeError) as exc:
            return _fail(self, exc)


class GAM_OT_save_source(Operator):
    bl_idname = "gam.save_source"
    bl_label = "Save .blend as document"
    bl_description = "Upload the current .blend as the asset's editable document"
    bl_options = {'REGISTER'}

    def execute(self, context):
        try:
            asset = props.selected_asset(context)
            client = props.client_for(context)
            blend_path = _temp_path(asset["name"], ".blend")
            bpy.ops.wm.save_as_mainfile(filepath=blend_path, copy=True,
                                       check_existing=False)
            with open(blend_path, "rb") as fh:
                client.put_source(asset["id"], fh.read())
            props.CACHE["error"] = ""
            self.report({'INFO'}, f"saved the .blend document of {asset['name']}")
            return {'FINISHED'}
        except (GamError, OSError, RuntimeError) as exc:
            return _fail(self, exc)


class GAM_OT_rename(Operator):
    bl_idname = "gam.rename"
    bl_label = "Rename asset"
    bl_description = "Rename the picked asset in GAM (its files move with it)"

    def execute(self, context):
        try:
            asset = props.selected_asset(context)
            name = context.scene.gam.new_name.strip()
            if not name:
                raise GamError("type the new name first")
            props.client_for(context).rename_asset(asset["id"], name)
            props.invalidate()
            self.report({'INFO'}, f"renamed to {name}")
            return {'FINISHED'}
        except (GamError, OSError) as exc:
            return _fail(self, exc)


class GAM_OT_release(Operator):
    bl_idname = "gam.release"
    bl_label = "Release checkout"
    bl_description = "Free the advisory edit lock on the picked asset"

    def execute(self, context):
        try:
            asset = props.selected_asset(context)
            props.client_for(context).release(asset["id"])
            self.report({'INFO'}, f"released {asset['name']}")
            return {'FINISHED'}
        except (GamError, OSError) as exc:
            return _fail(self, exc)


CLASSES = (GAM_OT_refresh, GAM_OT_import, GAM_OT_save_render,
           GAM_OT_save_source, GAM_OT_rename, GAM_OT_release)
