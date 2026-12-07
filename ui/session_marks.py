"""Единая точка записи пользовательских меток сессий и веток.

Метка — обычный ключ metadata ветки (`custom_mark`). Интерфейс никогда не
обращается к сети напрямую: деревья и верхняя панель только эмитят сигналы
шины, а этот контроллер пишет их в ядро и просит обновить каталог.
"""
from shiboken6 import isValid

from PySide6.QtCore import QObject

from ui.core_bridge import SessionApiClient, core_process
from ui.core_bridge.async_runner import AsyncRunner
from ui.event_bus import event_bus
from ui.i18n import tr
from ui.widgets.dialogs import MessageBox

MAX_MARK_LENGTH = 120


def clean_mark(text) -> str:
    """Метка хранится строкой; пустая строка означает «метки нет»."""
    return str(text or '').strip()[:MAX_MARK_LENGTH]


class SessionMarksController(QObject):
    """Синглтон записи меток: один клиент и один AsyncRunner на приложение."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.client = SessionApiClient(base_url=core_process.base_url)
        self.runner = AsyncRunner(self)
        event_bus.session_mark_set_requested.connect(self.set_mark)
        event_bus.session_mark_clear_requested.connect(self.clear_mark)

    def _owner(self):
        parent = self.parent()
        return parent if parent is not None and isValid(parent) else None

    def _apply(self, session_id: str, branch: str, text: str):
        session_id = str(session_id or '')
        if not session_id:
            return
        target_branch = str(branch or 'main')

        def action():
            return self.client.update_metadata(
                session_id, {'custom_mark': text}, branch=target_branch
            )

        def done(_result):
            event_bus.sessions_updated.emit()

        def failed(error):
            MessageBox.warning(
                self._owner(),
                tr('ui.sessions_marks.dialog_title'),
                str(error),
            )

        self.runner.submit(action, done, failed)

    def set_mark(self, session_id, branch, text):
        text = clean_mark(text)
        if not text:
            return
        self._apply(session_id, branch, text)

    def clear_mark(self, session_id, branch):
        self._apply(session_id, branch, '')


session_marks_client = None


def init_session_marks(parent=None):
    """Создаёт контроллер один раз за запуск приложения."""
    global session_marks_client
    if session_marks_client is None:
        session_marks_client = SessionMarksController(parent)
    return session_marks_client
