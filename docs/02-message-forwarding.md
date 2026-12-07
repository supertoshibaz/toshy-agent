# 02. Пересылка сообщений: только копирование, «перенос» удаляем

Приоритет: **P0** (потеря сообщений и постоянные ошибки при пересылке).

## 1. Симптомы

1. Пересылка сообщения в другую сессию или ветку → ошибка
   «Не удалось переслать сообщение: …» / «История изменилась. Повторите пересылку.».
2. Либо сообщения **исчезают из исходной сессии** и в целевой не появляются.
3. В интерфейсе рядом стоят две почти одинаковые кнопки: «Переслать» (копия) и
   «Перенести в другую или новую сессию» (удаляет из источника).

## 2. Решение пользователя (окончательное)

**Механику «перенести» убираем полностью. Остаётся только копирование.**
Источник при пересылке не изменяется никогда. Приёмник — любая сессия и любая ветка
(включая ветку той же сессии и «новый чат»).

## 3. Как это устроено сейчас

Два независимых механизма:

| | Копирование | Перенос |
|---|---|---|
| Ядро | `core/message_transfer.py::forward_messages` | `core/message_transfer.py::move_selection` |
| HTTP | `POST /v1/sessions/{id}/messages/forward` (`app.py`) | `POST /v1/sessions/{id}/messages/move-selection` (`app.py`) |
| Клиент UI | `ui/core_bridge/session_client.py::forward_messages` | `ui/core_bridge/session_client.py::move_selection` |
| UI | кнопка «Переслать» на сообщении: `ui/views/chat_presentation.py` (`MessageActions.forward`) → `ui/views/chat_selection.py::MessageSelection.forward_turn` / `_forward_to` | кнопки `▣` и `↗` в тулбаре выделения: `ui/views/chat_selection.py` (`choose_session`, `choose_branch`, `move`) |

Важные детали текущего кода:

* `forward_messages` **запрещает** пересылку внутри одной сессии:
  `if manager.storage(src).path == manager.storage(dst).path: raise ValueError('Выберите другой чат')`
  → пересылка в другую ветку той же сессии невозможна.
* UI **всегда** передаёт `destination_branch='main'` (значение по умолчанию в
  `session_client.forward_messages`) → в целевую сессию сообщения попадают в `main`,
  даже если пользователь смотрит другую ветку (выглядит как «перенёс, а там пусто»).
* `forward_messages` требует **точного** совпадения снапшота UI с хранилищем:
  `_comparison(...) != _comparison(snapshot)` → `StaleConversation` → HTTP 409.
  `_comparison` снимает только 4 служебных ключа (`REQUEST_MEMORY`, `module_context`,
  `requested_resources`, `RETAINED_NOTES`), остальное — включая реконструированные
  `run_segments`, `chat_pinned`, `run_state` — сравнивается как есть. Любое косметическое
  расхождение реконструкции UI и хранилища даёт 409.
* Перед передачей UI вызывает `chat._sync_session_to_disk(allow_truncate=True)`
  (`ui/views/chat_selection.py`, в `_forward_to` и в `move`). Это **единственные** места в
  приложении, где UI разрешает усечение истории на диске: в API `allow_truncate` отключает
  защиту `AnswerLoss` (`app.py`, обработчик `PUT /v1/sessions/{id}/messages`). При
  пагинированной истории (страницы по 10 сообщений, `ui/tab_memory.py → sessions.page_size`)
  короткий снапшот UI реально урезает ветку — это и есть «сообщения исчезли».
* `move_selection` по определению удаляет сообщения из источника и содержит сложный
  rollback-код (запись в приёмник → запись в источник → восстановление при ошибке).

## 4. Что менять (пошагово)

### Шаг 1. Удалить механику переноса

1. `core/message_transfer.py`: удалить функцию `move_selection` целиком. Оставить
   `forward_messages`, `StaleConversation`, `_normalize`, `_comparison`, `_restore_hidden`.
   После удаления проверить неиспользуемые импорты (`datetime`, `shutil` нужны forward-у —
   сверить фактическое использование).
2. `app.py`: удалить endpoint-функцию `move_selected_messages_api`
   (`@app.post("/v1/sessions/{session_id}/messages/move-selection")`) и её импорт
   `from core.message_transfer import move_selection, StaleConversation`.
3. `ui/core_bridge/session_client.py`: удалить метод `move_selection`.
4. `ui/views/chat_selection.py`: удалить `choose_session`, `choose_branch`, `move`, а также
   кнопки `▣` и `↗` из тулбара выделения (массив кнопок в районе строк 310–320:
   `('⌫', …), ('T', …), ('MD', …), ('↗', …), ('▣', …), ('×', …)`).
   Ветвление из сообщения остаётся отдельным действием через actions bar
   (`turn.create_branch_requested`, кнопка `branch`) — его не трогать.

### Шаг 2. Добавить «Переслать выделенное»

Сейчас у выделения был только «перенос». После его удаления нужен путь копирования набора:

* в `ui/views/chat_selection.py` добавить `forward_selection()`:
  * `snapshot, _ = self.chat._snapshot_turn_messages(include_prefix=True)`;
  * `selected, _ = self.chat._snapshot_turn_messages([turn for turn in self.turns() if turn in self.selected])`;
  * диалог выбора приёмника (см. шаг 4), затем вызов
    `self.chat.session_manager.forward_messages(source, branch=branch, snapshot=snapshot, selected=selected, destination_session=target, destination_branch=dest_branch)`;
* кнопка в тулбаре выделения: иконка `forward` (алиас уже есть в `ui/icons.py`:
  `'forward':'corner-up-right'`), tooltip — новый i18n-ключ
  `ui.caption.forward_selection_<hash>` («Переслать выделенное»);
* поведение по завершении: пометить кэш приёмника устаревшим
  (`chat._session_cache[(sid, branch)]['stale'] = True`), эмитить `event_bus.sessions_updated`,
  показать inline-notice. Выделение **не снимать** и ничего не удалять из UI.

### Шаг 3. Убрать `allow_truncate=True` из пересылки

В `ui/views/chat_selection.py` в путях пересылки заменить
`chat._sync_session_to_disk(allow_truncate=True)` на `chat._sync_session_to_disk()`
(или не вызывать вовсе — `forward_messages` читает источник из хранилища).
После правки `grep -rn "allow_truncate=True" ui/` не должен находить совпадений —
флаг остаётся только у API как возможность, но UI его не использует.

Причина: копирование не требует усечения, а при пагинированной истории короткий снапшот
урезает источник (потеря данных).

### Шаг 4. Разрешить пересылку в любую ветку и дать выбор приёмника в UI

`core/message_transfer.py::forward_messages`:

* вместо сравнения путей БД сравнивать пару:

```python
same_target = (manager.storage(src).path == manager.storage(dst).path
               and manager.clean_branch_name(branch) == manager.clean_branch_name(destination_branch))
if same_target:
    raise ValueError('Выберите другой чат или другую ветку')
```

* `destination_branch` нормализуется через `clean_branch_name` (уже есть);
* приёмник обязан существовать (`has_branch`) — ошибка остаётся осмысленной.

UI (`ui/views/chat_selection.py`): диалог выбора приёмника должен возвращать **пару**
(сессия, ветка), а не только сессию. Минимальный вариант без нового виджета:
двухшаговый `inline.choose_item` — сначала сессия (включая «+ Новый чат»), затем по списку
веток выбранной сессии (`session_manager.list_branches` или данные каталога
`app_state` — у сессий в каталоге есть поле `branches`). Для «+ Новая ветка здесь»:
сначала `POST /v1/sessions/{id}/branches/create`, затем пересылка в созданную ветку.

### Шаг 5. Ослабить проверку снапшота

`core/message_transfer.py`: сравнение «история изменилась» должно опираться на
**идентичность сообщений**, а не на байт-равенство реконструкции:

* собрать `ids_expected = [kwargs.get(CHAT_ID) for msg in snapshot]` и
  `ids_actual` — то же для загруженной ветки;
* считать устаревшим только если различается **последовательность `chat_id`**
  (или количество сообщений). Косметические различия `run_segments`/`chat_pinned`/`run_state`
  игнорировать.

Причина: 409 «История изменилась» сейчас возникает даже когда пользователь ничего не менял.

### Шаг 6. Убрать лишние i18n-ключи и проверить блокировки

* После удаления move в `ui/views/chat_selection.py` не остаётся ссылок на ключи
  `ui.caption.011a08061892` («Перенести в другую или новую сессию»),
  `ui.caption.af3c8b07b6a6` («Не удалось перенести сообщения: »). Проверить `grep` по
  `ui/` — если ключи больше нигде не используются, удалить из `en.json` и `ru.json`
  (необязательно, но уменьшает мусор).
* Блокировки при активной генерации (HTTP 409 «Сессия выполняет запрос») сохранить:
  проверка `chat.current_worker.isRunning()` в `forward_turn`, проверка `lock.locked()`
  в `app.py`.

## 5. Инварианты

* Источник при пересылке не изменяется ни при каких ошибках.
* Приёмник получает сообщения **в конец** ветки; существующие не перезаписываются.
* Вложения копируются в каталог приёмника (существующий код в `forward_messages`).
* Пересылка в тот же чат в ту же ветку запрещена (бессмысленна).
* Копии сообщений не становятся «живыми» tool-вызовами: у копий обнуляются
  `tool_calls`/`invalid_tool_calls` (уже реализовано — не ломать).

## 6. Проверка

```bash
python -m py_compile core/message_transfer.py app.py ui/core_bridge/session_client.py ui/views/chat_selection.py
grep -rn "move_selection" --include=*.py .          # пусто
grep -rn "move-selection" --include=*.py .          # пусто
grep -rn "allow_truncate=True" ui/                  # пусто
grep -rn "011a08061892\|af3c8b07b6a6" ui/           # пусто, если ключи удалены
python -m json.tool ui/i18n/locales/ru.json >/dev/null && python -m json.tool ui/i18n/locales/en.json >/dev/null
```

## 7. Критерии приёмки

1. Пересылка одного сообщения и выделенного набора работает в другую сессию и в другую
   ветку (в т.ч. в ветку той же сессии).
2. После пересылки в источнике **ровно то же**, что было.
3. Ошибка «История изменилась» больше не появляется без реального изменения истории.
4. Кнопки «Перенести» в интерфейсе нет; никаких удалений при пересылке не происходит.
