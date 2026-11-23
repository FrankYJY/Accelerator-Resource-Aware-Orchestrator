from __future__ import annotations

import os
from pathlib import Path

import pytest

from orchestrator.processes import (
    ProcessInfo,
    cmdline_scope_match,
    descendants,
    has_module,
    is_python_cmdline,
    process_info,
)


def test_python_and_bash_command_lines() -> None:
    assert is_python_cmdline(("python3", "-m", "orchestrator.run"))
    assert is_python_cmdline(("C:\\Python312\\python.exe", "-m", "orchestrator.run"))
    assert not is_python_cmdline(("bash", "-c", "python -m orchestrator.run"))
    assert not is_python_cmdline(("sh", "-c", "python -m orchestrator.run"))


def test_module_matching_requires_separate_dash_m() -> None:
    assert has_module(("python", "-m", "orchestrator.run"), "orchestrator.run")
    assert not has_module(("python", "-m", "orchestrator.launch"), "orchestrator.run")
    assert not has_module(("python", "orchestrator.run"), "orchestrator.run")


def test_scope_match_ignores_empty_paths(tmp_path: Path) -> None:
    root = tmp_path / "runs"
    assert not cmdline_scope_match(("python", "-m", "orchestrator.run"), root, None)
    assert not cmdline_scope_match(("python", "-m", "orchestrator.run"), root, Path(""))
    assert cmdline_scope_match(
        ("python", "-m", "orchestrator.run", "--root", str(root)), root, None
    )
    assert not cmdline_scope_match(
        ("python", "-m", "orchestrator.run", "--root", str(tmp_path / "unrelated")),
        root,
        None,
    )


def test_descendants_excludes_explicit_self_chain() -> None:
    table = {
        1: ProcessInfo(1, 0, 1, 1, None, ("init",)),
        10: ProcessInfo(10, 1, 10, 2, None, ("core",)),
        11: ProcessInfo(11, 10, 11, 3, None, ("trial",)),
        12: ProcessInfo(12, 11, 12, 4, None, ("stage",)),
        20: ProcessInfo(20, 1, 20, 5, None, ("other",)),
    }
    assert descendants([10], table, {12}) == {11}
    assert descendants([10], table, set()) == {11, 12}


@pytest.mark.skipif(os.name != "posix", reason="/proc starttime is POSIX-only")
def test_process_info_has_starttime_and_pgid() -> None:
    info = process_info(os.getpid())
    assert info is not None
    assert info.starttime is not None
    assert info.starttime > 0
    assert info.pgid is not None
