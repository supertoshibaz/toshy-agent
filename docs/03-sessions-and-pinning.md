# 03. Закрепление сессий и веток

Приоритет: **P2** (новая функциональность, не блокирует остальное).

## 1. Что нужно получить

1. У сессии и у ветки есть состояние «закреплено».
2. Закреплённые элементы показываются **в начале своего места**:
   * закреплённая сессия — в начале своей папки/проекта, **вместе со всеми своими ветками**
     (ветки едут вместе с сессией, порядок веток не меняется);
   * закреплённая ветка — в начале списка веток **внутри** своей сессии, из сессии не «выпрыгивает».
3. Слева от названия закреплённого элемента рисуется значок закрепления
   (`ui/assets/tabler/pin.svg`, тот же, что на кнопке закрепления сообщения в чате).
   Значок **не сдвигает** названия у незакреплённых элементов.
4. Пункт «Закрепить» / «Открепить» в контекстном меню. Мест два:
   виджет сессий (боковая панель) и спейс проектов.
5. Состояние сохраняется в ядре (переживает перезапуск) и синхронизируется между двумя
   местами списка.

## 2. Как это устроено сейчас (важный контекст)

### Дерево сессий

* `ui/widgets/sessions_widget.py` — виджет боковой панели. Дерево `SidebarProjectTree`
  (`QTreeWidget`, одна колонка, заголовок скрыт). Заполняется в `refresh_sessions(snapshot)`:
  сначала папки (`add_folder`), затем сессии, затем ветки как дочерние элементы сессии.
* Сортировка сейчас: `sorted(snapshot["sessions"], key=lambda item: str(item.get("session_id","")))`
  — то есть по `session_id`, а не по времени. Это надо учитывать: «в начало» = перед всеми
  остальными в рамках родителя, порядок остальных не меняем.
* Левая сторона строки уже используется: `item.setIcon(0, ui_icon('folder'/'document'/'branch'))`.
  **Важно:** стандартная иконка `QTreeWidgetItem` сдвигает текст, поэтому для пина нельзя
  просто вызвать `setIcon` — нужен либо отдельный отступ, либо делегат.
* Делегат уже установлен: `ui/generation_status.py::SessionStatusCommitDelegate`
  (`self.tree.setItemDelegate(SessionStatusCommitDelegate(self.tree))`,
  `ui/widgets/sessions_widget.py` около строки 160). Логичное место для отрисовки пина —
  этот делегат (нарисовать иконку в отступе слева от текста для всех строк, но рисовать
  сам пин только у закреплённых).
* Контекстное меню: `ui/widgets/sessions_widget.py`, метод `_context_menu` (район 660–760).
  Пункты: Rename → Create/Change/Remove mark → Delete. Пин вставляем рядом с mark.

### Пользовательские метки (готовый образец для копирования подхода)

* Хранятся в metadata **ветки** под ключом `custom_mark` (строка).
* Пишутся через `ui/session_marks.py::SessionMarksController` →
  `SessionApiClient.update_metadata(session_id, {'custom_mark': text}, branch=branch)`
  (HTTP `PATCH /v1/sessions/{id}/metadata`, `app.py::update_session_metadata_api`).
* Отдаются в каталоге: `core/session_manager.py` (построение каталога, район 1230–1320) —
  поле `custom_mark` есть и на уровне сессии (из metadata `main`), и на уровне каждой ветки.
* Кэш в UI: `ui/app_state.py::update_catalog` собирает `session_marks[(session_id, branch)]`.

**Пин делаем по этой же схеме** — новый булев ключ metadata ветки, а не отдельный файл.

### Спейс проектов

* `ui/views/projects_view.py` — второй список сессий (дерево проектов/сессий).
  Список сессий строится около строки 1042 (`for session in sorted(sessions, key=... снова по session_id)`),
  меню элемента — около 1423–1494 (там же обрабатываются `custom_mark`).
* Оба места должны читать одно и то же состояние и обновляться по `event_bus.sessions_updated`.

## 3. Реализация (пошагово)

### Шаг 1. Ядро: хранить и отдавать флаг

`core/session_manager.py`, построение каталога (`build_catalog`-подобная функция, район 1230–1320):

* для ветки: `"pinned": bool(branch_metadata.get('pinned', False))`;
* для ветки `main` и для сессии целиком: `"pinned": bool(main_metadata.get('pinned', False))`.

Ничего больше в ядре не требуется: `update_session_metadata` уже принимает произвольные
ключи metadata (см. `core/session_manager.py::update_session_metadata`) — проверьте, что
`pinned` не вычищается никакой валидацией (если есть allow-list ключей — добавьте `pinned`).

### Шаг 2. UI: кэш состояния

`ui/app_state.py::update_catalog`: рядом с `session_marks` собрать

```python
session_pins[(session_id, 'main')] = bool(item.get('pinned'))
session_pins[(session_id, branch_name)] = bool(branch.get('pinned'))
```

и хранить как `self.session_pins`. Сигнал об окончании обновления у `app_state` уже есть.

### Шаг 3. UI: запись состояния

Новый маленький контроллер по образцу `ui/session_marks.py` (или расширить его):

```python
client.update_metadata(session_id, {'pinned': True/False}, branch=branch)
→ по успеху: event_bus.sessions_updated.emit()
```

Через `AsyncRunner`, не блокируя UI. Ошибки — `MessageBox.warning`, как в `session_marks`.

### Шаг 4. UI: сортировка в двух местах

`sessions_widget.py::refresh_sessions`:

* сессии внутри родителя: сначала `pinned`, затем остальные в прежнем порядке.
  Реализация: `sorted(items, key=lambda it: (0 if it.get('pinned') else 1, str(it.get('session_id',''))))`
  — но так как текущий порядок и так по `session_id`, ключ можно оставить как есть и лишь
  добавить первичный признак;
* ветки внутри сессии: аналогично по `branch.get('pinned')`.

`projects_view.py` — те же правила для его списка.

Требование «ветки едут вместе с сессией» выполняется автоматически: ветки — дочерние
элементы сессии, отдельной сортировки между сессиями у них нет.

### Шаг 5. UI: значок без сдвига текста

Нельзя: `item.setIcon(0, ui_icon('pin'))` — сдвинет название.

Варианты (выбрать один, предпочтителен первый):

1. **Делегат.** В `SessionStatusCommitDelegate` (или в новый делегат, установленный на
   `SidebarProjectTree`) в `paint()`:
   * вычислить `rect = option.rect`;
   * если `bool((index.data(Qt.UserRole) or {}).get('pinned'))` — нарисовать иконку
     `ui.icons.paint(painter, QRectF(x, y, 12, 12), 'pin', enabled=True)` в узком отступе
     слева от текста;
   * отступ зарезервировать **для всех** строк одинаковой ширины (например 14 px),
     вычтя его из области текста через `option.rect.adjusted(...)` перед вызовом
     `super().paint(...)`. Так названия не «прыгают».
2. Отдельная нулевая колонка фиксированной ширины под иконку, текст — в первой колонке.
   Минус: надо переписать все обращения к `item.data(0, ...)`/`setText(0, ...)`.

Данные для делегата: в `refresh_sessions` при создании элемента кладите `pinned` в
`item.setData(0, Qt.UserRole, {..., "pinned": bool(...)})` — делегат прочитает оттуда.

### Шаг 6. UI: пункты меню

`sessions_widget.py::_context_menu` (и аналогичное место в `projects_view.py`):

```python
pinned = bool(app_state.session_pins.get((session_id, branch)))
pin_action = add_caption_action(menu, 'addAction',
    tr('ui.sessions_marks.pin_branch_<hash>') if not pinned else tr('ui.sessions_marks.unpin_branch_<hash>'))
```

Порядок пунктов: Rename → Pin/Unpin → Create/Change/Remove mark → Delete.
Действие — через контроллер из шага 3, затем `sessions_updated`.

Отдельно: при закреплении **сессии** ставим флаг ветке `main`
(`branch='main'`), при закреплении ветки — её собственной ветке.

### Шаг 7. i18n

Добавить ключи в `ui/i18n/locales/en.json` и `ru.json` (одинаковые ключи):

* `ui.sessions_marks.pin_session_<hash>` — «Закрепить сессию» / “Pin session”
* `ui.sessions_marks.unpin_session_<hash>` — «Открепить сессию» / “Unpin session”
* `ui.sessions_marks.pin_branch_<hash>` — «Закрепить ветку» / “Pin branch”
* `ui.sessions_marks.unpin_branch_<hash>` — «Открепить ветку» / “Unpin branch”

## 4. Инварианты

* Порядок незакреплённых элементов не меняется.
* Drag&drop сессий между папками (`SidebarProjectTree.dropEvent`) продолжает работать и
  не сбрасывает флаг `pinned` (флаг лежит в metadata, а не в порядке дерева).
* Закрепление не влияет на «активную» подсветку (`_update_highlight`), на метки (`custom_mark`)
  и на счётчики сообщений.
* Иконка берётся из темы (`ui.icons.paint`/`set_icon`), никаких хардкод-цветов.

## 5. Проверка

```bash
python -m py_compile core/session_manager.py ui/widgets/sessions_widget.py ui/views/projects_view.py ui/app_state.py
grep -rn "\"pinned\"\|'pinned'" core ui | head -30
python -m json.tool ui/i18n/locales/ru.json >/dev/null && python -m json.tool ui/i18n/locales/en.json >/dev/null
```

Ручная проверка (пользователь): закрепить сессию в папке с несколькими сессиями → она первая,
её ветки на месте; перезапуск приложения → закрепление сохранилось; закрепить ветку →
она первая среди веток, сессия на месте.

## 6. Критерии приёмки

1. Флаг переживает перезапуск (лежит в metadata ветки, читается каталогом).
2. Закреплённые сессии/ветки стоят первыми в своих родителях.
3. Иконка видна только у закреплённых и не сдвигает названия остальных.
4. Состояние одинаково в боковой панели и в спейсе проектов.
