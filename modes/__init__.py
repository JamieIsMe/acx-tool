"""Mode registry.

To add a new mode: create a file in this folder, subclass Mode, decorate it with
@register, and give it a `name`, `description` and a `run(self, ctx)` method.
It shows up as a tab in the app automatically.

Optional:
  order        - tab position (lower = further left)
  option_kind  - None, "text" (a text box) or "routes" (dropdown of recorded routes);
                 whatever is entered/picked arrives in run() as ctx.option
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
    option_kind = None  # None | "text" | "routes"
    option_label = ""

    def info(self, config):
        return ""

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

# Inside a packaged .exe the folder scan above can come up empty, so import the built-in modes directly.
for _name in ("raid", "afk", "record_route"):
    try:
        importlib.import_module(f"{__name__}.{_name}")
    except ImportError:
        pass
