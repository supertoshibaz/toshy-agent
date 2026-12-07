"""Application UI scale preference persisted for the next launch."""
import json
from pathlib import Path

from PySide6.QtCore import QObject, QSaveFile, QIODevice, Signal
from core.paths import APP_PATHS


SCALE_PERCENTS = (50, 75, 100, 125, 150, 175, 200)
DEFAULT_PERCENT = 100


class ScalePreferences(QObject):
    """Chosen interface scale, stored as a percentage for the next launch.

    The value is applied as ``QT_SCALE_FACTOR`` before ``QApplication`` is
    created, so a change takes effect only after a full application restart.
    """

    changed = Signal(int)

    def __init__(self, path=None):
        super().__init__()
        self.path = Path(path or APP_PATHS.runtime / 'scale.json')
        self.percent = self._load_percent()

    def _load_percent(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError, AttributeError):
            return DEFAULT_PERCENT
        try:
            value = int(data.get('percent', DEFAULT_PERCENT))
        except (TypeError, ValueError):
            return DEFAULT_PERCENT
        if value in SCALE_PERCENTS:
            return value
        return min(SCALE_PERCENTS, key=lambda step: abs(step - value))

    def update(self, percent=None):
        value = DEFAULT_PERCENT if percent is None else int(percent)
        value = min(SCALE_PERCENTS, key=lambda step: abs(step - value))
        target = QSaveFile(str(self.path))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not target.open(QIODevice.WriteOnly):
            raise OSError(target.errorString())
        data = json.dumps({'percent': value}, indent=2).encode('utf-8')
        if target.write(data) != len(data) or not target.commit():
            raise OSError(target.errorString())
        self.percent = value
        self.changed.emit(value)


scale_preferences = ScalePreferences()
