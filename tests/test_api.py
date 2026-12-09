import pytest
from fastapi.testclient import TestClient

from app import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "tracker.sqlite3")) as instance:
        yield instance


def login(client, name="member", password="demo-member"):
    return client.post("/api/login", json={"login": name, "password": password})


def test_session_and_permissions(client):
    assert client.get("/api/tasks").status_code == 401
    assert login(client, password="wrong-password").status_code == 401
    response = login(client)
    assert response.status_code == 200
    assert "HttpOnly" in response.headers["set-cookie"]
    assert "SameSite=strict" in response.headers["set-cookie"]
    assert client.get("/api/admin/users").status_code == 403
    assert client.patch("/api/admin/users/1", json={"role": "member"}).status_code == 403
    assert client.post("/api/admin/users", json={
        "login": "denied", "password": "demo-denied", "role": "member"
    }).status_code == 403
    token = client.cookies["team_session"]
    assert client.post("/api/logout").status_code == 204
    client.cookies.set("team_session", token)
    assert client.get("/api/tasks").status_code == 401
    client.cookies.clear()
    assert login(client, "admin", "demo-admin").status_code == 200
    assert {u["login"]: u["role"] for u in client.get("/api/admin/users").json()} == {
        "admin": "admin", "member": "member"
    }


def test_task_lifecycle_and_restart(tmp_path):
    path = tmp_path / "tracker.sqlite3"
    with TestClient(create_app(path)) as client:
        assert login(client).status_code == 200
        people = {u["login"]: u["id"] for u in client.get("/api/users").json()}
        seed = client.get("/api/tasks").json()
        assert {task["status"] for task in seed} == {"todo", "doing", "done"}
        fields = {"title": "Проверка", "description": "Тест", "assignee_id": people["member"],
                  "due_date": "2027-02-01"}
        created = client.post("/api/tasks", json=fields)
        assert created.status_code == 201
        assert created.json()["status"] == "todo"
        task_id = created.json()["id"]
        url = f"/api/tasks/{task_id}"
        assert client.get(url).json() == created.json()
        fields.update(title="Проверено", description="Описание", assignee_id=people["admin"],
                      due_date="2027-02-02")
        edited = client.patch(url, json=fields)
        assert edited.status_code == 200
        assert all(edited.json()[key] == value for key, value in fields.items())
        assert client.patch(url, json={**fields, "assignee_id": -1}).status_code == 422
        assert client.patch(url, json={**fields, "due_date": "invalid"}).status_code == 422
        assert client.post(url + "/move", json={"status": "invalid"}).status_code == 422
        assert client.get(url).json() == edited.json()
        moved = client.post(url + "/move", json={"status": "done"})
        assert moved.json()["status"] == "done"
        assert client.post(url + "/comments", json={"text": "   "}).status_code == 422
        assert client.get(url).json()["comments"] == []
        commented = client.post(url + "/comments", json={"text": "Готово"})
        assert commented.status_code == 201
        assert commented.json()["comments"][0]["author"] == "member"
        archived = client.post(url + "/archive")
        assert archived.status_code == 200
        assert archived.json()["archived"] == 1
        assert client.get("/api/tasks").json() == seed
        assert [task["id"] for task in client.get("/api/tasks?archived=true").json()] == [task_id]
        assert client.get("/api/tasks/-1").status_code == 404

        assert login(client, "admin", "demo-admin").status_code == 200
        account = {"login": "tester", "password": "demo-tester", "role": "member"}
        created_user = client.post("/api/admin/users", json=account)
        assert created_user.status_code == 201
        user_url = f"/api/admin/users/{created_user.json()['id']}"
        assert client.post("/api/admin/users", json=account).status_code == 409
        with TestClient(client.app) as tester:
            assert login(tester, "tester", "demo-tester").json()["role"] == "member"
            assert tester.get("/api/admin/users").status_code == 403
            assert client.patch(user_url, json={"role": "admin"}).status_code == 200
            assert tester.get("/api/admin/users").status_code == 200

    with TestClient(create_app(path)) as restarted:
        assert login(restarted, "tester", "demo-tester").json()["role"] == "admin"
        assert restarted.get(url).json() == archived.json()
        assert restarted.get(url).json()["comments"][0]["text"] == "Готово"
        assert restarted.get("/api/tasks").json() == seed
        assert len(restarted.get("/api/admin/users").json()) == 3
