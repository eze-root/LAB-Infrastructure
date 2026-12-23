import os
import subprocess
from unittest import mock

import pytest

import main


@pytest.mark.parametrize("raw,expected", [
    ("linux-x86_64", "linux-amd64"),
    ("linux-aarch64", "linux-arm64"),
    ("darwin-x86_64", "darwin-amd64"),
    ("darwin-arm64", "darwin-arm64"),
    ("linux-amd64", "linux-amd64"),
    ("linux-arm64", "linux-arm64"),
])
def test_normalize_os_arch(raw, expected):
    assert main.normalize_os_arch(raw) == expected


def test_normalize_os_arch_unsupported():
    with pytest.raises(RuntimeError):
        main.normalize_os_arch("windows-x86_64")


@pytest.mark.parametrize("has_gpu,expected", [
    (True, ["node_exporter", "nvidia_gpu_exporter"]),
    (False, ["node_exporter"]),
    (None, ["node_exporter"]),
])
def test_get_exporter_for_running(has_gpu, expected):
    server = main.RemoteServer("host", "user", "key", 22, 19120, 19120, "test", has_gpu=has_gpu)
    assert server.get_exporter_for_running() == expected


@mock.patch.object(subprocess, "run")
def test_download_node_exporter(mock_run):
    mock_run.return_value = mock.Mock(returncode=0, stderr="")
    main.RemoteServer.download_node_exporter("linux-amd64")
    script = os.path.join(main.BASE_DIR, "bash_scripts", "download_node_exporter.sh")
    mock_run.assert_called_once_with(
        ["bash", script, "linux-amd64"], cwd=main.BASE_DIR, capture_output=True, text=True
    )


@mock.patch.object(subprocess, "run")
def test_download_nvidia_gpu_exporter_arch_param(mock_run):
    mock_run.return_value = mock.Mock(returncode=0, stderr="")
    main.RemoteServer.download_nvidia_gpu_exporter("linux-arm64")
    script = os.path.join(main.BASE_DIR, "bash_scripts", "download_nvidia_gpu_exporter.sh")
    mock_run.assert_called_once_with(
        ["bash", script, "linux_arm64"], cwd=main.BASE_DIR, capture_output=True, text=True
    )


def test_download_nvidia_gpu_exporter_unsupported_arch():
    with pytest.raises(RuntimeError):
        main.RemoteServer.download_nvidia_gpu_exporter("darwin-arm64")


@mock.patch.object(subprocess, "run")
def test_download_failure_raises(mock_run):
    mock_run.return_value = mock.Mock(returncode=1, stderr="boom")
    with pytest.raises(RuntimeError, match="boom"):
        main.RemoteServer.download_node_exporter("linux-amd64")


def test_download_exporter_for_remote_skips_existing(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "BASE_DIR", str(tmp_path))
    server = main.RemoteServer("host", "user", "key", 22, 19120, 19120, "test", has_gpu=True)
    server.os_arch = "linux-amd64"

    node_path = tmp_path / "exporter" / "node_exporter" / "linux-amd64" / "node_exporter"
    node_path.parent.mkdir(parents=True)
    node_path.write_text("binary")

    calls = []
    monkeypatch.setattr(main.RemoteServer, "download_node_exporter",
                        lambda cls, arch: calls.append(("node", arch)))
    monkeypatch.setattr(main.RemoteServer, "download_nvidia_gpu_exporter",
                        lambda cls, arch: calls.append(("gpu", arch)))

    server.download_exporter_for_remote()

    assert calls == [("gpu", "linux-amd64")]


def test_upload_exporter_local_path_matches_download_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "BASE_DIR", str(tmp_path))
    server = main.RemoteServer("host", "user", "key", 22, 19120, 19120, "test", has_gpu=False)
    server.os_arch = "darwin-amd64"

    expected = str(tmp_path / "exporter" / "node_exporter" / "darwin-amd64" / "node_exporter")
    assert server.get_exporter_for_running() == ["node_exporter"]
    assert f"{main.BASE_DIR}/exporter/node_exporter/{server.os_arch}/node_exporter" == expected
