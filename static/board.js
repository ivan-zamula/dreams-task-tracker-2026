const $ = (selector) => document.querySelector(selector);
const statuses = { todo: "К работе", doing: "В работе", done: "Готово" };
const roles = { member: "Участник", admin: "Администратор" };
const dialog = $("#task-dialog");
const content = $("#content");
let user;
let openTask;
let renderVersion = 0;

function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

async function api(path, method = "GET", data) {
  const response = await fetch("/api" + path, {
    method,
    headers: data ? { "Content-Type": "application/json" } : {},
    body: data ? JSON.stringify(data) : undefined,
    cache: "no-store",
  });
  const result = response.status === 204 ? null : await response.json();
  if (!response.ok) {
    if (response.status === 401 && user) showAccount(null);
    const message = typeof result.detail === "string" ? result.detail : "Проверьте заполнение полей.";
    throw new Error(message);
  }
  return result;
}

function formData(form) {
  return Object.fromEntries(new FormData(form));
}

function showAccount(account) {
  user = account;
  renderVersion++;
  if (!account && dialog.open) dialog.close();
  $("#login-view").hidden = !!account;
  $("#workspace").hidden = !account;
  $("#navigation").hidden = !account;
  $("#account").hidden = !account;
  $("#users-link").hidden = account?.role !== "admin";
  $("#identity").textContent = account ? account.login + " · " + roles[account.role] : "";
  if (!account) content.replaceChildren();
}

async function action(control, feedback, operation) {
  control.disabled = true;
  feedback.textContent = "";
  try {
    await operation();
  } catch (error) {
    feedback.textContent = error.message;
  } finally {
    control.disabled = false;
  }
}

function onSubmit(form, handler) {
  form.onsubmit = (event) => {
    event.preventDefault();
    const data = formData(form);
    void action(form.querySelector("button"), form.querySelector(".error"), () => handler(data));
  };
}

function selectOptions(select, entries, value) {
  select.replaceChildren(...entries.map(([key, label]) => new Option(label, key)));
  if (value != null) select.value = String(value);
}

function card(task) {
  const node = element("article", "", "card");
  const heading = element("h3");
  const title = element("button", task.title, "card-title");
  const feedback = element("p", "", "error");
  feedback.setAttribute("role", "alert");
  title.onclick = () => action(title, feedback, () => showTask(task.id));
  heading.append(title);
  const due = new Date(task.due_date + "T12:00:00").toLocaleDateString("ru-RU");
  node.append(heading, element("p", task.assignee + " · до " + due, "meta"));
  if (task.description) node.append(element("p", task.description, "card-description"));
  if (task.archived) {
    node.append(element("p", "Колонка при архивации: " + statuses[task.status], "meta"));
  } else {
    const controls = element("div", "", "card-actions");
    const label = element("label", "Колонка");
    const select = element("select");
    select.setAttribute("aria-label", "Колонка задачи " + task.title);
    selectOptions(select, Object.entries(statuses), task.status);
    select.onchange = () => {
      const status = select.value;
      select.value = task.status;
      void action(select, feedback, async () => {
        await api("/tasks/" + task.id + "/move", "POST", { status });
        await render();
      });
    };
    label.append(select);
    const archive = element("button", "В архив", "danger");
    archive.onclick = () => action(archive, feedback, async () => {
      await api("/tasks/" + task.id + "/archive", "POST");
      await render();
    });
    controls.append(label, archive);
    node.append(controls);
  }
  node.append(feedback);
  return node;
}

function taskBoard(tasks, archived) {
  const grid = element("div", "", archived ? "archive" : "board");
  if (archived) {
    grid.append(...(tasks.length ? tasks.map(card) : [element("p", "Архив пока пуст.", "empty")]));
    return grid;
  }
  for (const [status, caption] of Object.entries(statuses)) {
    const column = element("section", "", "column");
    column.dataset.status = status;
    const items = tasks.filter((task) => task.status === status);
    const heading = element("h2", caption);
    heading.append(element("span", items.length, "count"));
    column.append(heading, ...(items.length ? items.map(card) : [element("p", "Нет задач", "empty")]));
    grid.append(column);
  }
  return grid;
}

function userPanel(users) {
  const panel = $("#users-view").content.cloneNode(true);
  for (const account of users) {
    const row = element("li");
    const form = element("form");
    const label = element("label", account.login);
    const select = element("select");
    select.name = "role";
    selectOptions(select, Object.entries(roles), account.role);
    label.append(select);
    const feedback = element("p", "", "error");
    feedback.setAttribute("role", "alert");
    form.append(label, element("button", "Сохранить роль", "secondary"), feedback);
    onSubmit(form, async (data) => {
      const updated = await api("/admin/users/" + account.id, "PATCH", data);
      if (updated.id === user.id) showAccount(updated);
      await render();
    });
    row.append(form);
    panel.querySelector(".users-list").append(row);
  }
  onSubmit(panel.querySelector(".panel:last-child form"), async (data) => {
    await api("/admin/users", "POST", data);
    await render();
  });
  return panel;
}

async function render() {
  if (!user) return;
  const version = ++renderVersion;
  let page = location.hash.slice(1);
  if (page !== "archive" && !(page === "users" && user.role === "admin")) page = "board";
  $("#page-title").textContent = { board: "Доска команды", archive: "Архив задач", users: "Пользователи" }[page];
  $("#new-task").hidden = page !== "board";
  for (const link of $("#navigation").querySelectorAll("a")) {
    if (link.hash === "#" + page) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  content.replaceChildren(element("p", "Загрузка…", "empty"));
  $("#page-error").textContent = "";
  try {
    const view = page === "users"
      ? userPanel(await api("/admin/users"))
      : taskBoard(await api("/tasks?archived=" + (page === "archive")), page === "archive");
    if (version === renderVersion) content.replaceChildren(view);
  } catch (error) {
    if (version === renderVersion) {
      content.replaceChildren();
      $("#page-error").textContent = error.message;
    }
  }
}

function showComments(comments) {
  $("#comments").replaceChildren(...comments.map((comment) => {
    const block = element("article", "", "comment");
    block.append(element("div", comment.author, "comment-meta"), element("p", comment.text));
    return block;
  }));
  if (!comments.length) $("#comments").append(element("p", "Комментариев пока нет.", "empty"));
}

async function showTask(id) {
  const form = $("#task-form");
  const commentForm = $("#comment-form");
  const [accounts, task] = await Promise.all([api("/users"), id ? api("/tasks/" + id) : null]);
  openTask = task?.id;
  form.reset();
  commentForm.reset();
  for (const feedback of dialog.querySelectorAll(".error")) feedback.textContent = "";
  $("#task-heading").textContent = task?.archived ? "Архивная задача" : task ? "Карточка задачи" : "Новая задача";
  selectOptions(form.elements.assignee_id, accounts.map(({ id, login }) => [id, login]), task?.assignee_id ?? user.id);
  if (task) {
    for (const name of ["title", "description", "due_date"]) form.elements[name].value = task[name];
    showComments(task.comments);
  }
  $("#task-fields").disabled = !!task?.archived;
  $("#save-task").hidden = !!task?.archived;
  $("#comments-section").hidden = !task;
  commentForm.hidden = !!task?.archived;
  dialog.showModal();
}

onSubmit($("#login-form"), async (data) => {
  const account = await api("/login", "POST", data);
  $("#login-form").reset();
  showAccount(account);
  await render();
});
onSubmit($("#task-form"), async (data) => {
  data.assignee_id = Number(data.assignee_id);
  await api(openTask ? "/tasks/" + openTask : "/tasks", openTask ? "PATCH" : "POST", data);
  dialog.close();
  await render();
});
onSubmit($("#comment-form"), async (data) => {
  const id = openTask;
  const task = await api("/tasks/" + id + "/comments", "POST", data);
  if (dialog.open && openTask === id) {
    $("#comment-form").reset();
    showComments(task.comments);
  }
});
$("#new-task").onclick = () => action($("#new-task"), $("#page-error"), () => showTask());
$("#close-task").onclick = () => dialog.close();
$("#logout").onclick = () => action($("#logout"), $("#page-error"), async () => {
  await api("/logout", "POST");
  showAccount(null);
  $("#login-form").elements.login.focus();
});
window.addEventListener("hashchange", render);
try {
  const account = await api("/me");
  showAccount(account);
  await render();
} catch (error) {
  showAccount(null);
  if (error.message !== "Войдите в систему") $("#page-error").textContent = error.message;
}
