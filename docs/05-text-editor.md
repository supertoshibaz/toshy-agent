# 05. Текстовый редактор (4 правки в одном файле)

Категория: **текстовый редактор** (`ui/views/file_view.py` и смежные).
Приоритет: P1 (правки 1, 2, 4), P2 (правка 3).

Внутри категории четыре независимые правки. Порядок выполнения — как в оглавлении:

1. Открытие файла: редактор простёрт до низа вместо начала.
2. «Залипающая» мигающая каретка.
3. Контекстное меню: панель форматирования отдельно + иконка ссылки.
4. Парные символы (`=`, `_`, …): выключить по умолчанию + два переключателя.

Правки 1 и 2 **пересекаются** по одному флагу (`setCenterOnScroll`) — если делаете обе,
сначала прочитайте раздел 5 «Общие риски».

---

## 0. Как устроен редактор (общий контекст)

* `ui/views/file_view.py::VSCodeEditor(QPlainTextEdit)` — сам редактор. Сильно
  кастомизирован: свой `paintEvent`, свои декорации (`extraSelections`), нумерация строк,
  миникарта, мини-разметка Markdown, подсветка активной строки.
* `ui/views/file_view.py::FileDocumentTab(QWidget)` — вкладка документа: тулбар с путём,
  `content_stack` (редактор / markdown-предпросмотр), загрузка с диска, сохранение,
  контекстное меню, поиск, LSP.
* `ui/views/file_view.py::CenteredEditorHost` — обёртка, которая центрирует **область текста**
  по центру окна; из-за неё геометрия редактора задаётся вручную.
* `ui/views/markdown_handler.py::MarkdownHandler` — «живая» разметка Markdown
  (скрытие маркеров, отрисовка маркеров списков/цитат, работа с парами символов).
* `ui/tab_memory.py::PerformancePreferences` — лёгкие настройки (`app_performance.json`):
  переносы вкладок, `auto_pairs` и т.п.
* `ui/tab_memory.py::TabMemory` — выгрузка/восстановление вкладок;
  `_snapshot()` сохраняет позицию курсора и скролл, `_restore()` их восстанавливает.

Общие правила проекта (из `docs/README.md`): цвета только токенами темы через
`apply_style`, строки только через i18n (`en.json` + `ru.json`), приложение не запускать,
проверка — `py_compile`/`grep`.

---

## 1. Открытие файла: редактор простёрт до низа

### 1.1 Симптом

При открытии обычного текстового файла (`.txt`, `.py`, `.md` в режиме raw/live) редактор
оказывается прокрученным **за** конец документа: последняя строка файла видна в **верхней**
части области просмотра, ниже — пустота. Прокрутить ещё ниже можно — это нормальное
поведение Qt, проблема только в начальной позиции.

Ожидаемое: при открытии файла видна его **начало** (первая строка сверху), курсор в позиции 0.
Восстановление позиции допустимо только для ранее выгруженных/восстанавливаемых вкладок.

### 1.2 Где живёт

* `ui/views/file_view.py::VSCodeEditor.__init__` (район 1101–1145) — ключевая строка
  **`self.setCenterOnScroll(True)`** (район 1136).
* `ui/views/file_view.py::FileDocumentTab.load_file_content()` (район 3419+) — загрузка:
  `self.editor.setPlainText(content)`, затем `restore(...)` (выравнивания из QSettings),
  `document().setDocumentMargin(4)`, отложенный `defer(0, self, self.refresh_editor_layout)`.
* `ui/views/file_view.py::FileDocumentTab.refresh_editor_layout()` (район 2401) — пересчёт
  геометрии; при включённом переносе вызывает `editor._force_visible_wrap_relayout()`.
* `ui/views/file_view.py::VSCodeEditor._sync_wrap_layout()` / `_force_visible_wrap_relayout()`
  — `document().markContentsDirty(...)` + `viewport().update()`; могут менять scroll-диапазон
  уже после установки текста.
* `ui/tab_memory.py::TabMemory._restore()` (район 265–290) —
  `editor.verticalScrollBar().setValue(state["vertical"])`: **единственное место**, где
  позиция скролла задаётся намеренно, и только для восстановленных вкладок
  (`_snapshot()` сохраняет `vertical`).
* `ui/views/file_view.py::open_file()` (район 4255) — создаёт вкладку, позицию скролла не задаёт.

### 1.3 Наиболее вероятные причины (подтвердить замером)

1. **`setCenterOnScroll(True)`**: Qt с этим флагом разрешает прокрутку ниже конца документа
   и центрует курсор при `ensureCursorVisible`. Если во время загрузки/пере-Layout что-то
   прокручивает к курсору, вьюпорт может остаться в зоне «ниже конца».
2. **Пере-Layout после установки текста**: `refresh_editor_layout()` →
   `_force_visible_wrap_relayout()` → `markContentsDirty` → Qt пересчитывает скролл-бар и
   может оставить прежнее (большое) `value`.
3. **Позиция курсора**: при `setPlainText` курсор обычно встаёт в 0, но последующие
   `restore(...)`/`setTextCursor` могут поставить его в конец, а `centerOnScroll` подкрутит вид.

### 1.4 Правки

**Шаг 1. Явно задать стартовую позицию при загрузке.** В `load_file_content()` после
успешной установки текста и **после** отложенного `refresh_editor_layout`:

```python
def _apply_initial_view(self):
    editor = self.editor
    start = QTextCursor(editor.document())
    start.setPosition(0)
    editor.setTextCursor(start)
    editor.verticalScrollBar().setValue(0)
    editor.horizontalScrollBar().setValue(0)
defer(0, self, self._apply_initial_view)
```

Требование: только для свежезагруженного документа. Для восстановленной вкладки позицию
задаёт `tab_memory._restore()` — там после `setValue(state["vertical"])` добавить ограничение:
`bar.setValue(max(0, min(state["vertical"], bar.maximum())))`.

**Шаг 2. Проверить `setCenterOnScroll(True)`.** Практика: для обычного редактора флаг лишний
(он допускает пустое пространство ниже последней строки). Предложение — `False`; если
что-то пострадает (переход по коду/LSP), вместо глобального отключения гасить флаг только
на время загрузки:

```python
self.editor.setCenterOnScroll(False)
...  # загрузка + refresh_editor_layout
QTimer.singleShot(0, lambda: self.editor.setCenterOnScroll(True))
```

**Шаг 3. Не прокручивать к курсору во время загрузки.** Проверить, что между `setPlainText`
и финальным `refresh_editor_layout` не вызываются `ensureCursorVisible()` / `centerCursor()`
(`grep -n "ensureCursorVisible\|centerCursor" ui/views/file_view.py`).

**Шаг 4. Замер (обязателен перед финальным решением).** Временный лог (удалить после проверки):

```python
core_logger.event('debug', 'OPEN_SCROLL',
    f'{self.file_path} max={self.editor.verticalScrollBar().maximum()} '
    f'val={self.editor.verticalScrollBar().value()} '
    f'cursor={self.editor.textCursor().position()} '
    f'centerOnScroll={self.editor.centerOnScroll()}')
```

Вызвать в конце `load_file_content` и в `refresh_editor_layout`. Пользователь один раз
открывает проблемный файл и присылает строки — это однозначно покажет виновника.

### 1.5 Локальные инварианты

* Восстановленные вкладки открываются на сохранённой позиции.
* Переключение переноса строк (`Wrap`) сохраняет текущую строку (в `FileDocumentTab` есть
  код, запоминающий `vertical`, — не ломать).
* Внешнее изменение файла сохраняет позицию курсора и скролла (район 3585–3610).
* Режим только чтения (markdown-рендер) имеет свой путь прокрутки
  (`ui/views/readonly_markdown.py` ставит `setValue(0)`) — не трогать.

---

## 2. «Залипающая» мигающая каретка

### 2.1 Симптом

В редакторе мигающая вертикальная полоска ввода **остаётся на старой позиции**, хотя набор
текста идёт в другом месте: символы появляются там, где пользователь кликнул, активная строка
подсвечивается штатно, но визуальная каретка «застыла» (или рисуется не там).

Лечение у пользователя: закрыть и снова открыть вкладку. Значит проблема — в состоянии
конкретного экземпляра редактора (кэш отрисовки/инвалидация), а не в документе.

### 2.2 Что рисует редактор сам

`ui/views/file_view.py::VSCodeEditor.paintEvent` (район 1869). Порядок:

1. Markdown: предварительная отрисовка элементов (`markdown_handler.paint_markdown_elements`);
2. заливка прямоугольника активной строки (`active_line_marker_rect()`), с клипом по
   `event.rect()`, цветом `background.surface`;
3. `apply_visible(self)` (выравнивания по строкам);
4. **`super().paintEvent(event)`** — здесь Qt рисует текст **и каретку**;
5. уже **после** Qt — маркеры табов, гуттеры выделения
   (`text_alignment.paint_selection_gutters`), маркеры Markdown
   (`markdown_handler.paint_markdown_markers`).

Смежные механизмы:

* `_update_decorations()` (район 1495+) строит `extraSelections` и **кэширует** их по ключу
  `key = (content_revision, decoration_revision, cursor_line, caret_rect.y(), caret_rect.height(), first, last, ...)`.
  В ключе есть `cursor_line` и `caret_rect.y()`, но **нет `x`** (позиции внутри строки)
  и нет `textCursor().position()`.
* `_on_cursor_position_changed()` (район 1266) вызывается на `cursorPositionChanged` и только
  обновляет `_last_cursor_line`/`_update_decorations()` — **`viewport().update()` не вызывается**.
* `scrollContentsBy()` переопределён (гасит горизонтальную прокрутку при переносе) — влияет
  на инвалидацию областей.
* Образец правильного решения уже есть в проекте: `AutoResizingTextEdit.paintEvent`
  (`ui/views/chat_view.py`, район 1673) — там прямо написано, что «QTextEdit перерисовывает
  только узкую полоску при мигании каретки», и фон грязной области заливается непрозрачно.

### 2.3 Рабочая гипотеза

Qt при мигании каретки перерисовывает **только прямоугольник каретки**. Наши пост-паинты
(маркеры) могут перекрывать эту область, а пересчёт `extraSelections` не инвалидируется при
перемещении курсора внутри строки. В результате старая картинка каретки остаётся, новая не
появляется. Второй возможный вклад — `setCenterOnScroll(True)` (см. раздел 1).

### 2.4 Правки (от дешёвого к сложному)

**Шаг 1. Инвалидировать область каретки при перемещении курсора:**

```python
def _on_cursor_position_changed(self):
    previous_line = self._last_cursor_line
    curr_line = self.textCursor().blockNumber()
    if curr_line != previous_line:
        self.suppressed_line = None
        self._typing_idle_timer.stop()
        self._last_cursor_line = curr_line
    self.viewport().update(self.cursorRect().adjusted(-2, -2, 2, 2))
    self._update_decorations()
```

**Шаг 2. Включить позицию курсора в ключ кэша декораций:**

```python
caret_rect = self.cursorRect()
key = (self._content_revision, self._decoration_revision,
       self.textCursor().position(),
       cursor_line, caret_rect.x(), caret_rect.y(), caret_rect.height(),
       first, last, self.suppressed_line, self.isReadOnly(), self._heading_flash_block,
       tuple(self._agent_context_intervals()))
```

**Шаг 3. Не рисовать маркеры поверх каретки** (если шаги 1–2 не помогли):

* перед `paint_markdown_markers`/`paint_selection_gutters` исключить прямоугольник каретки из клипа:
  `p_tab.setClipRegion(QRegion(self.viewport().rect()).subtracted(QRegion(caret_rect)))`;
* либо после пост-паинтов вызвать `QTimer.singleShot(0, lambda: self.viewport().update(caret_rect))`.

**Шаг 4. Проверить `setCenterOnScroll`** (раздел 1, шаг 2). Если после отключения центрирования
симптом уходит — оставить `False`.

**Шаг 5. Диагностика** (если причина не подтверждена): временный лог
`core_logger.event('debug','CARET', f'pos={self.textCursor().position()} rect={self.cursorRect()} key={self._decorations_key}')`
и в `paintEvent` — `f'paint rect={event.rect()} caret={self.cursorRect()}'`.

### 2.5 Локальные инварианты

* Не отключать `extraSelections` (на них держится подсветка активной строки, диагностики LSP,
  поиска, контекста агента).
* Не убирать `marker.setClipRect(event.rect())` у активной строки — иначе при частичной
  перерисовке фон «смазывает» уже нарисованные глифы.
* Не вызывать `self.update()` (весь виджет) на каждый `cursorPositionChanged` — только точечные области.
* Markdown-маркеры должны продолжать перерисовываться при скролле и смене активной строки.

---

## 3. Контекстное меню: панель форматирования отдельно + иконка ссылки

### 3.1 Что нужно получить

1. Сейчас в контекстном меню одна панель кнопок, в которой смешаны Markdown-форматирование
   и служебные переключатели. Нужно **две** панели:
   * верхняя — **только форматирование** (H, B, I, S, код, ссылка, цитата, списки, блок кода,
     таблица, разделитель, выравнивание);
   * нижняя — служебные (режим Markdown, перенос строк, табы, LSP, режим SVG).
2. Верхняя панель выглядит и работает **идентично** существующей (тот же QSS, размеры кнопок,
   перенос по строкам).
3. Кнопка вставки ссылки: вместо текста «Ссылка» — **иконка** `link`
   (`ui/assets/tabler/link.svg`), текст остаётся в tooltip.

### 3.2 Как устроено сейчас

* `FileDocumentTab._show_editor_context_menu(source, pos)` (район 2700+) собирает попап:
  панель кнопок (`_build_context_tools_widget`), «быстрая строка» (кнопка агента + поиск),
  затем стандартное меню `QTextEdit.createStandardContextMenu()` с пунктами «Копировать
  ссылку», «История файла», LSP-исключения.
* `_build_context_tools_widget(root_popup)` (район 2540–2660) создаёт **один** `QFrame` с
  `objectName == "FileContextToolsPanel"`, стилизованный через `apply_style`, и наполняет его
  в таком порядке: `Mode` (`.svg`), `Markdown` (`.md`), `H`, `B`, `I`, `S`, `` ` ``, `Link`,
  `>`, `List`, ``` ``` ```, `Table`, `—`, `Align`, затем `Wrap`, `Tab`/`4 spaces`, `LSP`.
  Укладка по строкам вручную: `max_row_width = 244`, `spacing = 4`, `margins = 6`;
  вызывающий код делает `setFixedWidth(256)`.
* `_context_tool_button(parent, root_popup, text, tooltip, callback, *, checkable, checked, enabled)`
  (район 2447) — фабрика. Маппинг текста в иконку:
  `{'Mode':'code','Markdown':'markdown','H':'text-size','B':'bold','I':'italic','S':'strikethrough','`':'code','Link':'link','>':'quote','List':'list','```':'code','Table':'table','—':'remove','Align':'align-left','Wrap':'text-wrap','LSP':'server-cog','Tab':'indent-increase','4 spaces':'indent-increase'}`.
* Кнопка ссылки создаётся с локализованным текстом в качестве **и** подписи, **и** ключа:
  `self._context_tool_button(panel, root_popup, tr('tools.a6a32dbc56'), tr('tools.a6a32dbc56'), ...)`,
  где `tools.a6a32dbc56` = «Ссылка». Поэтому `icon_name` не находится и кнопка рисуется текстом.

### 3.3 Правки

**Шаг 1. Разделить фабрику на две панели:**

```python
def _build_context_tools_widget(self, root_popup):
    host = QWidget(root_popup)
    layout = QVBoxLayout(host); layout.setContentsMargins(0,0,0,0); layout.setSpacing(6)
    formatting = self._build_formatting_panel(host)
    utility = self._build_utility_panel(host)
    for panel in (formatting, utility):
        if panel is not None:
            layout.addWidget(panel, 0, Qt.AlignLeft)
    return host if layout.count() else None
```

Требования: одинаковый `apply_style` (одинаковый QSS-шаблон; можно оставить тот же
`objectName == "FileContextToolsPanel"` либо добавить новый в тот же селектор стиля),
одинаковая укладка (`max_row_width = 244`, `spacing = 4`, `margins = 6`), `setFixedWidth(256)`
применяется к хосту-контейнеру в вызывающем коде.

**Шаг 2. Разложить кнопки.** Форматирование: `H`, `B`, `I`, `S`, ``` ` ```, ссылка, `>`,
`List`, ``` ``` ```, `Table`, `—`, `Align`. Служебные: `Markdown`, `Mode` (`.svg`), `Wrap`,
`Tab`/`4 spaces`, `LSP`. Для `.txt` панель форматирования не создаётся вовсе,
для `.svg` — только служебная с `Mode`.

**Шаг 3. Ссылка → иконка.** Передавать ключ `'Link'` (для маппинга иконки), а локализованный
текст — только в tooltip:

```python
link_btn = self._context_tool_button(
    panel, root_popup, 'Link', tr('tools.a6a32dbc56'),
    lambda: self._wrap_selection("[", "](url)"), enabled=edit_enabled)
```

Убедиться, что при найденном `icon_name` фабрика вызывает
`set_icon(btn, icon_name, ...)` и **не** показывает текст (либо `icon_only=True`,
либо `btn.setText('')`). Альтернатива: `set_icon(link_btn, 'link', size=16); link_btn.setText('')`.

**Шаг 4. i18n.** Капшены кнопок берутся из группы `tools.*` — новые ключи не нужны.
Если добавляете разделитель/подпись раздела — ключ в **оба** файла (`en.json`, `ru.json`).

**Шаг 5. Проверить попап.** Панель создаётся заново на каждый правый клик (состояния между
вызовами нет). Обе панели не должны распирать попап по ширине. `edit_enabled = not self.editor.isReadOnly()`
должно применяться к форматированию; служебные живут по своим правилам (`Wrap` доступен всегда,
`LSP` — по своему состоянию).

### 3.4 Локальные инварианты

* Внешний вид — только из темы.
* Ширина и переносы кнопок не меняются.
* Кнопка агента и кнопка поиска остаются в «быстрой строке» между панелями и стандартным меню.
* Стандартное меню Qt (`Undo/Cut/Copy/Paste`, «Копировать ссылку», «История файла»,
  LSP-исключение) остаётся ниже и работает.

---

## 4. Парные символы: выключить по умолчанию + два переключателя

### 4.1 Что нужно получить

Сейчас при наборе символы `=`, `_`, `*`, `` ` ``, `~` **автоматически вставляются парой**
вокруг курсора, и это мешает.

Требуется:

1. По умолчанию функция **выключена**.
2. Переключатель в двух местах: контекстное меню редактора (среди служебных кнопок) и спейс
   «Доска» — тонкая вертикальная панель в правом верхнем углу.
3. Иконка в обоих местах — `route` (`ui/assets/tabler/route.svg`), кнопка checkable
   (нажатое состояние = включено).
4. Состояние сохраняется между запусками.

### 4.2 Как устроено

**Настройка** — `ui/tab_memory.py::PerformancePreferences`, файл `app_performance.json` в
`APP_PATHS.runtime`:

* дефолт: `self.values['markdown'] = {'auto_pairs': True}`;
* чтение: `(data.get('markdown') or {}).get('auto_pairs', True) is not False`;
* запись: `performance_preferences.update('markdown', 'auto_pairs', bool)` — атомарно
  (`QSaveFile`).

**Применение** — `ui/views/markdown_handler.py::MarkdownHandler`:

* `char_pairs = {'*': ('*','*'), '_': ('_','_'), '`': ('`','`'), '~': ('~','~'), '=': ('=','=')}`;
* при **выделении** символ оборачивает выделение (`wrap_selection`) — это **не** автопара и
  от настройки не зависит;
* без выделения — вставка пары, и она гейтится:
  `if not performance_preferences.values['markdown']['auto_pairs']: return False`.
* Тот же `MarkdownHandler` используется в редакторе файлов и в карточках доски
  (`ui/views/canvas/canvas_card.py`).

**Панель ввода чата уже не дублирует символы**: `ui/markdown_input.py::MarkdownInputKeys.handle`
явно возвращает `False` для `{'*','_','`','~','='}` и `Backspace`.

**Панель доски** — `ui/views/canvas/canvas_view.py::CanvasControlPanel` (район 528+):
вертикальная панель `setFixedWidth(34)`, кнопки 28×28, позиционируется справа сверху
(`CanvasView._update_panel_position()`, `margin = 16`), кнопки добавляются в `QVBoxLayout`.

### 4.3 Правки

**Шаг 1. Новый дефолт + одноразовая миграция** (`ui/tab_memory.py`):

```python
self.values['markdown'] = {'auto_pairs': False, 'schema': 2}
...
markdown_options = data.get('markdown') or {}
if int(markdown_options.get('schema', 1) or 1) < 2:
    self.values['markdown']['auto_pairs'] = False     # ранее фича была включена по умолчанию
    self.values['markdown']['schema'] = 2
    self._needs_migration = True                       # записать файл при первом update/старте
else:
    self.values['markdown']['auto_pairs'] = bool(markdown_options.get('auto_pairs', False))
    self.values['markdown']['schema'] = 2
```

Требования: миграция однократная (по `schema`), `update()` сохраняет `schema`,
если файла нет — дефолт `False` и `schema = 2`.

**Шаг 2. Переключатель в контекстном меню редактора** (служебная панель из раздела 3):

```python
from ui.tab_memory import performance_preferences
btn = self._context_tool_button(
    panel, root_popup, 'AutoPairs', tr('ui.caption.auto_pairs_toggle_<hash>'),
    lambda checked: performance_preferences.update('markdown', 'auto_pairs', checked),
    checkable=True, checked=bool(performance_preferences.values['markdown']['auto_pairs']),
    enabled=True)
set_icon(btn, 'route', size=16)
```

В маппинг `_context_tool_button` можно добавить `'AutoPairs':'route'`. В read-only
кнопка **не** должна быть disabled (это настройка, а не правка текста).

**Шаг 3. Переключатель в панели доски** (`CanvasControlPanel.__init__`):

```python
self.btn_auto_pairs = QToolButton(self)
set_icon(self.btn_auto_pairs, 'route', square=True)
set_text(self.btn_auto_pairs, 'ui.caption.auto_pairs_toggle_<hash>', setter='setToolTip')
self.btn_auto_pairs.setFixedSize(28, 28)
self.btn_auto_pairs.setCheckable(True)
self.btn_auto_pairs.setChecked(bool(performance_preferences.values['markdown']['auto_pairs']))
self.btn_auto_pairs.setCursor(Qt.PointingHandCursor)
self.btn_auto_pairs.toggled.connect(
    lambda checked: performance_preferences.update('markdown', 'auto_pairs', checked))
layout.addWidget(self.btn_auto_pairs)
```

Стиль — существующий `#CanvasControlPanel QToolButton`; при необходимости добавить
`:checked` с `@control.selected@` в тот же `apply_style`-шаблон (без хардкода цветов).

**Шаг 4. Синхронизация переключателей.** Минимум — читать значение при создании кнопки
(контекстное меню создаётся каждый клик → всегда актуально). Для «живого» обновления
использовать сигнал `PerformancePreferences.changed` (объявлен в классе), эмитить его в
`update()` и обновлять `setChecked` через `blockSignals`, чтобы не было рекурсии.

**Шаг 5. i18n.** Новый ключ в **оба** файла, например:
`ui.caption.auto_pairs_toggle_<hash>` — «Парные символы при вводе (=, _, *, `, ~)» /
“Auto-insert paired characters (=, _, *, `, ~)”.

### 4.4 Локальные инварианты

* Обёртка **выделения** символом (`wrap_selection`) остаётся как есть — это не автопара.
* Панель ввода чата не должна начать дублировать символы (`ui/markdown_input.py` — не удалять
  явный `return False`).
* Дефолт для новых установок — `False`.
* Никаких хардкод-цветов у новых кнопок.

---

## 5. Общие риски категории

1. **`setCenterOnScroll`** фигурирует и в разделе 1, и в разделе 2. Если делаете оба — не
   отключайте флаг дважды разными способами: одно решение, зафиксированное в одном месте
   (`VSCodeEditor.__init__`), плюс при необходимости временное гашение на время загрузки.
2. **`_decorations_key`** меняется в разделе 2 (в ключ добавляются `position` и `x`). Если
   параллельно кто-то оптимизирует `_update_decorations`, изменения могут конфликтовать.
3. **Панель контекстного меню** (раздел 3) — место, куда добавляется кнопка из раздела 4
   (шаг 2). Делайте раздел 3 раньше раздела 4, иначе придётся дважды перекраивать раскладку.
4. **`PerformancePreferences.update()`** пишет JSON атомарно; нельзя менять формат так, чтобы
   старые файлы перестали читаться (миграция должна быть терпимой к отсутствию полей).

## 6. Проверка (команды)

```bash
python -m py_compile ui/views/file_view.py ui/tab_memory.py ui/views/markdown_handler.py ui/views/canvas/canvas_view.py ui/views/quote_input.py
grep -n "setCenterOnScroll" ui/views/file_view.py
grep -n "cursorPositionChanged\|_on_cursor_position_changed" ui/views/file_view.py
grep -n "_build_context_tools_widget\|_context_tool_button\|FileContextToolsPanel" ui/views/file_view.py
grep -n "a6a32dbc56" ui/views/file_view.py ui/i18n/locales/*.json
grep -rn "auto_pairs" ui/ | head -20
python -m json.tool ui/i18n/locales/ru.json >/dev/null && python -m json.tool ui/i18n/locales/en.json >/dev/null
```

## 7. Ручная приёмка (выполняет пользователь)

**Раздел 1:** открыть длинный `.txt` (200+ строк) → видно начало; короткий файл (5 строк) →
без прокрутки; выгруженная/восстановленная вкладка → позиция восстановлена; `Ctrl+End`/`Ctrl+Home`
работают.

**Раздел 2:** в `.md` и в `.py` кликать в разные позиции одной строки — каретка следует за
мышью; стрелки внутри строки; набор в середине длинной строки с горизонтальной прокруткой;
Markdown-маркеры не «съедают» каретку; нет лага на файле 2000+ строк.

**Раздел 3:** в `.md` ПКМ → сверху панель только с форматированием, ниже — служебные;
кнопка ссылки — иконка, tooltip «Ссылка», вставляет `[](url)`; в `.txt` панели
форматирования нет; в `.svg` только `Mode`.

**Раздел 4:** свежий профиль → `=` и `_` печатаются одним символом; включение в контекстном
меню и в доске работает и синхронно; перезапуск сохраняет состояние; `*` по выделению
по-прежнему оборачивает; в чате символы никогда не дублируются.

## 8. Критерии приёмки категории

1. Файл открывается с начала; восстановление вкладок работает.
2. Каретка всегда на реальной позиции ввода.
3. В контекстном меню две панели, кнопка ссылки — иконка.
4. Автопары выключены по умолчанию, переключаются в двух местах, состояние сохраняется.
