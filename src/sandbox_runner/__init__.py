"""py-sandbox-runner: run untrusted Python/Bash code in hardened, single-use containers.

Public API (import from the submodules, keeping this file thin):

- ``sandbox_runner.executor.Executor``
- ``sandbox_runner.models.ExecuteRequest`` / ``ExecuteResult``
"""

import logging

__version__ = "0.1.0.dev0"

# Library code never configures logging; the application does (Ch 4 "Logging").
logging.getLogger(__name__).addHandler(logging.NullHandler())
