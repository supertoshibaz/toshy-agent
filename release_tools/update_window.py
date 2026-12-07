"""Independent update window, running from a snapshot in the OLD environment."""
import argparse
import os
from pathlib import Path
import subprocess
import threading
import time
import uuid
from . import layout
from .engine import Installer
from .environments import launch
from .network import ReleaseError, UpdateConflicts


def stop_started_process(process, *, directory=None, token=None, job=None):
    from .trial import stop
    stop(process, directory=directory, token=token, job=job)


def apply_and_start(root, progress, *, resolution=None, wait_seconds=180, startup_seconds=90):
    """No GUI APIs in this function; usable by both the window and tests."""
    root = Path(root)
    deadline = time.monotonic() + wait_seconds
    progress('Waiting for Toshy and its core to close…')
    while layout.running(root):
        if time.monotonic() >= deadline:
            raise ReleaseError('Toshy or its core is still running. Stop it and retry. No active files were changed.')
        time.sleep(0.2)
    engine = Installer(root, progress=progress, wait=False)
    # Never overwrite an interrupted transaction before activate() recovers it.
    engine.journal = layout.read_json(root / 'transaction.json')
    process = None
    job = None
    trial_dir = None
    token = None
    changed = False
    committed = False
    try:
        progress('Applying the prepared update…')
        engine.activate(wait_for_startup=True, resolution=resolution)
        changed = True
        state = layout.owned(root)
        ready = root / 'runtime/installer' / ('startup-' + uuid.uuid4().hex + '.json')
        token = uuid.uuid4().hex
        command, env = launch(root, state, ready_file=ready, native_host=True)
        env['TOSHY_UPDATE_READY_TOKEN'] = token
        trial_dir = ready.with_suffix('.processes')
        env['TOSHY_UPDATE_TRIAL_DIR'] = str(trial_dir)
        engine.record(ready_file=str(ready), ready_token=token)
        progress('Starting Toshy and waiting for its ready signal…')
        with (root / 'update-handoff.log').open('ab') as output:
            process = subprocess.Popen(command, env=env, cwd=root, stdin=subprocess.DEVNULL,
                stdout=output, stderr=subprocess.STDOUT, start_new_session=os.name != 'nt',
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if os.name == 'nt':
            from .trial import WindowsJob
            job = WindowsJob(process.pid)
        engine.record(trial_pid=process.pid)
        deadline = time.monotonic() + startup_seconds
        while time.monotonic() < deadline:
            try:
                acknowledgement = layout.read_json(ready)
            except (OSError, ValueError):
                acknowledgement = {}
            if acknowledgement.get('token') == token and acknowledgement.get('pid') == process.pid and process.poll() is None:
                # Once the GUI is ready it can accept user changes. A metadata
                # cleanup failure must never roll those changes back.
                committed = True
                from .portable import complete_activation
                with layout.lock(root):
                    complete_activation(engine)
                try:
                    ready.unlink(missing_ok=True)
                except OSError:
                    pass
                progress('Update complete. Toshy is ready.')
                if job is not None:
                    job.close()
                threading.Thread(target=process.wait, name='toshy-launched-app', daemon=True).start()
                return
            if process.poll() is not None:
                raise ReleaseError('The updated application exited before becoming ready. See update-handoff.log.')
            time.sleep(0.1)
        raise ReleaseError('The updated application did not become ready in time. See update-handoff.log.')
    except BaseException:
        if changed and not committed:
            if process is not None:
                stop_started_process(process, directory=trial_dir, token=token, job=job)
            layout.require_stopped(root)
            from .portable import undo_activation
            with layout.lock(root):
                undo_activation(engine)
            progress('Update failed. The previous version has been restored.')
        raise
    finally:
        if job is not None:
            job.close()


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--language', default='en', choices=['en', 'ru'])
    parser.add_argument('--colors', default='')
    args = parser.parse_args(argv)
    # Kept outside import time so transaction tests require no Qt dependency.
    from PySide6.QtCore import QObject, Signal, Qt
    from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QProgressBar, QPushButton, QPlainTextEdit, QCheckBox, QScrollArea
    app = QApplication([])
    russian = args.language == 'ru'
    text = ({'title': 'Обновление Toshy', 'working': 'Установка обновления…', 'retry': 'Повторить',
             'open': 'Открыть Toshy', 'failed': 'Обновление не завершено. Подробности ниже.', 'close': 'Закрыть',
             'conflicts_title': 'Файлы отличаются от релиза',
             'conflicts_prompt': 'Отмеченные файлы будут заменены версиями из релиза. Файлы без отметки останутся в вашей локальной версии.',
             'conflicts_warning': 'Оставленные файлы могут быть несовместимы с новой версией и сломать приложение.',
             'conflicts_extra': 'Дополнительные локальные файлы (не входят в релиз) сохранены без изменений:',
             'apply': 'Применить обновление'} if russian else
            {'title': 'Updating Toshy', 'working': 'Installing update…', 'retry': 'Retry',
             'open': 'Open Toshy', 'failed': 'The update did not finish. Details are shown below.', 'close': 'Close',
             'conflicts_title': 'Files differ from the release',
             'conflicts_prompt': 'Checked files will be replaced with the release versions. Unchecked files keep your local copies.',
             'conflicts_warning': 'Kept files may be incompatible with the new version and can break the application.',
             'conflicts_extra': 'Extra local files (not part of the release) are kept untouched:',
             'apply': 'Apply update'})

    class Relay(QObject):
        progress = Signal(str)
        finished = Signal(object)

    class Window(QWidget):
        def __init__(self):
            super().__init__()
            self.busy = False
            self.conflict_boxes = []
            self.relay = Relay(self)
            self.relay.progress.connect(self.show_progress)
            self.relay.finished.connect(self.done)
            self.setWindowTitle(text['title'])
            self.setFixedSize(520, 270)
            self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
            box = QVBoxLayout(self)
            self.label = QLabel(text['working'], self)
            self.label.setWordWrap(True)
            box.addWidget(self.label)
            self.bar = QProgressBar(self)
            self.bar.setRange(0, 0)
            box.addWidget(self.bar)
            self.details = QPlainTextEdit(self)
            self.details.setReadOnly(True)
            box.addWidget(self.details)
            self.retry = QPushButton(text['retry'], self)
            self.retry.clicked.connect(lambda _checked=False: self.start())
            self.retry.hide()
            box.addWidget(self.retry)
            self.open = QPushButton(text['open'], self)
            self.open.clicked.connect(self.open_toshy)
            self.open.hide()
            box.addWidget(self.open)
            self.close_button = QPushButton(text['close'], self)
            self.close_button.clicked.connect(self.close)
            self.close_button.hide()
            box.addWidget(self.close_button)
            self.conflict_panel = QWidget(self)
            panel_layout = QVBoxLayout(self.conflict_panel)
            self.conflict_prompt = QLabel(text['conflicts_prompt'], self.conflict_panel)
            self.conflict_prompt.setWordWrap(True)
            panel_layout.addWidget(self.conflict_prompt)
            self.conflict_warning = QLabel(text['conflicts_warning'], self.conflict_panel)
            self.conflict_warning.setWordWrap(True)
            self.conflict_warning.setObjectName('updateConflictWarning')
            panel_layout.addWidget(self.conflict_warning)
            self.conflict_scroll = QScrollArea(self.conflict_panel)
            self.conflict_scroll.setWidgetResizable(True)
            self.conflict_body = QWidget(self.conflict_panel)
            self.conflict_rows = QVBoxLayout(self.conflict_body)
            self.conflict_rows.setAlignment(Qt.AlignTop)
            self.conflict_scroll.setWidget(self.conflict_body)
            panel_layout.addWidget(self.conflict_scroll, 1)
            self.conflict_extra = QLabel('', self.conflict_panel)
            self.conflict_extra.setWordWrap(True)
            self.conflict_extra.hide()
            panel_layout.addWidget(self.conflict_extra)
            conflict_buttons = QHBoxLayout(self.conflict_panel)
            self.conflict_apply = QPushButton(text['apply'], self.conflict_panel)
            self.conflict_apply.clicked.connect(self.apply_conflicts)
            self.conflict_cancel = QPushButton(text['close'], self.conflict_panel)
            self.conflict_cancel.clicked.connect(self.close)
            conflict_buttons.addWidget(self.conflict_apply)
            conflict_buttons.addWidget(self.conflict_cancel)
            panel_layout.addLayout(conflict_buttons)
            self.conflict_panel.hide()
            box.addWidget(self.conflict_panel)
            if args.colors:
                import json, re
                colors = json.loads(args.colors)
                if len(colors) in (3, 4) and all(re.fullmatch(r'#[0-9a-fA-F]{6}', c) for c in colors):
                    warning = colors[3] if len(colors) == 4 else '#E5C07B'
                    self.setStyleSheet('QWidget {background:' + colors[0] + ';color:' + colors[1] + ';}'
                        'QProgressBar::chunk {background:' + colors[2] + ';} QPushButton {padding:5px;}'
                        'QLabel#updateConflictWarning {color:' + warning + ';}')

        def show_progress(self, value):
            # One current line instead of flooding the UI with command output.
            self.details.setPlainText(value[-3000:])
            with (args.root / 'update-handoff.log').open('a', encoding='utf-8') as log:
                log.write(value + '\n')

        def start(self, resolution=None):
            if self.busy:
                return
            self.busy = True
            self.conflict_panel.hide()
            self.setFixedSize(520, 270)
            self.retry.hide(); self.open.hide(); self.close_button.hide()
            self.label.show(); self.label.setText(text['working'])
            self.details.show(); self.details.setPlainText('')
            self.bar.show(); self.bar.setRange(0, 0)
            def work():
                error = None
                try:
                    apply_and_start(args.root, self.relay.progress.emit, resolution=resolution)
                except BaseException as caught:
                    error = caught
                self.relay.finished.emit(error)
            threading.Thread(target=work, name='toshy-updater', daemon=False).start()

        def done(self, error):
            self.busy = False
            if error is None:
                self.close()
                return
            if isinstance(error, UpdateConflicts) and error.resolvable:
                self.show_conflicts(error)
                return
            self.conflict_panel.hide()
            self.setFixedSize(520, 270)
            self.label.setText(text['failed'])
            self.details.setPlainText(str(error))
            self.bar.setRange(0, 1); self.bar.setValue(0)
            self.retry.show(); self.open.show(); self.close_button.show()

        def show_conflicts(self, conflicts):
            self.label.setText(text['conflicts_title'] + ' (' + str(len(conflicts.changed)) + ')')
            self.bar.hide(); self.details.hide()
            self.retry.hide(); self.open.hide(); self.close_button.hide()
            while self.conflict_rows.count():
                item = self.conflict_rows.takeAt(0)
                item.widget().deleteLater()
            self.conflict_boxes = []
            for name in conflicts.changed:
                box = QCheckBox(name, self.conflict_body)
                # By default the release version replaces the local copy.
                box.setChecked(True)
                self.conflict_rows.addWidget(box)
                self.conflict_boxes.append(box)
            if conflicts.extra:
                self.conflict_extra.setText(text['conflicts_extra'] + ' '
                    + ', '.join(conflicts.extra[:20]) + (' …' if len(conflicts.extra) > 20 else ''))
                self.conflict_extra.show()
            else:
                self.conflict_extra.hide()
            self.conflict_panel.show()
            self.setFixedSize(640, 520)

        def apply_conflicts(self):
            self.start(resolution=[box.text() for box in self.conflict_boxes if box.isChecked()])

        def open_toshy(self):
            if layout.running(args.root):
                self.close()
                return
            try:
                from .portable import recover
                with layout.lock(args.root):
                    recover(Installer(args.root), layout.owned(args.root))
                command, env = launch(args.root, layout.owned(args.root), native_host=True)
                subprocess.Popen(command, env=env, cwd=args.root, stdin=subprocess.DEVNULL,
                    start_new_session=os.name != 'nt', creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            except Exception as error:
                self.details.setPlainText(str(error))
                return
            self.close()

        def closeEvent(self, event):
            if self.busy:
                event.ignore()
            else:
                event.accept()

    window = Window()
    window.show()
    window.start()
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
