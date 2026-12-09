"""Run with Playwright Python. Set APP_PYTHON and CHROMIUM to executable paths."""
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time

from playwright.sync_api import Error, expect, sync_playwright


def verify(browser, request, restart):
    page = browser.new_page()
    root = os.environ["QA_BASE_URL"]
    admin = request.new_context(base_url=root)
    guest = request.new_context(base_url=root)

    def call(client, method, path, status=200, data=None):
        response = client.fetch(root + "/api" + path, method=method, data=data)
        assert response.status == status, (method, path, response.status, response.text())
        return response.json() if status != 204 else None

    def sign_in(name, password, error=False):
        page.locator("#login-form [name=login]").fill(name)
        page.locator("#login-form [name=password]").fill(password)
        page.locator("#login-form button").click()
        if error:
            expect(page.locator("#login-form .error")).not_to_be_empty()
            expect(page.locator("#workspace")).to_be_hidden()
        else:
            expect(page.locator("#identity")).to_contain_text(name)
            expect(page.locator("#workspace")).to_be_visible()

    def logout():
        page.locator("#logout").click()
        expect(page.locator("#login-form")).to_be_visible()
        expect(page.locator("#workspace")).to_be_hidden()
        call(page.request, "GET", "/tasks", 401)

    def fill(fields):
        for name, value in fields.items():
            field = page.locator(f"#task-form [name={name}]")
            if name == "assignee_id":
                field.select_option(label=value)
            else:
                field.fill(value)

    def saved(fields):
        for name, value in fields.items():
            field = page.locator(f"#task-form [name={name}]")
            if name == "assignee_id":
                expect(field.locator("option:checked")).to_have_text(value)
            else:
                expect(field).to_have_value(value)

    page.goto(root)
    sign_in("member", "wrong-password", error=True)
    sign_in("admin", "demo-admin")
    logout()
    sign_in("member", "demo-member")
    logout()
    page.reload()
    expect(page.locator("#login-form")).to_be_visible()
    sign_in("member", "demo-member")
    print("AC-01 PASS", flush=True)

    for caption in ("К работе", "В работе", "Готово"):
        expect(page.get_by_role("heading", name=caption)).to_be_visible()
    initial = dict(title="QA UI task", description="Initial QA details",
                   assignee_id="member", due_date="2027-01-20")
    page.locator("#new-task").click()
    fill(initial)
    page.locator("#save-task").click()
    page.locator('[data-status=todo]').get_by_role("button", name=initial["title"]).click()
    saved(initial)
    print("AC-02 PASS", flush=True)

    changed = dict(title="QA UI updated", description="Updated QA details",
                   assignee_id="admin", due_date="2027-01-21")
    fill({**changed, "title": "   "})
    with page.expect_response(lambda response: response.request.method == "PATCH") as rejected:
        page.locator("#save-task").click()
    assert rejected.value.status == 422
    expect(page.locator("#task-form .error")).not_to_be_empty()
    fill(changed)
    page.locator("#save-task").click()
    page.get_by_label("Колонка задачи " + changed["title"]).select_option("doing")
    card = page.locator("[data-status=doing] article").filter(has_text=changed["title"])
    card.get_by_role("button", name=changed["title"]).click()
    saved(changed)
    print("AC-03 PASS", flush=True)

    comment = page.locator("#comment-form textarea")
    submit = page.locator("#comment-form button")
    submit.click()
    assert not comment.evaluate("(field) => field.validity.valid")
    comment.fill("   ")
    with page.expect_response(lambda response: response.url.endswith("/comments")) as rejected:
        submit.click()
    assert rejected.value.status == 422
    expect(page.locator("#comment-form .error")).not_to_be_empty()
    expect(page.locator("#comments .comment")).to_have_count(0)
    comment.fill("QA comment")
    submit.click()
    expect(page.locator("#comments .comment")).to_have_count(1)
    page.locator("#close-task").click()
    card.get_by_role("button", name=changed["title"]).click()
    expect(page.locator("#comments .comment-meta")).to_have_text("member")
    expect(page.locator("#comments .comment p")).to_have_text("QA comment")
    print("AC-04 PASS", flush=True)

    page.locator("#close-task").click()
    card.get_by_role("button", name="В архив").click()
    expect(page.get_by_role("button", name=changed["title"])).to_have_count(0)
    page.get_by_role("link", name="Архив", exact=True).click()
    page.get_by_role("button", name=changed["title"]).click()
    saved(changed)
    expect(page.locator("#comments .comment")).to_contain_text("QA comment")
    expect(page.locator("#comments .comment-meta")).to_have_text("member")
    page.locator("#close-task").click()
    print("AC-05 PASS", flush=True)

    expect(page.locator("#users-link")).to_be_hidden()
    page.goto(root + "/#users")
    expect(page.locator(".board")).to_be_visible()
    call(admin, "POST", "/login", data=dict(login="admin", password="demo-admin"))
    before = call(admin, "GET", "/admin/users")
    admin_id = next(user["id"] for user in before if user["login"] == "admin")
    call(page.request, "GET", "/admin/users", 403)
    call(page.request, "POST", "/admin/users", 403,
         data=dict(login="qa-denied", password="demo-denied", role="member"))
    call(page.request, "PATCH", f"/admin/users/{admin_id}", 403, data=dict(role="member"))
    assert call(admin, "GET", "/admin/users") == before
    call(guest, "GET", "/tasks", 401)
    print("AC-07 PASS", flush=True)

    logout()
    sign_in("admin", "demo-admin")
    page.locator("#users-link").click()
    expect(page.locator(".users-list li")).to_have_count(2)
    for user in before:
        row = page.locator(".users-list li").filter(has_text=user["login"])
        expect(row.locator("select")).to_have_value(user["role"])
    form = page.locator(".users-layout section").filter(has_text="Добавить пользователя")
    form.locator("[name=login]").fill("qa-user")
    form.locator("[name=password]").fill("demo-qa-user")
    form.locator("[name=role]").select_option("member")
    form.get_by_role("button", name="Создать пользователя").click()
    row = page.locator(".users-list li").filter(has_text="qa-user")
    expect(row.locator("select")).to_have_value("member")
    logout()
    sign_in("qa-user", "demo-qa-user")
    expect(page.locator("#users-link")).to_be_hidden()
    logout()
    sign_in("admin", "demo-admin")
    page.locator("#users-link").click()
    row.locator("select").select_option("admin")
    with page.expect_response(lambda response: response.request.method == "PATCH") as updated:
        row.get_by_role("button", name="Сохранить роль").click()
    assert updated.value.status == 200 and updated.value.json()["role"] == "admin"
    logout()
    sign_in("qa-user", "demo-qa-user")
    page.locator("#users-link").click()
    expect(row.locator("select")).to_have_value("admin")
    expect(form.get_by_role("button", name="Создать пользователя")).to_be_visible()
    print("AC-06 PASS", flush=True)

    active = call(admin, "GET", "/tasks")
    fields = dict(title="QA API task", description="API details",
                  assignee_id=admin_id, due_date="2027-02-01")
    task = call(admin, "POST", "/tasks", 201, fields)
    path = f"/tasks/{task['id']}"
    assert task["status"] == "todo" and {key: value for key, value in task.items() if key != "comments"} in call(admin, "GET", "/tasks")
    assert call(admin, "GET", path) == task
    fields.update(title="QA API updated", description="Revised API details",
                  assignee_id=next(user["id"] for user in before if user["login"] == "member"),
                  due_date="2027-02-02")
    edited = call(admin, "PATCH", path, data=fields)
    assert all(edited[key] == value for key, value in fields.items())
    call(admin, "PATCH", path, 422, {**fields, "due_date": "invalid"})
    call(admin, "POST", path + "/move", 422, dict(status="invalid"))
    assert call(admin, "GET", path) == edited
    assert call(admin, "POST", path + "/move", data=dict(status="done"))["status"] == "done"
    commented = call(admin, "POST", path + "/comments", 201, dict(text="QA API comment"))
    assert commented["comments"][0]["text"] == "QA API comment"
    assert commented["comments"][0]["author"] == "admin"
    archived = call(admin, "POST", path + "/archive")
    assert archived["archived"] == 1 and archived["status"] == "done"
    assert call(admin, "GET", path) == archived
    assert call(admin, "GET", "/tasks") == active
    call(admin, "GET", "/tasks/-1", 404)
    print("AC-08 PASS", flush=True)

    def snapshot(client):
        return [
            call(client, "GET", "/admin/users"),
            call(client, "GET", "/tasks"),
            call(client, "GET", "/tasks?archived=true"),
            call(client, "GET", path),
        ]

    previous = snapshot(admin)
    assert {user["login"]: user["role"] for user in previous[0]} == {
        "admin": "admin", "member": "member", "qa-user": "admin"
    }
    assert len(previous[2]) == 2
    ui_task = next(task for task in previous[2] if task["title"] == changed["title"])
    ui_path = f"/tasks/{ui_task['id']}"
    ui_details = call(admin, "GET", ui_path)
    assert ui_details["comments"][0]["text"] == "QA comment"
    restart()
    result = call(guest, "POST", "/login", data=dict(login="qa-user", password="demo-qa-user"))
    assert result["role"] == "admin"
    assert snapshot(guest) == previous
    assert call(guest, "GET", ui_path) == ui_details
    print("AC-09 PASS", flush=True)


def main():
    source = Path(__file__).resolve().parents[1]
    python = os.environ.get("APP_PYTHON", sys.executable)
    with tempfile.TemporaryDirectory(prefix="tracker-qa-") as directory:
        copy = Path(directory)
        shutil.copy2(source / "app.py", copy)
        for folder in ("static", "tests"):
            shutil.copytree(source / folder, copy / folder, ignore=shutil.ignore_patterns("__pycache__"))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        root = f"http://127.0.0.1:{port}"
        os.environ["QA_BASE_URL"] = root
        server = None

        def stop():
            if server is not None and server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()

        with sync_playwright() as playwright, (copy / "server.log").open("w+") as log:
            def restart():
                nonlocal server
                stop()
                server = subprocess.Popen(
                    [python, "-m", "uvicorn", "app:app", "--port", str(port)],
                    cwd=copy, env={**os.environ, "TRACKER_DB": str(copy / "qa.sqlite3")},
                    stdout=log, stderr=log,
                )
                health = playwright.request.new_context()
                try:
                    for _ in range(100):
                        if server.poll() is not None:
                            break
                        try:
                            if health.get(root, timeout=500).ok:
                                return
                        except Error:
                            pass
                        time.sleep(0.1)
                    raise RuntimeError((copy / "server.log").read_text())
                finally:
                    health.dispose()

            try:
                restart()
                browser = playwright.chromium.launch(executable_path=os.environ["CHROMIUM"])
                try:
                    verify(browser, playwright.request, restart)
                finally:
                    browser.close()
            finally:
                stop()
        test_env = {**os.environ, "TRACKER_DB": str(copy / "pytest.sqlite3")}
        subprocess.run([python, "-m", "pytest", "-q"], cwd=copy, env=test_env, check=True)


if __name__ == "__main__":
    main()
