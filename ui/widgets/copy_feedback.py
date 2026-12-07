"""Reusable "copied" checkmark feedback for every copy button.

A single place that swaps a copy button's icon to a checkmark for a moment and
then restores the idle icon and tooltip. It mirrors the behaviour already used
by the code block and inline image copy buttons:

* icon-only swap, no layout or size change;
* a single-shot precise ``QTimer`` (default 1500 ms);
* the tooltip becomes ``ui.code_block.copied_aeaa`` while copied;
* the idle tooltip is re-bound afterwards so language switching is preserved.

Callbacks are guarded with ``shiboken6.isValid`` so a destroyed button can never
raise, and the timer is owned by the button so it stops with the widget.
"""
from PySide6.QtCore import QObject, QTimer, Qt
from shiboken6 import isValid


class CopyFeedback(QObject):
    """Show a transient checkmark on a copy button, then restore it."""

    def __init__(self, button, *, idle_icon, copied_icon='check',
                 copied_tooltip_key='ui.code_block.copied_aeaa',
                 idle_tooltip=None, icon_size=18, interval=1500, parent=None):
        super().__init__(parent if parent is not None else button)
        self.button = button
        self.idle_icon = idle_icon
        self.copied_icon = copied_icon
        self.copied_tooltip_key = copied_tooltip_key
        self.idle_tooltip = idle_tooltip
        self.icon_size = icon_size
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(interval)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.timeout.connect(self.restore)

    def wrap(self, action):
        """Return a callable that runs ``action``, then shows the checkmark."""
        def trigger(*args, **kwargs):
            result = action(*args, **kwargs)
            self.show_copied()
            return result
        return trigger

    def show_copied(self):
        if not isValid(self.button):
            return
        from ui.icons import set_icon
        from ui.i18n import set_text
        set_icon(self.button, self.copied_icon, size=self.icon_size)
        if self.copied_tooltip_key:
            set_text(self.button, self.copied_tooltip_key, setter='setToolTip')
        self._timer.start()

    def restore(self):
        if not isValid(self.button):
            return
        from ui.icons import set_icon
        set_icon(self.button, self.idle_icon, size=self.icon_size)
        if self.idle_tooltip is not None:
            self.idle_tooltip()


def attach_copy_feedback(button, action=None, *, idle_icon, **kwargs):
    """Build a :class:`CopyFeedback` for ``button``.

    When ``action`` is given the wrapped callable is stored on ``feedback.action``
    and also returned via ``feedback``; the caller connects the button itself.
    """
    feedback = CopyFeedback(button, idle_icon=idle_icon, **kwargs)
    if action is not None:
        feedback.action = feedback.wrap(action)
    return feedback
