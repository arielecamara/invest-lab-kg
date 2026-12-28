"""Safe runner for the Phase 6A walk-forward lab engine (Phase 6B).

`run_walk_forward` evaluates its independent (asset, target) jobs in worker processes started
with the `fork` start method. Forking from a multithreaded process is unsafe: the stdio MCP
server (and a threaded ASGI server) run tool calls in worker threads, and a forked child can
inherit a lock held by another thread and block forever.

To keep the fast parallel evaluation without that risk, the engine runs in-process only when
the calling process has a single thread. Otherwise it runs in a fresh Python subprocess (whose
main thread is single-threaded, so forking there is safe) that opens the same SQLite database
read-only and prints the JSON result. The subprocess never touches stdin or the MCP stdout
protocol stream.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from typing import Any

from invest_edu_kg.config import Settings

_CHILD_CODE = (
    "import json, sys\n"
    "from invest_edu_kg.config import load_settings\n"
    "from invest_edu_kg.walk_forward import run_walk_forward\n"
    "settings = load_settings()\n"
    "result = run_walk_forward(settings, asset=sys.argv[1], sqlite_path=sys.argv[2])\n"
    "json.dump(result, sys.stdout)\n"
)

SUBPROCESS_TIMEOUT_S = 600

# Single-threaded numeric libraries inside the engine's forked workers. Without these limits,
# OpenMP/BLAS start one thread per core in every worker process, and the resulting contention
# stretched a cold ALL run from about 2 s to about 90 s.
THREAD_LIMIT_ENV = {
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
    "VECLIB_MAXIMUM_THREADS": "1",
}


def run_walk_forward_safely(settings: Settings, asset: str = "ALL") -> dict[str, Any]:
    """Run the walk-forward lab engine without forking from a multithreaded process."""
    if threading.active_count() <= 1:
        from invest_edu_kg import walk_forward

        try:
            # threadpool_limits only affects libraries that are already loaded, and scikit-learn
            # (OpenMP) is imported lazily inside the engine, so load it before applying the limit.
            import sklearn  # noqa: F401
            from threadpoolctl import threadpool_limits
        except ImportError:  # pragma: no cover - threadpoolctl ships with scikit-learn
            return walk_forward.run_walk_forward(settings, asset=asset)
        # Same protection for the in-process path: libraries are already loaded here, so the
        # limit is applied at runtime instead of through environment variables.
        with threadpool_limits(limits=1):
            return walk_forward.run_walk_forward(settings, asset=asset)
    return _run_in_subprocess(settings, asset)


def _run_in_subprocess(settings: Settings, asset: str) -> dict[str, Any]:
    env = dict(os.environ)
    env["INVEST_EDU_KG_DB_PATH"] = str(settings.sqlite_path)
    env["INVEST_EDU_KG_DATA_DIR"] = str(settings.data_dir)
    env["INVEST_EDU_KG_GRAPH_PATH"] = str(settings.graph_path)
    # Keep the child away from the paper portfolio database entirely.
    env.pop("INVEST_EDU_KG_PAPER_DB_PATH", None)
    env.update(THREAD_LIMIT_ENV)
    proc = subprocess.run(
        [sys.executable, "-c", _CHILD_CODE, asset, str(settings.sqlite_path)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=env,
        cwd=str(settings.project_root),
        timeout=SUBPROCESS_TIMEOUT_S,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Walk-forward subprocess failed with exit code {proc.returncode}.")
    return json.loads(proc.stdout)
