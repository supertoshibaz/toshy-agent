# 04. Панель ввода чата: прокрутка к вставленной цитате

Приоритет: **P1**.

## 1. Симптом и задача

В чате есть механика цитирования: из сообщения в панель ввода вставляется «карточка цитаты»
(объект в `QTextEdit`), после неё — пустая строка для продолжения.

Сейчас при добавлении цитаты панель ввода **прокручивается вверх** (к началу документа),
а не к вставленной цитате. Нужно: после вставки панель показывает **цитату и строку под ней**
целиком; прокрутка к верху недопустима.

## 2. Как устроено сейчас

### Цитата как объект документа

`ui/views/quote_input.py` — миксин `InlineQuoteMixin`, который подключён к композеру
(`ui/views/chat_view.py::AutoResizingTextEdit(InlineQuoteMixin, QTextEdit)`).

* Цитата — это `QTextObjectInterface`-объект: в документ вставляется символ `\ufffc` с
  `QTextCharFormat`, у которого `objectType = QUOTE_TYPE` и свойство `QUOTE_DATA` (JSON с
  текстом, источником и uid).
* Рендер: `QuoteObjectRenderer.intrinsicSize` / `drawObject`. В `drawObject` вычисленный
  прямоугольник **в координатах вьюпорта** складывается в `self._quote_rects[uid]`
  — это единственный источник геометрии для прокрутки.
* `add_quote(text, *, target, source, start, end, reveal=True)` — вставка:
  при необходимости добавляет разделительные блоки, вставляет объект, вставляет финальный
  разделитель, ставит курсор (`setTextCursor`), затем при `reveal=True` вызывает
  `_reveal_quote(uid)`.
* `_reveal_quote(uid)` — отложенная прокрутка: два прохода `defer(0, ...)` и `defer(30, ...)`
  → `_scroll_quote_into_view(uid, attempt=0)`.
* `_scroll_quote_into_view(uid)`:
  * берёт `rect = self._quote_rects.get(uid)`;
  * если `rect is None` (цитата ещё не отрисована) — повторяет попытку (до 4 раз, каждые 30 мс)
    и **сдаётся**;
  * если `rect.top() < 0` — прокручивает вверх к цитате;
  * иначе если `rect.bottom() + line > viewport().height()` — прокручивает вниз;
  * `bar.setValue(max(0, min(bar.maximum(), value)))`.
* `InlineQuoteMixin._quote_contents_changed()` **очищает** `_quote_rects` при любом изменении
  документа (`contentsChange`) — то есть сразу после вставки кэш пуст.
* Добавление по клику из сообщения: `ui/views/quote_selection.py::QuoteSelectionController.add_initial`
  (`input.add_quote(..., reveal` по умолчанию `True`) и `toggle()` (вставляет с
  `reveal=False`, затем вручную вызывает `_reveal_quote(last_uid)`).

### Высота композера

`ui/views/chat_view.py::AutoResizingTextEdit`:

```python
def _adjust_height(self):
    doc_height = int(self.document().size().height()) + 14
    new_height = max(self.min_height, min(doc_height, self.max_height))  # 42..140
    if self.height() != new_height:
        self.setFixedHeight(new_height)
```

`_adjust_height` вызывается на `textChanged` — то есть **синхронно во время вставки цитаты**,
до отложенных проходов `_reveal_quote`. Изменение `setFixedHeight` меняет область просмотра
и может сбросить/сдвинуть `verticalScrollBar` на 0 (вверх) — это и есть «прокручивается вверх».

## 3. Причина (свести в одну из двух, проверив)

1. **Гонка с `_adjust_height`**: цитата вставлена → документ вырос → высота композера
   изменилась → скролл сброшен в 0 → `_reveal_quote` либо не находит `rect`
   (`_quote_rects` очищен `contentsChange`), либо считает относительно новой геометрии,
   но всё равно не успевает.
2. **Опора на `_quote_rects`**, который заполняется только при отрисовке: цитата ниже видимой
   области не отрисовывается вовсе → `rect is None` → прокрутки не будет никогда
   (за 4 попытки ничего не меняется).

## 4. Правки (пошагово)

### Шаг 1. Считать цель прокрутки по документу, а не по кэшу отрисовки

В `InlineQuoteMixin` добавить метод, который находит блок цитаты по `uid` и возвращает
прямоугольник через документ (не через `drawObject`):

```python
def _quote_cursor(self, uid):
    block = self.document().begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            if frag.isValid() and frag.charFormat().objectType() == QUOTE_TYPE:
                data = json.loads(frag.charFormat().property(QUOTE_DATA))
                if data.get("uid") == uid:
                    cursor = QTextCursor(block)
                    return cursor
            it += 1
        block = block.next()
    return None
```

В `_scroll_quote_into_view`:

```python
rect = self._quote_rects.get(uid)
if rect is None:
    cursor = self._quote_cursor(uid)
    if cursor is None:
        return
    # прокрутить так, чтобы блок цитаты и следующая строка были видны
    self.setTextCursor(cursor)          # временно, чтобы получить геометрию
    rect = QRectF(self.cursorRect(cursor))
    rect.setHeight(max(rect.height(), self.cursorRect().height()))
```

Важно: после временной установки курсора вернуть пользовательский курсор в конец документа
(там, где он был после `add_quote`), иначе ввод продолжит «в цитату».

Проще и надёжнее: вместо `setTextCursor` использовать
`self.cursorRect(QTextCursor(block))` — `cursorRect(cursor)` не меняет текущий курсор.

### Шаг 2. Выполнять прокрутку после финального изменения высоты

Порядок должен быть: вставка → пересчёт высоты → прокрутка.

* В `AutoResizingTextEdit` после `setFixedHeight(new_height)` вызвать
  `self._reveal_after_resize()` (новый метод), который запоминает «ожидающий uid»
  и запускает `_reveal_quote` ещё раз;
* либо в `_reveal_quote` добавить третий проход с задержкой ~60 мс (после того как layout и
  `_adjust_height` отработают). Текущие задержки 0/30 мс могут приходиться на середину
  изменения высоты.

Рекомендация: сделать `_reveal_quote` идемпотентным и вызывать его трижды — `defer(0)`,
`defer(30)`, `defer(80)`; внутри всегда пересчитывать геометрию по документу (шаг 1),
а не по кэшу.

### Шаг 3. Не «прыгать» вверх

В `_scroll_quote_into_view` запретить прокрутку вверх, если цель уже видима:
после вычисления `rect` проверять `0 <= rect.top()` и `rect.bottom() + line <= viewport().height()`
— тогда ничего не делать. Сейчас логика через `bar.value()` может уводить в 0 при
несогласованной геометрии.

### Шаг 4. Согласовать с `quote_selection`

`ui/views/quote_selection.py::toggle()` добавляет цитаты с `reveal=False` и в конце вызывает
`self.input._reveal_quote(last_uid)` — это правильно (одна прокрутка на пачку вставок).
После правки убедиться, что множественная вставка (выделение нескольких фрагментов) не
прокручивает к каждой по отдельности.

## 5. Инварианты

* Цитата и строка под ней должны быть **полностью** видны (`+ line` высота строки).
* Курсор после вставки остаётся в конце вставленного блока (пользователь продолжает печатать).
* Панель ввода не должна прокручиваться вверх при добавлении цитаты.
* Ввод, редактирование и удаление цитат (`remove_quote`, backspace-логика) — не меняются.
* Черновики чата (`ui/chat_drafts.py`, сериализация `QUOTE_TYPE`/`QUOTE_DATA`/`QUOTE_SEPARATOR`)
  — не ломать: формат данных цитаты не меняем.

## 6. Проверка

```bash
python -m py_compile ui/views/quote_input.py ui/views/chat_view.py ui/views/quote_selection.py
grep -n "_reveal_quote\|_scroll_quote_into_view\|_quote_rects" ui/views/quote_input.py ui/views/quote_selection.py
grep -n "_adjust_height" ui/views/chat_view.py
```

Ручная проверка (пользователь):
1. Длинный черновик (текста больше, чем влезает в композер, ~10+ строк) → добавить цитату
   из сообщения → видна цитата и строка под ней, вверх не уводит.
2. Добавить 2–3 цитаты подряд → каждый раз видно последнюю.
3. Композер пустой (1 строка) → добавить цитату → высота выросла, цитата видна.
4. Удалить цитату (× на карточке) → поведение скролла не изменилось.
5. Выделить в сообщении два фрагмента и добавить обе цитаты → прокрутка к последней.

## 7. Критерии приёмки

1. При добавлении цитаты панель ввода прокручивается **к цитате**, не вверх.
2. Цитата + строка под ней видны целиком.
3. Курсор остаётся там, где пользователь продолжит печатать.
