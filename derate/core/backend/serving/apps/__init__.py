"""Apps that run against /v1: catalog, docker lifecycle, and the manager.

The definitions are data in `derate/apps/` (built-in) and `data_dir()/apps`
(the operator's own); this package reads them and runs them. See README.md.
"""

from .catalog import Catalog, load_catalog
from .errors import AppError
from .manager import AppManager
from .spec import AppSpec, SpecError

__all__ = ["AppError", "AppManager", "AppSpec", "Catalog", "SpecError", "load_catalog"]
