"""Run with a Python environment containing Playwright and its installed Chromium."""
import datetime
import hashlib
import os
from pathlib import Path
import re
import runpy
import signal
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile

from playwright.sync_api import sync_playwright

archive = Path(sys.argv[1]).resolve()
report = Path(sys.argv[2]).resolve()
lines = []
statuses = {}
def record(message):
    print(message, flush=True)
    lines.append(message)

record(f"Начало: {datetime.datetime.now().astimezone().isoformat()}")
payload = archive.read_bytes()
record(f"SHA256: {hashlib.sha256(payload).hexdigest()}")
with tempfile.TemporaryDirectory(prefix="dreams-archive-") as directory:
    root = Path(directory)
    with ZipFile(archive) as bundle:
        assert bundle.testzip() is None
        assert all(not Path(name).is_absolute() and ".." not in Path(name).parts
                   for name in bundle.namelist())
        bundle.extractall(root)
    try:
        for name in ("README.md", "PROMPTS.md", "WORKLOG.md", "app.py", "run.sh",
                     "requirements.txt", "evidence/qa_acceptance.py"):
            assert (root / name).stat().st_size, name
        assert list(root.glob("*.pdf")), "PDF отсутствует"
        excluded = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache",
                    ".mypy_cache", "dist", "build", ".idea", ".vscode", ".env"}
        docs = [root / name for name in ("README.md", "PROMPTS.md", "WORKLOG.md")]
        docs.extend(path for path in (root / "evidence").glob("*.md"))
        problems = []
        for path in root.rglob("*"):
            if path.name in excluded or path.suffix in {".db", ".sqlite", ".sqlite3", ".pyc", ".tmp", ".zip"}:
                problems.append(str(path.relative_to(root)))
        for doc in docs:
            for target in re.findall(r"\]\(([^)]+)\)", doc.read_text()):
                link = urlsplit(target.strip("<>"))
                if not link.scheme and not link.netloc and link.path:
                    candidate = (doc.parent / unquote(link.path)).resolve()
                    if not candidate.is_relative_to(root) or not candidate.exists():
                        problems.append(f"{doc.relative_to(root)} → {target}")
        indicators = re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:ghp_|github_pat_|sk-proj-)[\w-]{25,}"
            r"|" + re.escape(str(Path.home())) + r"\b|\b[\w.%+-]+@[\w.-]+\.[A-Za-z]{2,}\b"
        )
        for path in root.rglob("*"):
            if path.suffix in {".md", ".txt", ".py", ".sh", ".json", ".html", ".js"}:
                if indicators.search(path.read_text(errors="replace")):
                    problems.append(f"Проверить персональные данные или ключи: {path.relative_to(root)}")
        assert "[УДАЛЕНО]" in (root / "PROMPTS.md").read_text()
        assert not problems, problems
        statuses[11] = "PASS"
        record("AC-11 PASS: обязательные файлы и PDF в ZIP, локальные ссылки в документах разрешаются, запрещенные пути отсутствуют.")
    except Exception as error:
        statuses[11] = "FAIL"
        record(f"AC-11 FAIL: {error!r}")

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    env = {**os.environ, "PORT": str(port)}
    env.pop("TRACKER_DB", None)
    env.pop("UVICORN_RELOAD", None)
    os.environ["QA_BASE_URL"] = url
    verify = runpy.run_path(str(root / "evidence/qa_acceptance.py"))["verify"]
    server = None
    launches = 0

    def stop():
        if server is not None and server.poll() is None:
            os.killpg(server.pid, signal.SIGTERM)
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(server.pid, signal.SIGKILL)
                server.wait()

    with (root / "run.log").open("w+") as log:
        try:
            with sync_playwright() as playwright:
                def restart():
                    global server, launches
                    stop()
                    launches += 1
                    record(f"Запуск {launches}: bash run.sh (PORT={port}, каталог {root})")
                    server = subprocess.Popen(["bash", "run.sh"], cwd=root, env=env,
                                              start_new_session=True, stdout=log, stderr=log)
                    health = playwright.request.new_context()
                    try:
                        deadline = time.monotonic() + 120
                        while server.poll() is None and time.monotonic() < deadline:
                            try:
                                if health.get(url, timeout=500).ok:
                                    return
                            except Exception:
                                pass
                            time.sleep(0.2)
                    finally:
                        health.dispose()
                    raise RuntimeError("run.sh не запустил приложение")
                restart()
                browser = playwright.chromium.launch(executable_path=os.getenv("CHROMIUM"))
                try:
                    verify(browser, playwright.request, restart)
                finally:
                    browser.close()
                assert launches == 2 and (root / "data/tracker.sqlite3").is_file()
                statuses[10] = "PASS"
                record("AC-10 PASS: распакованный verify прошел AC-01–09 в Chromium и HTTP, включая обе роли, 403 и сохранение SQLite после повторного bash run.sh.")
        except Exception as error:
            statuses[10] = "FAIL"
            record(f"AC-10 FAIL: {error!r}")
            record((root / "run.log").read_text()[-5000:])
        finally:
            stop()

assert archive.read_bytes() == payload, "Архив изменился во время проверки"
record(f"Окончание: {datetime.datetime.now().astimezone().isoformat()}")
report.write_text("# Проверка ZIP\n\n" + "\n\n".join(lines) + "\n")
sys.exit(any(status != "PASS" for status in statuses.values()))
