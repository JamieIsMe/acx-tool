"""Mode registry.

To add a new mode: create a file in this folder, subclass Mode, decorate it with
@register, and give it a `name`, `description` and a `run(self, ctx)` method.
It shows up in the app automatically.
"""

import importlib
import pkgutil

MODES = {}


class Mode:
    name = "Unnamed"
    description = ""
    config_key = None  # section of config.json this mode reads

    def settings(self, ctx):
        return ctx.config.get(self.config_key, {}) if self.config_key else {}

    def run(self, ctx):
        raise NotImplementedError


def register(cls):
    MODES[cls.name] = cls
    return cls


# Auto-import every module in this package so @register runs.
for _m in pkgutil.iter_modules(__path__):
    importlib.import_module(f"{__name__}.{_m.name}")
