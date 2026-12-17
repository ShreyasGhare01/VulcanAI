"""The desktop app's update check, launchers and server hand-off (no window: that needs a
display and is tried by hand)."""

import io
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from vulcan.desktop import launchers
from vulcan.desktop.backend import Backend, is_local_url
from vulcan.desktop.updater import update
from vulcan.server import _stop_on_eof


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(repo: Path, name: str, text: str) -> None:
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", f"change {name}")


@pytest.fixture
def repos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """An 'upstream' clone standing in for GitHub, and the user's checkout of it."""
    for key, value in {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
        "GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"),
    }.items():
        monkeypatch.setenv(key, value)
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    upstream = tmp_path / "upstream"
    subprocess.run(["git", "clone", "-q", str(origin), str(upstream)], check=True)
    commit(upstream, "pyproject.toml", "v1\n")
    git(upstream, "push", "-q", "origin", "HEAD:main")
    local = tmp_path / "local"
    subprocess.run(["git", "clone", "-q", str(origin), str(local)], check=True)
    return upstream, local


def push(upstream: Path, name: str, text: str) -> None:
    commit(upstream, name, text)
    git(upstream, "push", "-q", "origin", "HEAD:main")


def never_install(_repo: Path, _extras: list[str]) -> bool:
    raise AssertionError("dependencies weren't changed")


def test_up_to_date(repos: tuple[Path, Path]) -> None:
    _, local = repos
    result = update(local, install=never_install)
    assert not result.updated
    assert "up to date" in result.message


def test_pulls_new_code_without_reinstalling(repos: tuple[Path, Path]) -> None:
    upstream, local = repos
    push(upstream, "code.py", "print(1)\n")
    lines: list[str] = []
    result = update(local, status=lines.append, install=never_install)
    assert result.updated and "reinstalled" not in result.message
    assert (local / "code.py").exists()
    assert any("Downloading 1 update" in line for line in lines)


def test_reinstalls_when_dependencies_change(repos: tuple[Path, Path]) -> None:
    upstream, local = repos
    push(upstream, "pyproject.toml", "v2\n")
    calls: list[Path] = []
    result = update(local, install=lambda repo, _extras: calls.append(repo) or True)
    assert result.updated and calls == [local]
    assert "reinstalled" in result.message


def test_failed_reinstall_is_reported(repos: tuple[Path, Path]) -> None:
    upstream, local = repos
    push(upstream, "pyproject.toml", "v2\n")
    result = update(local, install=lambda _r, _e: False)
    assert result.updated and result.reinstall_failed


def test_local_changes_are_never_overwritten(repos: tuple[Path, Path]) -> None:
    upstream, local = repos
    push(upstream, "pyproject.toml", "v2\n")
    (local / "pyproject.toml").write_text("mine\n", encoding="utf-8")
    result = update(local, install=never_install)
    assert not result.updated and "local changes" in result.message
    assert (local / "pyproject.toml").read_text(encoding="utf-8") == "mine\n"


def test_diverged_branch_is_left_alone(repos: tuple[Path, Path]) -> None:
    upstream, local = repos
    push(upstream, "a.txt", "theirs\n")
    commit(local, "b.txt", "mine\n")
    before = git(local, "rev-parse", "HEAD")
    result = update(local, install=never_install)
    assert not result.updated and "commits GitHub doesn't" in result.message
    assert git(local, "rev-parse", "HEAD") == before


def test_branch_without_upstream(repos: tuple[Path, Path]) -> None:
    _, local = repos
    git(local, "checkout", "-q", "-b", "experiment")
    commit(local, "mine.txt", "work in progress\n")
    result = update(local, install=never_install)
    assert not result.updated and "doesn't track" in result.message
    assert git(local, "rev-parse", "--abbrev-ref", "HEAD") == "experiment"


def test_merged_branch_moves_to_main(repos: tuple[Path, Path]) -> None:
    """A pull request branch that's been merged: the app carries on on main, up to date."""
    upstream, local = repos
    git(local, "checkout", "-q", "-b", "feat/tried-out")
    push(upstream, "later.py", "merged since\n")
    result = update(local, install=never_install)
    assert result.updated
    assert git(local, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert (local / "later.py").exists()


def test_not_a_checkout(tmp_path: Path) -> None:
    assert not update(tmp_path, install=never_install).updated


def test_unreachable_remote(repos: tuple[Path, Path], tmp_path: Path) -> None:
    _, local = repos
    git(local, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    result = update(local, install=never_install)
    assert not result.updated and "Couldn't reach GitHub" in result.message


def test_only_vulcans_pages_count_as_local() -> None:
    assert is_local_url("http://127.0.0.1:8765/")
    assert is_local_url("http://localhost:9000/static/hud.js")
    assert not is_local_url("https://claude.ai/new")
    assert not is_local_url("http://127.0.0.1.evil.example/")
    assert not is_local_url("file:///etc/passwd")


def test_linux_menu_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    entry = launchers.desktop_entry(
        Path("/home/me/My Vulcan/.venv/bin/python"), Path("/home/me/My Vulcan"), Path("/i.png")
    )
    assert 'Exec="/home/me/My Vulcan/.venv/bin/python" -m vulcan.desktop' in entry
    assert "Icon=/i.png" in entry and "Name=Vulcan" in entry
    if sys.platform == "win32":
        return
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    path = launchers.install()
    assert path == tmp_path / "applications" / "vulcan.desktop"
    assert "vulcan.png" in path.read_text(encoding="utf-8")
    assert launchers.remove() and not path.exists()
    assert not launchers.remove()


def test_desktop_server_stops_when_the_app_closes_its_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"")))
    stop = threading.Event()
    server = SimpleNamespace(should_exit=False)
    _stop_on_eof(stop, {"server": server})  # type: ignore[dict-item]
    assert stop.is_set() and server.should_exit


class FakeOllama(BaseHTTPRequestHandler):
    unloaded: list[dict[str, object]] = []

    def _json(self, data: object) -> None:
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/api/ps":
            self._json({"models": [{"name": "qwen3:4b-instruct"}, {"name": "other:1b"}]})
        else:
            self._json({"version": "0.13.0"})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers["Content-Length"])
        FakeOllama.unloaded.append(json.loads(self.rfile.read(length)))
        self._json({"done": True})

    def log_message(self, *_args: object) -> None:
        pass


def test_closing_unloads_ollamas_models() -> None:
    server = HTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        backend = Backend()
        backend.ollama_url = f"http://127.0.0.1:{server.server_port}"
        assert backend.ollama_running()
        FakeOllama.unloaded.clear()
        assert backend.unload_models() == ["qwen3:4b-instruct", "other:1b"]
        assert FakeOllama.unloaded == [
            {"model": "qwen3:4b-instruct", "keep_alive": 0},
            {"model": "other:1b", "keep_alive": 0},
        ]
    finally:
        server.shutdown()


def test_ollama_left_alone_when_not_installed_or_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = Backend()
    backend.ollama_url = "http://127.0.0.1:9"  # nothing listens there
    assert not backend.ollama_running()
    assert backend.unload_models() == []
    monkeypatch.setattr("vulcan.desktop.backend.shutil.which", lambda _name: None)
    backend.start_ollama()
    assert backend.ollama is None
    backend.stop_ollama()  # nothing to stop
