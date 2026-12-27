"""Tests for the fake-binary test helpers."""

import shutil
import subprocess

from fakebin import make_shim, read_shim_log


def test_shim_logs_argv_and_exit_code(tmp_path):
    shim = make_shim(tmp_path, "mytool", exit_code=3, stdout="hello\n", stderr="oops\n")

    result = subprocess.run([str(shim), "arg1", "--flag"], capture_output=True, text=True)

    assert result.returncode == 3
    assert result.stdout.strip() == "hello"
    assert "oops" in result.stderr
    assert read_shim_log(tmp_path, "mytool") == [["arg1", "--flag"]]


def test_shim_dir_is_first_on_path(make_shim):
    make_shim("rsync")
    assert shutil.which("rsync") is not None
    assert "shims" in shutil.which("rsync")


def test_shim_script_body_can_create_files(tmp_path):
    shim = make_shim(
        tmp_path,
        "writer",
        script_body='echo generated > "$(dirname "$0")/generated.txt"',
    )
    subprocess.run([str(shim)], check=True)
    assert (tmp_path / "generated.txt").read_text().strip() == "generated"
