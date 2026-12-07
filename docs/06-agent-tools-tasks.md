# 06. Инструменты агента: задачи и обновление их статусов

Категория: **инструменты агента** (задачи).
Приоритет: P1.

Внутри категории две связанные правки. **Порядок строгий: сначала 1, потом 2.**

1. Инструмент обновления статусов должен работать всегда + новый инструмент `list_tasks`
   (иначе модель не знает id задач).
2. Убрать автоматическое подмешивание списка задач в контекст модели.

Причина порядка: правка 2 убирает единственный автоматический источник списка задач, поэтому
до неё модель должна получить возможность читать список явно (правка 1). Если сделать
наоборот, модель останется без id и начнёт их придумывать.

---

## 0. Контекст: как устроены задачи в Toshy

* Хранилище: задачи ветки, JSON-состояние на сессию/ветку (`core/session_manager.py`:
  `get_tasks_state`, `add_tasks`, `apply_task_statuses`, `apply_task_status_report`,
  внутренние `_load_tasks_state` / `_save_tasks_state`).
* Структура задачи: `{id, text, status: 'in_progress'|'completed', created_at, updated_at}`;
  состояние ветки дополнительно хранит `dirty`, `report_count`, `checked_request`.
* Инструменты:
  * `create_tasks` — `modules/system/task_manager/__init__.py::CreateTasksTool` (только
    добавляет задачи);
  * `report_task_statuses` — `core/system_tools.py::ReportTaskStatusesTool` (регистрируется
    в `core/graph.py` через `registry.register_core_tool(...)`).
* Ветка — обязательная часть: задачи принадлежат **ветке сессии**, а не сессии целиком.
  Работа с чужой веткой запрещена (контекст передаёт `context.branch`).
* UI: панель задач и кнопка «Проверка статусов» (`ui/task_status.py`,
  `ui/views/projects_view.py`, `ui/widgets/tasks_widget.py`).

---

## 1. Статусы задач доступны всегда + инструмент `list_tasks`

### 1.1 Проблема

Сейчас модель может отчитаться о статусах задач **только** в специальном режиме «Проверка
статусов задач» (кнопка интерфейса). В обычной работе инструмент отвечает:
`System Error: … only valid during an explicit task-status check started by the application.
Do not use it in ordinary conversation.` — и модель не может отметить выполненную задачу.

Нужно:

1. `report_task_statuses` доступен в любой момент.
2. Модель может узнать id задач — добавляется инструмент **`list_tasks`**.
3. Валидация отчёта — по **актуальному** состоянию ветки, а не по списку id из интерфейса.
4. Формулировку успешного ответа **не менять** (по её префиксу UI понимает, что статусы обновлены).
5. Описание инструмента переписать: убрать запрет «не вызывать в обычной беседе».

### 1.2 Как устроено сейчас

`core/system_tools.py::ReportTaskStatusesTool`:

* схема: `tasks: [{id, completed: bool, comment: str}]`, `minItems: 1`;
* гейты в `execute()`:

```python
if not context.session_id:
    return "System Error: report_task_statuses requires an active saved session."
if not context.task_status_check or not context.task_status_expected_ids:
    return ("System Error: report_task_statuses is only valid during an explicit task-status check "
            "started by the application. Do not use it in ordinary conversation.")
```

* запись: `SessionManager.apply_task_status_report(session_id, tasks, expected_ids, branch=...)`;
* успешный ответ (префикс важен для UI):
  `System: Task status report accepted atomically for N task(s). …`;
* отказ: `System Error: task status report was rejected … Reason: …`.

Контекст: `core/context.py` — поля `task_status_check: bool`,
`task_status_expected_ids: Tuple[str, ...]`.

**Режим «Проверка статусов» (остаётся как есть):**

* UI: `ui/task_status.py::run_task_status_check` →
  `client.run_chat_message(..., additional_kwargs={task_status_check: True, task_status_refresh: True, task_status_task_ids: [...]})`;
* ядро (`app.py`, обработчик chat-completions, район `task_status_refresh`) подменяет текст
  user-сообщения на `core/task_review.py::build_task_status_prompt(current_tasks)` и заполняет
  `context.task_status_expected_ids`;
* UI считает проверку удавшейся по росту `report_count` / отсутствию `in_progress`
  (`ui/task_status.py`) и по флагу `worker.task_status_report_success`, который выставляется
  по префиксу `System: Task status report accepted atomically`
  (`ui/core_bridge/chat_client.py`, район 274–282).

**Валидация** — `core/session_manager.py::apply_task_status_report(session_id, reports, expected_ids, branch)`:

* `expected` = de-дублированный `expected_ids`; пусто → отказ «No task IDs were authorized…»;
* все `expected` должны существовать и быть **`in_progress`**;
* отчёт без дубликатов; `completed` строго bool; `completed=false` ⇒ непустой comment;
  `completed=true` ⇒ пустой comment;
* запись атомарная, увеличивается `report_count`, возвращается `{success, updated, incomplete, state}`.

### 1.3 Правки

**Шаг 1. Новый инструмент `list_tasks`** (`modules/system/task_manager/__init__.py`):

```python
class ListTasksTool(BaseTool):
    def __init__(self):
        super().__init__(
            name="list_tasks",
            description=(
                "Read the task list of the current branch. Returns every task with its id, status "
                "(in_progress or completed), text and updated_at. Call it before reporting task "
                "statuses so you use exact task ids; do not guess ids."
            ),
            args_schema={"type": "object", "properties": {}, "additionalProperties": False},
        )
        self.sessions = SessionManager(sessions_dir=str(APP_PATHS.sessions))

    async def execute(self, **kwargs) -> str:
        context = get_execution_context()
        if not context.session_id:
            return "System Error: list_tasks requires an active saved session."
        state = await asyncio.to_thread(self.sessions.get_tasks_state,
                                        context.session_id, context.branch)
        tasks = state.get("tasks") or []
        if not tasks:
            return "System: The task list of this branch is empty."
        rows = [f"- [{t.get('id')}] ({t.get('status')}) {t.get('text')}" for t in tasks]
        active = sum(1 for t in tasks if t.get("status") == "in_progress")
        return ("System: Task list of branch '" + str(context.branch) + "' (" +
                str(active) + " in progress, " + str(len(tasks)) + " total):\n" + "\n".join(rows))
```

Зарегистрировать в `Module.get_tools()` рядом с `CreateTasksTool`.

**Шаг 2. Снять гейт с `report_task_statuses`** (`core/system_tools.py`):

* убрать проверку `if not context.task_status_check or not context.task_status_expected_ids`;
* оставить проверку `session_id`;
* ожидаемые id брать из актуального состояния:

```python
state = await asyncio.to_thread(self.sessions.get_tasks_state, context.session_id, context.branch)
derived = [str(t.get("id")) for t in (state.get("tasks") or [])
           if str(t.get("status") or "") == "in_progress"]
expected_ids = list(context.task_status_expected_ids) or derived
if not expected_ids:
    return ("System: This branch has no tasks in progress. Nothing to report; "
            "do not call this tool again for this turn.")
```

Приоритет UI-списка (`context.task_status_expected_ids`) сохраняется для режима проверки —
это даёт точную диагностику несовпадений.

**Шаг 3. Валидацию не менять по существу** — `apply_task_status_report` уже реализует нужные
правила (см. 1.2). Проверить только, что пустой `expected` не возникает (шаг 2 это гарантирует)
и что правило «незавершённая задача обязана иметь comment» работает.

**Шаг 4. Формулировки ответа не менять.** `System: Task status report accepted atomically …`
распознаётся в `ui/core_bridge/chat_client.py` по префиксу. Любая правка текста сломает
индикацию в UI и логику `report_count`.

**Шаг 5. Переписать описание инструмента** (`ReportTaskStatusesTool.__init__`):

* убрать: «ONLY when the user message explicitly asks you to check/update task statuses»,
  «Do not call this tool during ordinary conversation or ordinary work»;
* добавить: «Call it whenever you finish part of the work: mark only fully finished tasks as
  completed and always explain what remains for unfinished ones. Use exact ids from `list_tasks`
  or from the `create_tasks` result; never invent ids. Report every task that is `in_progress`
  exactly once.»

### 1.4 Локальные инварианты

* `create_tasks` поведение не меняет (только добавление задач).
* Режим «Проверка статусов» из UI продолжает работать: та же подмена prompt, тот же
  `report_count`, тот же признак успеха.
* Запись статусов атомарна; отчёт с задачами «не из списка» или дублями отклоняется.
* Без `session_id` инструмент ничего не пишет.

---

## 2. Убрать автоматическое подмешивание списка задач в контекст

### 2.1 Проблема

На **каждом** запросе к модели модуль задач добавляет в контекст блок:

```
The task list belongs only to the current branch (main). Tasks mentioned in inherited
conversation history belong to other branches unless listed here. Current task list:
[{"id": "...", "text": "...", "status": "in_progress", ...}, ...]
```

Последствия:

1. Модель видит список как «служебный контекст» и путается: в размышлениях может написать,
   что «пользователь снова прислал список задач», хотя пользователь ничего не присылал.
2. Тратится контекст: сериализуется **весь** список, включая выполненные задачи, сырым JSON,
   на каждом запросе и шаге.
3. Дублирование с новым `list_tasks` (раздел 1).

Решение пользователя: **автоматического дублирования списка задач в контексте быть не должно**.

### 2.2 Как устроено

`modules/system/task_manager/__init__.py::Module.get_model_context(context, messages, tools, *, preview=False)`:

```python
async def get_model_context(self, context, messages, tools, *, preview=False):
    if not context.session_id:
        return []
    state = await asyncio.to_thread(self._tools[0].sessions.get_tasks_state,
                                    context.session_id, context.branch)
    return ['The task list belongs only to the current branch (' + context.branch + '). '
            'Tasks mentioned in inherited conversation history belong to other branches unless listed here. '
            'Current task list:\n' + json.dumps(state['tasks'], ensure_ascii=False)]
```

Хук вызывается централизованно: `core/registry.py` (район 680) при сборке контекста, для
каждого загруженного модуля (`preview=True` — предпросмотр контекста).

Другие модули тоже реализуют `get_model_context` (`modules/system/terminal_sandbox/__init__.py`,
`modules/pipelines/package_module.py`) — их **не трогать**.

`Module.get_system_prompt_addon()` в том же файле — отдельный механизм (системный промпт),
его оставляем, но синхронизируем формулировки (шаг 3).

### 2.3 Правки

**Шаг 1. Отключить блок** (заменить метод заглушкой):

```python
async def get_model_context(self, context, messages, tools, *, preview=False):
    """The task list is no longer injected into the model context.

    The model reads it explicitly via the list_tasks tool; create_tasks returns created ids.
    """
    return []
```

Удалить ставшие ненужными импорты (`json`, `asyncio`) в этом файле, если они больше нигде
не используются (`grep -n "json\.\|asyncio\." modules/system/task_manager/__init__.py`).

**Шаг 2. Проверить, что никто не зависит от блока:**

```bash
grep -rn "belongs only to the current branch" --include=*.py .    # пусто
grep -rn "Current task list" --include=*.py .                     # пусто
grep -rn "get_model_context" --include=*.py core modules          # остались другие модули
```

В `ui/` парсеров этого блока быть не должно (проверяется тем же grep).

**Шаг 3. Синхронизировать системный промпт модуля.** В `get_system_prompt_addon()`:

* не должно быть ссылок на «список уже передан в контексте»;
* добавить фразу: «Use `list_tasks` when you need current ids and statuses; use `create_tasks`
  to append new work.»

Без этого модель после удаления блока начнёт придумывать id.

**Шаг 4. `create_tasks` должен возвращать id** (компенсация исчезнувшего блока).
В `CreateTasksTool.execute` к тексту успеха добавить:
`"; ids: " + ", ".join(str(t['id']) for t in created)`.

**Шаг 5. Проверить предпросмотр контекста.** При `preview=True` блок задач тоже появляться не
должен; если предпросмотр кэширует результат — убедиться, что кэш инвалидируется.

### 2.4 Локальные инварианты

* Задачи продолжают храниться в сессии и отдаваться каталогу (`tasks`/`tasks_dirty` в
  построении каталога `core/session_manager.py`) — панель задач в UI не ломать.
* `create_tasks` и `list_tasks` работают (раздел 1).
* `get_system_prompt_addon` остаётся (иначе модель перестанет создавать задачи).
* Другие `get_model_context` не затрагиваются.

---

## 3. Проверка (команды)

```bash
python -m py_compile core/system_tools.py modules/system/task_manager/__init__.py core/session_manager.py app.py
grep -rn "only valid during an explicit task-status check" -r core modules    # пусто
grep -rn "belongs only to the current branch\|Current task list" --include=*.py .  # пусто
grep -n "list_tasks" -r core modules ui | head
grep -n "Task status report accepted atomically" -r core ui | head
```

## 4. Ручная приёмка (выполняет пользователь)

**Раздел 1** (обычный чат, без кнопки проверки):
1. «Создай задачи A и B» → `create_tasks`, задачи появились (в ответе видны id).
2. «Сделай A и отметь статус» → модель вызывает `list_tasks` (или помнит id), затем
   `report_task_statuses`; панель задач: A выполнена, B в работе.
3. Отчёт без comment для незавершённой задачи → инструмент отклоняет и просит исправить.
4. Кнопка «Проверка статусов задач» в проектах работает как раньше.

**Раздел 2**:
1. Создать задачи, отправить обычный запрос → в предпросмотре контекста блока задач нет.
2. «Какие задачи в работе?» → модель вызывает `list_tasks`.
3. Панель задач и режим проверки не изменились.

## 5. Критерии приёмки категории

1. В обычном чате модель может обновлять статусы задач.
2. Id берутся из `list_tasks`/`create_tasks`, а не придумываются.
3. В контексте модели нет автоматического списка задач (ни в обычном запросе, ни в предпросмотре).
4. Режим «Проверка статусов», `report_count` и индикация успеха в UI не сломаны.
