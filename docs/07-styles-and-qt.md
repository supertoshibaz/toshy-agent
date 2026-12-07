# 07. Стили и Qt: `Could not parse stylesheet of object QLabel(...)` в консоли

Приоритет: **P2** (косметика + реальный баг темизации).

## 1. Симптом

При запуске приложения и при некоторых действиях в консоли появляется пара строк:

```
Could not parse stylesheet of object QLabel(0x5604b6bceb00)
Could not parse stylesheet of object QLabel(0x5604b6bceb00)
```

Тот же адрес дважды — обычно это один и тот же QLabel, которому дважды применили
невалидную таблицу стилей (например, при создании и при повторной укладке).

## 2. Причина

В проекте все стили применяются через `ui/styles/binding.py::apply_style(widget, template)`,
который **подставляет значения темы** вместо токенов `@token@` и переустанавливает QSS при
смене темы.

Найдены ровно два места, где вместо этого вызывается **сырой** `setStyleSheet` со
**неразрешёнными** токенами темы (проверено grep-ом по всему репозиторию):

| Файл | Строка | Код |
|---|---|---|
| `ui/views/chat_view.py` | ~2299 | `self.pipeline_panel_label.setStyleSheet('background:transparent; border:none; color:@text.primary@; font-size:12px;')` |
| `ui/views/chat_view.py` | ~2593 | `hint.setStyleSheet('background:transparent; border:none; color:@text.secondary@; font-size:11px;')` (в `_render_pipeline_pause`, метка создаётся динамически) |

Qt не понимает `@text.primary@` как цвет → «не могу разобрать таблицу стилей» → предупреждение.

Важно: `apply_style` **не** выдаёт такое предупреждение, потому что `ui/themes/colors.py::resolve_values`
заменяет `@token@` на `#rrggbb`. При этом если в шаблоне опечатка в имени токена
(`@text.primry@`), `resolve_values` оставит его как есть — и Qt снова ругнётся. То есть
проверка токенов тоже входит в эту задачу.

## 3. Правки (пошагово)

### Шаг 1. Заменить оба места на `apply_style`

`ui/views/chat_view.py` (район 2296–2300):

```python
self.pipeline_panel_label = QLabel('', self.pipeline_panel)
self.pipeline_panel_label.setWordWrap(True)
self.pipeline_panel_label.setTextFormat(Qt.PlainText)
apply_style(self.pipeline_panel_label,
            "QLabel { background:transparent; border:none; color:@text.primary@; font-size:12px; }")
```

`ui/views/chat_view.py` (район 2588–2594, внутри `_render_pipeline_pause`):

```python
hint = QLabel(description, block)
hint.setWordWrap(True)
hint.setTextFormat(Qt.PlainText)
apply_style(hint,
            "QLabel { background:transparent; border:none; color:@text.secondary@; font-size:11px; }")
```

Импорт `apply_style` в `ui/views/chat_view.py` уже есть (проверить: `grep -n "from ui.styles.binding import" ui/views/chat_view.py`).

Примечание: селектор `QLabel { ... }` в шаблоне не обязателен (можно и просто список
деклараций), но с селектором читаемее и не задевает дочерние виджеты.

### Шаг 2. Убедиться, что «голых» токенов больше нет

```bash
grep -rn "setStyleSheet(" --include=*.py ui modules elements | grep "@"
```

Должно быть пусто. (До правки в выдаче — ровно две строки из шага 1.)

### Шаг 3. Проверить, что все используемые токены существуют в теме

Все токены перечислены в `ui/themes/resources.py`:

* `REQUIRED` — обязательные цвета (`background.window`, `background.panel`, `background.surface`,
  `background.input`, `text.primary`, `text.secondary`, `text.disabled`, `accent.subtle`,
  `accent.primary`, `control.hover`, `control.pressed`, `control.selected`, `control.disabled`,
  `border.subtle`, `border.focus`, `icon.normal`, `icon.active`, `icon.disabled`);
* `METRICS` — `spacing.*`, `radius.*`, `icon.size.*`;
* дополнительно `workspace.background` вычисляется в `ui/themes/colors.py::workspace_background`;
* `@checkmark@` и `@tooltip.background@` — особые плейсхолдеры, которые подставляет только
  глобальный стиль приложения (`ui/styles/theme.py`), в локальных `apply_style` их
  использовать **нельзя**.

Проверка новых/существующих шаблонов:

```bash
grep -rn "apply_style(" --include=*.py ui | wc -l      # сколько мест
grep -rn "@[a-z][a-z.]*@" --include=*.py ui | grep -v "assets" | head -50
```

Если в шаблоне встретился токен, которого нет в списке выше — это опечатка, Qt снова
напечатает предупреждение.

### Шаг 4. Проверить, что виджет не перестилизуется дважды

Причина «двух одинаковых строк с одним адресом» — повторная установка того же (невалидного)
QSS. После перехода на `apply_style` повторная установка безопасна (биндинг хранит шаблон и
применяет его при смене темы), но полезно убедиться, что в `_render_pipeline_pause` метка
`s hint` создаётся заново на каждый рендер, а не переиспользуется с накоплением.

## 4. Инварианты

* Цвета берутся только из темы; при переключении темы метки должны перекрашиваться
  (это и даёт `apply_style`).
* Не переносить в этот файл глобальные стили приложения (`ui/styles/theme.py` не трогать).
* Локализация: тексты меток — через `bind_caption`/`set_text`, как сейчас; правка касается
  только стилей.

## 5. Проверка

```bash
python -m py_compile ui/views/chat_view.py
grep -rn "setStyleSheet(" --include=*.py ui modules elements | grep "@"     # пусто
grep -n "pipeline_panel_label" ui/views/chat_view.py
grep -n "font-size:11px" ui/views/chat_view.py
```

Ручная проверка (пользователь):
1. Запуск приложения → в консоли **нет** `Could not parse stylesheet`.
2. Панель пайплайна (пауза пайплайна/поля) отображается с правильными цветами.
3. Переключение темы (светлая/тёмная) → цвета этих меток меняются.

## 6. Критерии приёмки

1. Предупреждения Qt о stylesheet исчезли.
2. Оба места используют `apply_style` и корректно следуют теме.
3. Никаких новых «голых» токенов в `setStyleSheet` в проекте нет.
