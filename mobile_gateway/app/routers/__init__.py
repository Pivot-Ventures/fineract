"""Feature modules of the member gateway.

Drop a module in this package that defines:
  router: fastapi.APIRouter          -- mounted on the app as-is (give routes their full /v1/... path)
  SCHEMA: str (optional)             -- SQLite DDL, CREATE ... IF NOT EXISTS only; run at Store start
  JOBS: list[app.jobs.Job] (optional) -- periodic background jobs (see app/jobs.py)
Modules import shared helpers from app.deps, never from each other's internals.
"""

import importlib
import pkgutil


def _modules():
    for info in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
        if not info.name.startswith("_"):
            yield importlib.import_module(f"{__name__}.{info.name}")


def module_schemas() -> list[str]:
    return [m.SCHEMA for m in _modules() if getattr(m, "SCHEMA", None)]


def module_jobs() -> list:
    return [job for m in _modules() for job in getattr(m, "JOBS", [])]


def mount_all(app) -> None:
    for m in _modules():
        router = getattr(m, "router", None)
        if router is not None:
            app.include_router(router)


# Importing a feature module first (`from app.routers import payments`) would otherwise reach
# app.deps -> app.main -> mount_all() while that module is half-initialised. Loading app.main here,
# after mount_all exists, makes every import order work: main mounts all modules, then returns.
from .. import main as _main  # noqa: E402,F401
