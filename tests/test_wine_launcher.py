"""Unit tests for the Wine Virtual Desktop launcher."""

from __future__ import annotations

import pathlib

import pytest

from ewb_mcp import wine_launcher
from ewb_mcp.wine_launcher import (
    WineConfig,
    _build_prefix_reg,
    build_launch_command,
    linux_to_wine_path,
    run_doctor,
)


def test_prefix_registry_contains_virtual_desktop_and_font() -> None:
    cfg = WineConfig(resolution="1440x900", win_version="win98")
    reg = _build_prefix_reg(cfg)
    assert '"Version"="win98"' in reg
    assert '"Desktop"="EWB512"' in reg
    assert '"EWB512"="1440x900"' in reg
    assert '"Electronics Workbench Font"="EWBFNT.FON"' in reg


def test_build_launch_command_visible(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wine_launcher, "is_windows", lambda: False)
    ewb_dir = tmp_path / "EWB512"
    ewb_dir.mkdir()
    (ewb_dir / "WEWB32.EXE").write_bytes(b"MZ")
    circuit = tmp_path / "sample.ewb"
    circuit.write_bytes(b"test")

    cfg = WineConfig(ewb_dir=ewb_dir, wineprefix=tmp_path / "pfx", resolution="1280x960")
    cmd = build_launch_command(cfg, circuit_path=circuit, mode="visible")
    assert "explorer" in cmd
    assert "/desktop=EWB512,1280x960" in cmd
    assert cmd[-2].endswith("WEWB32.EXE")
    assert cmd[-1].endswith("sample.ewb")


def test_linux_to_wine_path_fallback(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda _name: None)
    cfg = WineConfig(wineprefix=tmp_path / "nonexistent_prefix")
    win_path = linux_to_wine_path(tmp_path / "foo" / "bar.ewb", cfg)
    assert win_path.startswith("Z:")
    assert win_path.endswith("\\foo\\bar.ewb")


def test_doctor_returns_structured_checks(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wine_launcher, "is_windows", lambda: False)
    cfg = WineConfig(ewb_dir=tmp_path / "missing", wineprefix=tmp_path / "pfx")
    report = run_doctor(cfg)
    assert "checks" in report
    names = [c["name"] for c in report["checks"]]  # type: ignore[index]
    assert "wine" in names
    assert "EWB512 WEWB32.EXE" in names
    assert "Dedicated Wine prefix" in names


def test_headless_raises_helpful_error_without_xvfb(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wine_launcher, "is_windows", lambda: False)
    cfg = WineConfig(ewb_dir=tmp_path, wineprefix=tmp_path / "pfx")
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/wine" if name == "wine" else None)
    with pytest.raises(RuntimeError, match="xorg-server-xvfb"):
        build_launch_command(cfg, mode="headless")
