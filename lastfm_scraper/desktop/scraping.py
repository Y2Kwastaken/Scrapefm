"""The scraping settings the desktop app can override (its "Scraping settings…" dialog); Qt-free.

The app keeps its overrides in QSettings (group ``scraping``, keys = ``Settings`` field names, values
in ``Settings`` units: seconds), never in ``.env``. Effective value = the app's override if set, else
the ``.env`` / built-in value. They apply to runs started or resumed in the app; the CLI and
``serve`` read ``.env`` only. The CAPTCHA cooldown is different: its end is computed from the
recorded CAPTCHA time each time it is read, so a new cooldown length applies at once.

Shown values are in each field's unit (the cooldown in hours); :func:`validate` checks them.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass

from lastfm_scraper.config import Settings

log = logging.getLogger(__name__)

GROUP = "scraping"          # the QSettings group


@dataclass(frozen=True)
class Field:
    key: str            # the Settings field (and QSettings key)
    label: str
    unit: str           # shown after the input
    low: float          # bounds, in the shown unit
    high: float
    help: str
    scale: float = 1    # Settings value = shown value * scale
    integer: bool = False
    advanced: bool = False
    polite: bool = False    # lower than the built-in default = faster than the default: warn

    def to_settings(self, shown: float) -> float | int:
        return int(shown) if self.integer else round(shown * self.scale, 6)

    def to_shown(self, value: float) -> float:
        return value / self.scale


FIELDS: tuple[Field, ...] = (
    Field("min_delay", "Delay between pages: min", "s", 1, 300,
          "Each page waits a random time between min and max.", polite=True),
    Field("max_delay", "Delay between pages: max", "s", 1, 300, "", polite=True),
    Field("captcha_cooldown", "CAPTCHA cooldown", "h", 0, 24,
          "No browser starts this long after a CAPTCHA. 0 = no cooldown.", scale=3600, polite=True),
    Field("fetch_retries", "Retries after a page error", "", 0, 10,
          "Crashes and network errors only; a CAPTCHA or block always pauses.", integer=True),
    Field("fetch_retry_backoff", "Retry backoff", "s × attempt", 0, 600, "Wait before each retry."),
    Field("unavailable_backoff", "503 backoff", "s × attempt", 0, 600,
          "Wait before reloading a \"service unavailable\" page."),
    Field("challenge_timeout", "Challenge timeout", "s", 5, 300,
          "How long to wait for the site's browser check to clear.", advanced=True),
    Field("challenge_retries", "Challenge retries", "", 0, 10,
          "Reloads, then browser restarts, before the run pauses.", integer=True, advanced=True),
)
BY_KEY = {f.key: f for f in FIELDS}
KEYS = tuple(BY_KEY)

WARNING = "Faster than the default raises the chance of a CAPTCHA or a block; each CAPTCHA costs a cooldown."


@dataclass(frozen=True)
class Verdict:
    values: dict        # valid fields, in Settings units
    errors: dict        # key -> message, in field order
    warning: bool       # a delay or the cooldown is shorter than the built-in default

    @property
    def valid(self) -> bool:
        return not self.errors


def builtin_default(key: str) -> float | int:
    """The value in ``config.py`` (never changed by the app)."""
    return Settings.model_fields[key].default


def fmt(shown: float) -> str:
    """A shown value as typed: 15, 0.5, 1.25."""
    text = f"{shown:.4f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def shown_values(settings: Settings) -> dict[str, str]:
    """Every field of ``settings`` in its shown unit, as text."""
    return {f.key: fmt(f.to_shown(getattr(settings, f.key))) for f in FIELDS}


def _with_unit(f: Field, value: float | int) -> str:
    text = fmt(f.to_shown(value))
    return f"{text} {f.unit.split()[0]}" if f.unit else text


def describe(base: Settings) -> dict[str, dict]:
    """Per field, for the dialog: label, unit, bounds and a hint ("default 15 s", plus the ``.env``
    value when it differs, and the help line)."""
    out = {}
    for f in FIELDS:
        default, env = builtin_default(f.key), getattr(base, f.key)
        hint = f"default {_with_unit(f, default)}"
        if env != default:
            hint += f" (.env: {_with_unit(f, env)})"
        out[f.key] = {"label": f.label, "unit": f.unit, "low": f.low, "high": f.high, "integer": f.integer,
                      "advanced": f.advanced, "hint": f"{hint}. {f.help}" if f.help else hint}
    # The two delays share one row and one hint: "default 15–30 s".
    lo, hi = builtin_default("min_delay"), builtin_default("max_delay")
    hint = f"default {fmt(lo)}–{fmt(hi)} s"
    if (base.min_delay, base.max_delay) != (lo, hi):
        hint += f" (.env: {fmt(base.min_delay)}–{fmt(base.max_delay)} s)"
    out["min_delay"]["hint"] = out["max_delay"]["hint"] = f"{hint}. {BY_KEY['min_delay'].help}"
    return out


def validate(shown: Mapping[str, object]) -> Verdict:
    """Check the dialog's values (text or numbers in each field's shown unit), every field required."""
    values, errors, warning = {}, {}, False
    for f in FIELDS:
        raw = shown.get(f.key)
        text = "" if raw is None else str(raw).strip().replace(",", ".")
        try:
            number = float(text)
        except ValueError:
            errors[f.key] = f"{f.label}: enter a number" if text else f"{f.label}: required"
            continue
        if not math.isfinite(number):
            errors[f.key] = f"{f.label}: enter a number"
        elif f.integer and number != int(number):
            errors[f.key] = f"{f.label}: enter a whole number"
        elif not f.low <= number <= f.high:
            errors[f.key] = f"{f.label}: {fmt(f.low)}–{fmt(f.high)}{' ' + f.unit.split()[0] if f.unit else ''}"
        else:
            values[f.key] = f.to_settings(number)
            warning = warning or (f.polite and values[f.key] < builtin_default(f.key))
    if "min_delay" in values and "max_delay" in values and values["max_delay"] < values["min_delay"]:
        errors["max_delay"] = "Delay between pages: max must be at least the min"
        del values["max_delay"]
    return Verdict(values, {k: errors[k] for k in KEYS if k in errors}, warning)


def overrides_for(values: Mapping[str, float | int], base: Settings) -> dict:
    """What the app stores: the values that differ from ``base`` (``.env`` / built-in)."""
    return {k: v for k, v in values.items() if k in BY_KEY and v != getattr(base, k)}


def sanitize(raw: Mapping[str, object], base: Settings) -> dict:
    """Stored overrides (QSettings gives strings) as typed ``Settings`` values; unknown keys and
    values out of bounds are dropped, so are both delays if min would end up above max."""
    out = {}
    for key, value in raw.items():
        f = BY_KEY.get(key)
        if f is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = math.nan
        ok = math.isfinite(number) and f.low * f.scale <= number <= f.high * f.scale
        if ok and f.integer:
            ok = number == int(number)
        if not ok:
            log.warning("ignoring the stored scraping setting %s=%r (not %s–%s)", key, value,
                        f.low * f.scale, f.high * f.scale)
            continue
        out[key] = int(number) if f.integer else number
    if out.get("min_delay", base.min_delay) > out.get("max_delay", base.max_delay):
        log.warning("ignoring the stored delays: min %s is above max %s",
                    out.get("min_delay", base.min_delay), out.get("max_delay", base.max_delay))
        out.pop("min_delay", None)
        out.pop("max_delay", None)
    return out


def effective(base: Settings, overrides: Mapping[str, object] | None) -> Settings:
    """``base`` with the app's overrides applied (``base`` itself when there are none)."""
    clean = sanitize(overrides or {}, base)
    return base.model_copy(update=clean) if clean else base
