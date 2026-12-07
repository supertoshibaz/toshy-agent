# 01. Профиль модели «залипает» за запуском и за сессией

Приоритет: **P0** (ломает работу после любой ошибки провайдера).

## 1. Симптомы (как воспроизводит пользователь)

1. Запрос упирается в лимит токенов/квоту API → в чате появляется ошибка.
2. Пользователь переключает профиль модели в панели ввода (кнопка «API»).
3. Следующая попытка («Продолжить» у прерванного ответа, либо обычная отправка) снова
   падает с **той же** ошибкой старого профиля.
4. Пользователь удаляет старый профиль в `Startup → API` → теперь ошибка «профиль не найден»
   (`Model profile is unavailable…` / tooltip «Профиль удалён или не настроен»).
5. Если «перегенерировать весь запрос» целиком (новый запуск, не «Продолжить») — всё работает.

## 2. Как это устроено (обязательно прочитать перед правкой)

Профиль — запись в `config.yaml → model_api.connections[]`; профиль по умолчанию —
`model_api.selected`. Чтение/валидация/ключи — `core/model_connections.py`
(`load_settings`, `_settings_from_config`, `validate_connection`, `snapshot`).

Жизненный цикл профиля при генерации:

1. Сессия хранит выбранный профиль в **metadata ветки** (`model_profile_id`).
   Запись при переключении: `ui/views/chat_view.py` → `_model_profile_selected()` →
   `SessionApiClient.update_metadata(session, {"model_profile_id": ...}, branch=...)`.
   Чтение при открытии сессии: `ui/views/chat_view.py` → `_apply_session_metadata()` →
   `self.model_selector.set_profile(metadata.get("model_profile_id", ""))`.
2. Старт запроса (`app.py`, обработчик chat-completions, окрестности `resume_run_id` /
   `ExecutionContext.create`): `profile_id = body.get('model_profile_id', metadata.get(...))`,
   затем **заморозка**: `frozen_profile_id = profile_id or load_settings().selected`,
   он пишется в `metadata` и в `ExecutionContext.model_profile_id`.
3. Этот же профиль **журналируется в чекпоинт запуска** (`core/chat_runs.py`, поле
   `model_profile_id` в снапшоте запуска).
4. Возобновление («Продолжить»):
   * UI: `ui/views/chat_view.py` → `_resume_chat_turn()` ставит
     `worker.resume_model_profile_id = state['model_profile_id']` (из `run_state` сообщения);
   * `ui/core_bridge/chat_client.py` → `profile_id = self.resume_model_profile_id or self.model_profile_id or load_settings().selected`;
   * ядро при `resume_run_id` перетирает контекст профилем из чекпоинта:
     `model_profile_id=previous.get('model_profile_id', frozen_profile_id)`.
5. Проверка существования профиля выполняется лениво, при обращении к модели:
   `core/model_connections.py::snapshot(...)` — если `id` нет в `connections`, бросается
   `ValueError('Model profile is unavailable. Select a profile in chat or configure a default profile in API settings.')`.
6. UI при отсутствующем профиле: `ui/widgets/model_selector.py::refresh()` показывает
   tooltip «Профиль удалён или не настроен. Откройте Startup → API.»
   (`ui/i18n/locales/ru.json` → `ui.caption.ab174087f0e6`), **но**
   `resolved_profile_id()` продолжает возвращать мёртвый `id` (`self.selected` не сбрасывается)
   → он уходит в запрос.

## 3. Причина

1. **Возобновление приоритезирует профиль чекпоинта**, поэтому переключение профиля в UI
   не влияет на «Продолжить». Это и есть «залипло за запросом».
2. **Удалённый профиль остаётся в metadata сессии и в `model_selector.selected`**; ничто не
   валидирует его при загрузке сессии и перед запуском → любой следующий запрос в этой
   сессии падает, пока профиль не перевыбран.
3. Перевыбор может быть **молча проигнорирован**: `ui/views/chat_view.py::_confirm_session_model_change`
   в первой строке делает `if self._model_change_pending: return False`; при залипшем флаге
   (предыдущая запись metadata не завершилась) все последующие переключения отбрасываются.
4. Текст ошибки не содержит ни id, ни имени профиля → диагностика невозможна.

## 4. Что менять (пошагово)

### Шаг 1. Валидация профиля в ядре

Файл `core/model_connections.py`. Добавить рядом с `load_settings`/`snapshot`:

```python
def profile_exists(connection_id) -> bool:
    identity = str(connection_id or '')
    if not identity:
        return False
    return any(item.get('id') == identity for item in load_settings()['connections'])


def resolve_profile_id(preferred='') -> str:
    """Valid existing profile: preferred → default selected → ''."""
    identity = str(preferred or '')
    if profile_exists(identity):
        return identity
    selected = str(load_settings().get('selected') or '')
    return selected if profile_exists(selected) else ''
```

Не кэшировать результат между вызовами: `config.yaml` меняется из GUI на лету.

### Шаг 2. Resume не должен падать на удалённом профиле

Файл `app.py`, ветка обработки `body.get('resume_run_id')` (искать `previous = load_checkpoint(...)`,
там же `context = replace(... model_profile_id=previous.get('model_profile_id', frozen_profile_id) ...)`).

Логика:

```python
from core.model_connections import resolve_profile_id
resume_profile = str(previous.get('model_profile_id') or '')
if not resume_profile or not resume_profile == resolve_profile_id(resume_profile):
    resume_profile = frozen_profile_id        # текущий выбор / дефолт
context = replace(context, ..., model_profile_id=resume_profile)
metadata['model_profile_id'] = resume_profile
```

Требование: если профиль чекпоинта **валиден** — используем его (воспроизводимость
возобновления сохраняется). Меняем поведение только для несуществующего профиля.

### Шаг 3. Валидация в UI при загрузке сессии и при выборе

Файл `ui/widgets/model_selector.py`.

* В `resolved_profile_id()` и `refresh()` нормализовать `self.selected`: если он не найден в
  `self.settings['connections']`, вернуть/подставить `self.settings.get('selected')` и
  эмитить `display_changed`, чтобы панель не показывала «мёртвый» профиль.
* Никакой записи в конфиг здесь быть не должно.

Файл `ui/views/chat_view.py` → `_apply_session_metadata()`: после
`self.model_selector.set_profile(metadata.get("model_profile_id", ""))` добавить проверку:

```python
stored = str(metadata.get("model_profile_id") or "")
if stored and stored != self.model_selector.resolved_profile_id():
    # профиль удалён: подставляем дефолт и перезаписываем metadata ветки
    self._session_metadata['model_profile_id'] = self.model_selector.resolved_profile_id()
    self.session_write_runner.submit(lambda: self.session_manager.update_metadata(
        session_id, {"model_profile_id": self.model_selector.resolved_profile_id()},
        branch=active_b))
```

Плюс одно уведомление пользователю (inline notice в чате, не модальное окно) с новым
i18n-ключом, например `ui.caption.profile_fallback_notice_<hash>`:
«Профиль «{v0}» больше не существует, использую «{v1}».»

### Шаг 4. Убрать «тихую потерю» переключения

Файл `ui/views/chat_view.py`, методы `_confirm_session_model_change()` и `_model_profile_selected()`.

Сейчас: `_confirm_session_model_change` возвращает `False`, если висит `_model_change_pending`,
то есть диалог подтверждения не показывается и выбор **молча отбрасывается**.

Требуется:

* если `_model_change_pending` — не отбрасывать выбор, а запомнить последний
  (`self._pending_profile_id = profile_id`) и применить его в `done()`/`failed()` предыдущей записи;
* добавить страховку: `QTimer.singleShot(5000, ...)` снимает `_model_change_pending`, если
  ответ от ядра не пришёл (иначе флаг залипает навсегда);
* диалог «Переключение модели сотрёт старую статистику» (`ui.chat_view.changing_the_model_will_clear_the_cd25`)
  оставить только для реальной смены модели в сессии с историей.

### Шаг 5. Сообщение об ошибке с деталями

Файл `core/model_connections.py::snapshot` — расширить текст ошибки, включив `identity`:

```
Model profile '<id>' is unavailable (deleted or misconfigured).
Select a profile in chat or configure a default profile in API settings.
```

Текст английский (ядро не локализуется) — это норма для проекта.

### Шаг 6. Реакция на удаление профиля

Файл `ui/views/chat_view.py`: подписаться на `event_bus.model_profiles_changed` (сигнал уже
эмитится настройками API). В обработчике: если `self._session_metadata.get('model_profile_id')`
больше не существует — перевести селектор на дефолт и обновить metadata (как в шаге 3), **без**
диалога про сброс статистики.

## 5. Инварианты (что нельзя сломать)

* Возобновление валидного запуска по-прежнему использует профиль чекпоинта.
* Ключи API не попадают в логи/журналы (`core/private_files.py`, `push_runtime_keys`).
* Смена модели в сессии с историей по-прежнему требует подтверждения пользователя.
* Ночь сброса профиля не должна создавать «эхо»: одна сессия — одно уведомление за загрузку.

## 6. Проверка

```bash
python -m py_compile core/model_connections.py app.py ui/widgets/model_selector.py ui/views/chat_view.py
grep -n "resolve_profile_id\|profile_exists" core/model_connections.py app.py
grep -n "_model_change_pending" ui/views/chat_view.py     # должно остаться, но с очередью
grep -rn "Model profile is unavailable" --include=*.py .
python -m json.tool ui/i18n/locales/ru.json >/dev/null && python -m json.tool ui/i18n/locales/en.json >/dev/null
```

Ручная проверка (выполняет пользователь, не агент): сценарий 1–5 из раздела «Симптомы».

## 7. Критерии приёмки

1. После ошибки лимита и переключения профиля «Продолжить» использует **новый** профиль,
   если старый удалён; если старый жив — старый (воспроизводимость).
2. Удаление профиля не приводит к вечной ошибке в уже открытой сессии.
3. Переключение профиля никогда не игнорируется молча.
4. В тексте ошибки видно, какой профиль не найден.
