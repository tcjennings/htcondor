"""Fixtures for testing against an ``htcondor/mini`` container, as a pytest plugin.

Installing the package registers :mod:`.plugin` as a pytest plugin; the fixtures
are documented there. This module only exports the pool API, so importing it
(e.g. for type annotations in a conftest) doesn't register any fixtures or hooks.
"""

from ._pool import (
    DEFAULT_IMAGE,
    DEFAULT_USER,
    AuthzLevel,
    MiniPool,
    MiniPoolError,
    mini_pool,
    reload_htcondor_config,
)

__all__ = [
    "DEFAULT_IMAGE",
    "DEFAULT_USER",
    "AuthzLevel",
    "MiniPool",
    "MiniPoolError",
    "mini_pool",
    "reload_htcondor_config",
]
