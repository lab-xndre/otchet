"""Minimal test runner for machines where pytest is not installed.

Usage:
    python tests/run_direct.py

It discovers local ``test_*.py`` files, injects a temporary directory for
tests that ask for ``tmp_path``, and reports failures without extra packages.
"""

from __future__ import annotations

import asyncio
import importlib.util
import inspect
import sys
import tempfile
import traceback
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_module(path: Path):
    module_name = f"_direct_{path.stem}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _call_test(test_func) -> None:
    signature = inspect.signature(test_func)
    kwargs = {}
    with tempfile.TemporaryDirectory(prefix="autoreports-test-") as tmp:
        if "tmp_path" in signature.parameters:
            kwargs["tmp_path"] = Path(tmp)
        result = test_func(**kwargs)
        if inspect.isawaitable(result):
            asyncio.run(result)


def main() -> int:
    passed = 0
    failed = 0
    skipped = 0

    for path in sorted(TESTS_DIR.glob("test_*.py")):
        try:
            module = _load_module(path)
        except ModuleNotFoundError as exc:
            skipped += 1
            print(f"SKIP {path.name}: missing dependency {exc.name}")
            continue
        except Exception:
            failed += 1
            print(f"FAIL {path.name}: import failed")
            traceback.print_exc()
            continue

        for name, test_func in sorted(vars(module).items()):
            if not name.startswith("test_") or not callable(test_func):
                continue
            test_id = f"{path.name}::{name}"
            try:
                _call_test(test_func)
            except Exception:
                failed += 1
                print(f"FAIL {test_id}")
                traceback.print_exc()
            else:
                passed += 1
                print(f"PASS {test_id}")

    print(f"\nSummary: {passed} passed, {failed} failed, {skipped} modules skipped")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
