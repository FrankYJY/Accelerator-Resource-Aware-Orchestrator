"""Resource-aware accelerator orchestrator.

The package is intentionally dependency-light at import time: optional
dependencies (optuna, pynvml, fastapi/uvicorn) are imported by the modules
that need them.
"""

__version__ = "0.1.0"
