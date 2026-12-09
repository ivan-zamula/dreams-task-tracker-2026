from contextlib import asynccontextmanager, closing
from datetime import date
from hashlib import pbkdf2_hmac, sha256
from pathlib import Path
import hmac
import os
import secrets
import sqlite3

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, StringConstraints
from typing import Annotated, Literal

ROOT = Path(__file__).resolve().parent
Role = Literal["admin", "member"]
Status = Literal["todo", "doing", "done"]
Login = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]
Password = Annotated[str, StringConstraints(min_length=8, max_length=128)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Body = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Credentials(Input):
    login: Login
    password: Password


class RoleChange(Input):
    role: Role


class NewUser(Credentials, RoleChange):
    pass


class TaskFields(Input):
    title: Title
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]
    assignee_id: int
    due_date: date


class Move(Input):
    status: Status


class Comment(Input):
    text: Body


def password_hash(password, salt):
    return pbkdf2_hmac("sha256", password.encode(), salt, 600_000)


def insert_user(db, login, password, role):
    salt = secrets.token_bytes(16)
    return db.execute(
        "INSERT INTO users(login, salt, digest, role) VALUES (?, ?, ?, ?)",
        (login, salt, password_hash(password, salt), role),
    ).lastrowid


def connect(path):
    db = sqlite3.connect(path, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def initialize(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA user_version").fetchone()[0]:
            return
        db.execute("""CREATE TABLE users (
            id INTEGER PRIMARY KEY, login TEXT NOT NULL UNIQUE,
            salt BLOB NOT NULL, digest BLOB NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('admin', 'member')))""")
        db.execute("""CREATE TABLE sessions (
            token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
            expires INTEGER NOT NULL)""")
        db.execute("""CREATE TABLE tasks (
            id INTEGER PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL,
            assignee_id INTEGER NOT NULL REFERENCES users(id), due_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'todo' CHECK(status IN ('todo','doing','done')),
            archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)))""")
        db.execute("""CREATE TABLE comments (
            id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES tasks(id),
            author_id INTEGER NOT NULL REFERENCES users(id), text TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
        admin = insert_user(db, "admin", "demo-admin", "admin")
        member = insert_user(db, "member", "demo-member", "member")
        db.executemany(
            """INSERT INTO tasks(title, description, assignee_id, due_date, status)
               VALUES (?, ?, ?, ?, ?)""",
            [
                ("Подготовить сводку", "Собрать результаты команды за неделю.", member, "2027-01-15", "todo"),
                ("Проверить макет", "Сверить экран доски с требованиями.", member, "2027-01-16", "doing"),
                ("Собрать требования", "Согласовать поля карточки.", admin, "2027-01-14", "done"),
            ],
        )
        db.execute("PRAGMA user_version = 1")


def database(request: Request):
    with closing(connect(request.app.state.db_path)) as db:
        yield db


DB = Annotated[sqlite3.Connection, Depends(database)]


def session_token(request):
    return sha256(request.cookies.get("team_session", "").encode()).hexdigest()


def current_user(request: Request, db: DB):
    user = db.execute(
        """SELECT u.id, u.login, u.role FROM users u JOIN sessions s ON s.user_id = u.id
           WHERE s.token = ? AND s.expires > unixepoch()""",
        (session_token(request),),
    ).fetchone()
    if user is None:
        raise HTTPException(401, "Войдите в систему")
    return dict(user)


User = Annotated[dict, Depends(current_user)]


def administrator(user: User):
    if user["role"] != "admin":
        raise HTTPException(403, "Требуется роль администратора")


TASK_SELECT = """SELECT t.*, u.login AS assignee FROM tasks t
                 JOIN users u ON u.id = t.assignee_id"""


def task_detail(db, task_id):
    row = db.execute(TASK_SELECT + " WHERE t.id = ?", (task_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Задача не найдена")
    comments = db.execute(
        """SELECT c.id, c.text, c.created_at, u.login AS author FROM comments c
           JOIN users u ON u.id = c.author_id WHERE c.task_id = ? ORDER BY c.id""",
        (task_id,),
    )
    return {**dict(row), "comments": [dict(comment) for comment in comments]}


def require_assignee(db, assignee_id):
    if db.execute("SELECT id FROM users WHERE id = ?", (assignee_id,)).fetchone() is None:
        raise HTTPException(422, "Исполнитель не найден")


def update_task(db, task_id, sql, values=()):
    with db:
        if not db.execute(sql, (*values, task_id)).rowcount:
            raise HTTPException(404, "Задача не найдена")
        return task_detail(db, task_id)


def create_app(db_path=None):
    @asynccontextmanager
    async def lifespan(app):
        initialize(app.state.db_path)
        yield

    app = FastAPI(title="Командный трекер", lifespan=lifespan)
    app.state.db_path = Path(db_path or os.environ.get("TRACKER_DB", ROOT / "data" / "tracker.sqlite3"))
    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(ROOT / "static" / "index.html")

    @app.post("/api/login")
    def login(data: Credentials, request: Request, response: Response, db: DB):
        user = db.execute("SELECT * FROM users WHERE login = ?", (data.login,)).fetchone()
        digest = password_hash(data.password, user["salt"] if user else bytes(16))
        if user is None or not hmac.compare_digest(digest, user["digest"]):
            raise HTTPException(401, "Неверный логин или пароль")
        raw_token = secrets.token_urlsafe(32)
        with db:
            db.execute("DELETE FROM sessions WHERE token = ? OR expires <= unixepoch()", (session_token(request),))
            db.execute("INSERT INTO sessions VALUES (?, ?, unixepoch() + 28800)",
                       (sha256(raw_token.encode()).hexdigest(), user["id"]))
        response.set_cookie("team_session", raw_token, max_age=28800, httponly=True,
                            samesite="strict", secure=request.url.scheme == "https")
        return {key: user[key] for key in ("id", "login", "role")}

    @app.post("/api/logout", status_code=204)
    def logout(request: Request, response: Response, db: DB):
        with db:
            db.execute("DELETE FROM sessions WHERE token = ?", (session_token(request),))
        response.delete_cookie("team_session", httponly=True, samesite="strict")

    @app.get("/api/me")
    def me(user: User):
        return user

    @app.get("/api/users")
    def assignees(db: DB, user: User):
        return [dict(row) for row in db.execute("SELECT id, login FROM users ORDER BY login")]

    admin_only = [Depends(administrator)]

    @app.get("/api/admin/users", dependencies=admin_only)
    def users(db: DB):
        return [dict(row) for row in db.execute("SELECT id, login, role FROM users ORDER BY login")]

    @app.post("/api/admin/users", status_code=201, dependencies=admin_only)
    def create_user(data: NewUser, db: DB):
        try:
            with db:
                user_id = insert_user(db, data.login, data.password, data.role)
        except sqlite3.IntegrityError as exc:
            raise HTTPException(409, "Логин уже занят") from exc
        return {"id": user_id, "login": data.login, "role": data.role}

    @app.patch("/api/admin/users/{user_id}", dependencies=admin_only)
    def change_role(user_id: int, data: RoleChange, db: DB):
        with db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id, login, role FROM users WHERE id = ?", (user_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "Пользователь не найден")
            admin_count = db.execute("SELECT count(*) FROM users WHERE role = 'admin'").fetchone()[0]
            if row["role"] == "admin" and data.role == "member" and admin_count == 1:
                raise HTTPException(409, "В команде должен остаться администратор")
            db.execute("UPDATE users SET role = ? WHERE id = ?", (data.role, user_id))
        return {**dict(row), "role": data.role}

    @app.get("/api/tasks")
    def tasks(db: DB, user: User, archived: bool = False):
        return [dict(row) for row in db.execute(
            TASK_SELECT + " WHERE t.archived = ? ORDER BY t.due_date, t.id", (archived,)
        )]

    @app.post("/api/tasks", status_code=201)
    def create_task(data: TaskFields, db: DB, user: User):
        require_assignee(db, data.assignee_id)
        with db:
            task_id = db.execute(
                "INSERT INTO tasks(title, description, assignee_id, due_date) VALUES (?, ?, ?, ?)",
                (data.title, data.description, data.assignee_id, data.due_date.isoformat()),
            ).lastrowid
            return task_detail(db, task_id)

    @app.get("/api/tasks/{task_id}")
    def detail(task_id: int, db: DB, user: User):
        return task_detail(db, task_id)

    @app.patch("/api/tasks/{task_id}")
    def edit(task_id: int, data: TaskFields, db: DB, user: User):
        require_assignee(db, data.assignee_id)
        return update_task(db, task_id,
                           "UPDATE tasks SET title = ?, description = ?, assignee_id = ?, due_date = ? WHERE id = ?",
                           (data.title, data.description, data.assignee_id, data.due_date.isoformat()))

    @app.post("/api/tasks/{task_id}/move")
    def move(task_id: int, data: Move, db: DB, user: User):
        return update_task(db, task_id, "UPDATE tasks SET status = ? WHERE id = ?", (data.status,))

    @app.post("/api/tasks/{task_id}/archive")
    def archive(task_id: int, db: DB, user: User):
        return update_task(db, task_id, "UPDATE tasks SET archived = 1 WHERE id = ?")

    @app.post("/api/tasks/{task_id}/comments", status_code=201)
    def comment(task_id: int, data: Comment, db: DB, user: User):
        with db:
            cursor = db.execute(
                """INSERT INTO comments(task_id, author_id, text)
                   SELECT id, ?, ? FROM tasks WHERE id = ?""",
                (user["id"], data.text, task_id),
            )
            if not cursor.rowcount:
                raise HTTPException(404, "Задача не найдена")
            return task_detail(db, task_id)

    return app


app = create_app()
