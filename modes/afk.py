"""Variable-rate auto-clicker mode."""

import math
import time

from . import Mode, register

MIN_INTERVAL_MS = 50
DEFAULT_RATE_UNIT = "cps"
DEFAULT_RATE_VALUE = 1


def _rate_interval_ms(value, unit):
    try:
        value = float(value)
    except (OverflowError, TypeError, ValueError):
        raise ValueError("click rate must be a number") from None
    if not math.isfinite(value) or value <= 0:
        raise ValueError("click rate must be a positive number")

    if unit == "cps":
        interval_ms = 1000 / value
    elif unit == "ms":
        interval_ms = value
    else:
        raise ValueError("click rate unit must be 'cps' or 'ms'")
    if not math.isfinite(interval_ms):
        raise ValueError("click rate interval is too large")
    return interval_ms


def normalize_click_rate(value, unit):
    """Clamp valid rates to the 50 ms minimum and return a value in the selected unit."""
    interval_ms = max(MIN_INTERVAL_MS, _rate_interval_ms(value, unit))
    return interval_ms if unit == "ms" else 1000 / interval_ms


def click_interval_seconds(settings):
    """Return the requested click interval, enforcing the 50 ms minimum."""
    value = settings.get("rate_value", DEFAULT_RATE_VALUE)
    unit = settings.get("rate_unit", DEFAULT_RATE_UNIT)
    interval_ms = max(MIN_INTERVAL_MS, _rate_interval_ms(value, unit))
    return interval_ms / 1000


def _sleep_interval(ctx, seconds):
    sleep = getattr(ctx, "pause_aware_sleep", None)
    if sleep:
        return sleep(seconds, "next click", "Auto-clicker", exact=True)
    deadline = time.monotonic() + seconds
    while not ctx.stopped:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        if not ctx.sleep(min(remaining, 0.1), exact=True):
            return False
    return False


def _pause_at_safe_point(ctx):
    pause = getattr(ctx, "pause_at_safe_point", None)
    return pause("next click", "Auto-clicker") if pause else not ctx.stopped


def _fixed_position(settings):
    position = settings.get("location")
    if not isinstance(position, (list, tuple)) or len(position) != 2:
        return None
    try:
        coordinates = tuple(float(v) for v in position)
    except (OverflowError, TypeError, ValueError):
        return None
    if any(isinstance(v, bool) for v in position) or not all(math.isfinite(v) for v in coordinates):
        return None
    return round(coordinates[0]), round(coordinates[1])


@register
class AFKMode(Mode):
    name = "Auto-clicker"
    description = "Clicks at a configurable rate, either at the cursor or a picked screen location."
    config_key = "afk"
    order = 3

    def info(self, config):
        settings = config.get("afk", {})
        value = settings.get("rate_value", DEFAULT_RATE_VALUE)
        unit = settings.get("rate_unit", DEFAULT_RATE_UNIT)
        rate = f"{value} click{'s' if value != 1 else ''}/s" if unit == "cps" else f"{value} ms interval"
        target = "fixed location" if settings.get("location_mode") == "fixed" else "mouse cursor"
        return f"{rate} at the {target}; minimum interval 50 ms"

    def run(self, ctx):
        settings = self.settings(ctx)
        try:
            interval = click_interval_seconds(settings)
        except ValueError as exc:
            ctx.log(f"Invalid auto-clicker rate: {exc}")
            return

        target = settings.get("location_mode", "cursor")
        if target not in ("cursor", "fixed"):
            ctx.log(f"Invalid auto-clicker location mode: {target}")
            return
        position = _fixed_position(settings) if target == "fixed" else None
        if target == "fixed" and position is None:
            ctx.log("Pick a valid fixed location before starting the auto-clicker.")
            return

        key = settings.get("extra_key")
        rate = settings.get("rate_value", DEFAULT_RATE_VALUE)
        unit = settings.get("rate_unit", DEFAULT_RATE_UNIT)
        location = f"at {position[0]}, {position[1]}" if position else "at the mouse cursor"
        ctx.log(f"Auto-clicker on: {rate} {'clicks/s' if unit == 'cps' else 'ms between clicks'}, "
                f"{location}.")

        hold_seconds = min(0.01, interval / 2)
        click_count = 0
        while not ctx.stopped:
            if not _pause_at_safe_point(ctx):
                break
            started = time.monotonic()
            if position:
                ctx.click(position[0], position[1], hold_sec=hold_seconds,
                          roblox_movement=click_count < 2)
            else:
                ctx.click(hold_sec=hold_seconds)
            click_count += 1
            if key:
                ctx.press(key)
            remaining = interval - (time.monotonic() - started)
            if not _sleep_interval(ctx, max(0, remaining)):
                break
