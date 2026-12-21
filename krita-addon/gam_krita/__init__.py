"""GAM plugin for Krita: open assets from a GAM server, save sources and
publish game art without losing the version trail."""
from krita import Krita

from .gam_extension import GamExtension

Krita.instance().addExtension(GamExtension(Krita.instance()))
