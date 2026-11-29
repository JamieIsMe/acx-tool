"""Mode registry.

To add a new mode: create a file in this folder, subclass Mode, decorate it with
@register, and give it a `name`, `description` and a `run(self, ctx)` method.
It shows up as a tab in the app automatically.

Optional:
  order        - tab position (lower = further left)
  option_kind  - None, "text" (a text box), "routes" (dropdown of recorded routes) or
                 "farms" (Mob Farm recordings); whatever is entered/picked arrives in run() as ctx.option
  actions      - optional tuple like ("Play", "Record"): a switch in the tab, arrives as ctx.action
  option_label - label shown next to that box
  info(config) - one extra line of text shown under the description
"""

import importlib
import pkgutil

MODES = {}


class Mode:
    name = "Unnamed"
    description = ""
    config_key = None  # section of config.json this mode reads
    order = 100
    option_kind = None  # None | "text" | "routes" | "farms"
    option_label = ""
    actions = None      # e.g. ("Play", "Record"): shows a switch in the tab; the choice arrives as ctx.action

    def info(self, config):
        return ""

    def settings(self, ctx):
        return ctx.config.get(self.config_key, {}) if self.config_key else {}

    def run(self, ctx):
        raise NotImplementedError


def register(cls):
    MODES[cls.name] = cls
    return cls


# The built-in modes, imported by name so PyInstaller (which reads imports to decide what to
# bundle) includes them in the .exe. Keep these after Mode/register above: the modes import them.
from . import afk, mob_farm, raid, record_route  # noqa: E402,F401

# Any extra mode files dropped into this folder (when running from source).
for _m in pkgutil.iter_modules(__path__):
    if f"{__name__}.{_m.name}" not in __import__("sys").modules:
        importlib.import_module(f"{__name__}.{_m.name}")
