"""Plugin settings.

Resolution order for every key:
    settings.PLUGIN_CONFIGS["vg_care_ai"][key]  ->  environment variable  ->  DEFAULTS[key]

The environment cast is inferred from the *type of the default*, so every default must be
correctly typed (use "" / 0 / False, never None).
"""

from typing import Any

import environ
from django.conf import settings
from django.core.signals import setting_changed
from django.dispatch import receiver

from vg_care_ai.apps import PLUGIN_NAME

env = environ.Env()


class PluginSettings:
    """Access plugin settings as attributes: `plugin_settings.VG_AI_PROVIDER`."""

    def __init__(self, plugin_name: str, defaults: dict) -> None:
        self.plugin_name = plugin_name
        self.defaults = defaults
        self._cached_attrs: set[str] = set()

    def __getattr__(self, attr: str) -> Any:
        if attr not in self.defaults:
            msg = f"Invalid setting: '{attr}'"
            raise AttributeError(msg)

        val = self.defaults[attr]
        try:
            val = self.user_settings[attr]
        except KeyError:
            try:
                val = env(attr, cast=type(val))
            except environ.ImproperlyConfigured:
                pass

        self._cached_attrs.add(attr)
        setattr(self, attr, val)
        return val

    @property
    def user_settings(self) -> dict:
        if not hasattr(self, "_user_settings"):
            self._user_settings = getattr(settings, "PLUGIN_CONFIGS", {}).get(
                self.plugin_name, {}
            )
        return self._user_settings

    def reload(self) -> None:
        for attr in self._cached_attrs:
            delattr(self, attr)
        self._cached_attrs.clear()
        if hasattr(self, "_user_settings"):
            delattr(self, "_user_settings")


# Nothing is required at boot: a missing key or project surfaces as a 503 per request.
DEFAULTS = {
    # "anthropic" or "vertex". Per-request `provider` overrides it.
    "VG_AI_PROVIDER": "anthropic",
    "VG_AI_ANTHROPIC_MODEL": "claude-opus-5-5",
    # Gemini model on Vertex AI. Any model the project can call works.
    "VG_AI_GEMINI_MODEL": "gemini-2.5-pro",
    # Vertex is unconfigured until a GCP project is set (auth is GCP ADC).
    "VG_AI_GCP_PROJECT": "",
    "VG_AI_GCP_LOCATION": "global",
    "VG_AI_MAX_PDF_MB": 20,
}

plugin_settings = PluginSettings(PLUGIN_NAME, defaults=DEFAULTS)


@receiver(setting_changed)
def reload_plugin_settings(*args, **kwargs) -> None:
    if kwargs["setting"] == "PLUGIN_CONFIGS":
        plugin_settings.reload()
