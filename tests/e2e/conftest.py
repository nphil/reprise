"""The e2e tests' apps: each a real Reprise in a process of its own, with FFmpeg shimmed and no network it needs.

``WEB_AUTH_TOKEN=e2e-test-token`` becomes the app's webhook secret on first start, so ``X-Auth-Token: e2e-test-token``
answers for API calls. The page is what ``npm run build`` left in ``web/dist``.
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Generator
from pathlib import Path

import pytest


def wait_for_port(port: int, timeout: float = 10.0, proc: subprocess.Popen | None = None) -> bool:
    """Wait for a TCP port to become connectable; give up early if ``proc`` has exited."""
    start = time.time()
    while time.time() - start < timeout:
        if proc is not None and proc.poll() is not None:
            return False
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("localhost", port)) == 0:
                return True
        time.sleep(0.1)
    return False


def get_free_port() -> int:
    """Allocate an ephemeral localhost port for isolated E2E runs."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        return int(s.getsockname()[1])


_REPO_ROOT = str(Path(__file__).resolve().parent.parent.parent)


def app_boot_payload(port: int, host: str = "127.0.0.1") -> str:
    """``python -c`` source that boots the app with dotenv disabled.

    ``tests/conftest.py::_isolate_dotenv_from_tests`` neuters ``load_dotenv``
    inside the pytest process, but the e2e app runs in a *subprocess* and so
    escapes it. A developer's untracked repo-root ``.env`` then reaches
    ``config.load_dotenv()`` and injects real PLEX_URL/PLEX_TOKEN: config
    validation starts passing instead of failing, and jobs these tests expect
    to fail fast become 60s retry chains. CI never saw it — runners have no
    ``.env`` — so it presented as "passes in CI, fails locally".

    Patching ``dotenv.load_dotenv`` here rather than relying on cwd is
    deliberate: ``find_dotenv()`` only consults ``os.getcwd()`` because
    ``python -c`` leaves ``__main__`` without a ``__file__``. Under any other
    launcher it walks up from ``config/__init__.py`` instead, which under the
    editable install lives *inside* the repo — so a cwd-only fix would go
    silently decorative the moment this becomes ``python -m``. The patch runs
    before ``config`` is imported, so its ``from dotenv import load_dotenv``
    binds the no-op.
    """
    return (
        "import dotenv; dotenv.load_dotenv = lambda *a, **k: None; "
        # PR_SET_PDEATHSIG=SIGKILL: a force-killed pytest (timeout, OOM, Ctrl-C twice) never runs fixture teardown,
        # which left hundreds of orphaned servers holding gigabytes of RAM.
        "import ctypes, signal; ctypes.CDLL('libc.so.6').prctl(1, signal.SIGKILL); "
        "from media_preview_generator.web.app import run_server; "
        f"run_server(host='{host}', port={port})"
    )


def _start_app(config_dir: str, port: int, extra_env: dict | None = None) -> subprocess.Popen:
    env = {
        **os.environ,
        "WEB_PORT": str(port),
        "CONFIG_DIR": config_dir,
        "WEB_AUTH_TOKEN": "e2e-test-token",
    }
    if extra_env:
        env.update(extra_env)
    # Output goes to a file: an undrained PIPE fills up and blocks the server mid-run.
    log_path = Path(config_dir).parent / f"app-{port}.log"
    with open(log_path, "wb") as log_file:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                app_boot_payload(port),
            ],
            env={**env, "PYTHONPATH": _REPO_ROOT},
            # Defence in depth behind ``app_boot_payload``'s dotenv patch —
            # a cwd with no ``.env`` in it.
            cwd=config_dir,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
    # A boot takes 2-3 s alone; many at once on a busy machine take far longer.
    if not wait_for_port(port, timeout=60, proc=proc):
        proc.kill()
        proc.wait(timeout=5)
        raise RuntimeError(f"App failed to start on port {port}.\n{log_path.read_text(errors='replace')}")
    return proc


E2E_USERNAME = "e2e-owner"
E2E_PASSWORD = "e2e-owner-password"


def _capture_session_cookie(target_url: str) -> dict:
    """Make the owner's account, or sign in to it, as the page does; the session cookie's name and value."""
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    with opener.open(f"{target_url}/", timeout=10) as resp:  # noqa: S310 (test-only localhost)
        token = re.search(r'<meta name="csrf-token" content="([^"]+)"', resp.read().decode())
    assert token, "the page has no csrf-token"
    with opener.open(f"{target_url}/api/app/me", timeout=10) as resp:  # noqa: S310
        path = "/api/app/account" if json.load(resp)["needs_account"] else "/api/auth/login"
    request = urllib.request.Request(
        f"{target_url}{path}",
        data=json.dumps({"username": E2E_USERNAME, "password": E2E_PASSWORD}).encode(),
        headers={"Content-Type": "application/json", "X-CSRFToken": token.group(1)},
    )
    opener.open(request, timeout=10).close()  # noqa: S310
    return next({"name": c.name, "value": c.value} for c in jar if c.name == "reprise_session")


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    return {
        **browser_context_args,
        "viewport": {"width": 1280, "height": 720},
        "ignore_https_errors": True,
    }


def _seed_settings_complete(config_dir: str, settings_overrides: dict | None = None) -> None:
    """Pre-write a settings.json that marks setup complete."""
    settings = {
        "setup_complete": True,
        "cpu_threads": 0,
        "gpu_threads": 0,
        "thumbnail_interval": 5,
        "thumbnail_quality": 4,
        "tonemap_algorithm": "hable",
        "log_level": "INFO",
        "log_rotation_size": "10 MB",
        "log_retention_count": 5,
        "job_history_days": 30,
        "gpu_config": [],
        "path_mappings": [],
        "exclude_paths": [],
        "media_servers": [],
        "plex_verify_ssl": True,
        "auto_requeue_on_restart": False,
        "webhook_delay": 1,
    }
    if settings_overrides:
        settings.update(settings_overrides)
    Path(config_dir).mkdir(parents=True, exist_ok=True)
    (Path(config_dir) / "settings.json").write_text(json.dumps(settings))


def _build_fake_ffmpeg_path(tmp_dir: str) -> str:
    """Create a directory with a fake ``ffmpeg`` + ``ffprobe`` shim.

    The shim is a no-op shell script that prints minimal stderr so the
    FFmpeg progress parser doesn't choke. Tests that hit code paths
    actually invoking FFmpeg should override the script per-test.
    """
    bin_dir = Path(tmp_dir) / "fake_bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in ("ffmpeg", "ffprobe"):
        script = bin_dir / name
        script.write_text("#!/bin/sh\nexit 0\n")
        script.chmod(0o755)
    return str(bin_dir)


@pytest.fixture
def backend_real_app(tmp_path_factory, request) -> Generator[tuple[str, str], None, None]:
    """``(app_url, config_dir)`` of an app of the test's own: its scheduler, job manager and timers can't be shared.

    ``request.param`` is a dict of settings to start with; its ``_extra_env`` key goes to the app's environment.
    """
    config_dir = tmp_path_factory.mktemp("backend_real_config")
    settings = dict(getattr(request, "param", None) or {})
    extra_env = {"CORS_ORIGINS": "*", **(settings.pop("_extra_env", {}) or {})}
    _seed_settings_complete(str(config_dir), settings)
    extra_env["PATH"] = _build_fake_ffmpeg_path(str(config_dir)) + os.pathsep + os.environ.get("PATH", "")
    port = get_free_port()
    proc = _start_app(str(config_dir), port, extra_env=extra_env)
    try:
        yield (f"http://localhost:{port}", str(config_dir))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
