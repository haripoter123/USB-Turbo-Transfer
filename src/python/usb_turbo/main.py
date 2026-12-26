from __future__ import annotations

import csv
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, QTimer
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QCheckBox, QMainWindow, QMessageBox, QProgressBar, QPushButton, QSplitter, QTreeWidget,
    QStyle, QTreeWidgetItem, QVBoxLayout, QWidget, QPlainTextEdit,
)
from PySide6.QtGui import QDesktopServices

from .transfer import BUFFER_SIZES, ROOT_OBJECT_ID, format_size
from .phone_folder import PhoneFolderDialog, storage_label
from .phone_download import PhoneDownloadDialog, SelectionBasket, display_path
from .workers import BrowseConnection, ChildrenWorker, DeviceScanWorker, DiagnosticsWorker, TransferWorker
from .app_paths import app_data_dir


APP_DIR = app_data_dir()
LOG_DIR = APP_DIR / "logs"


def _path_field(placeholder):
    field = QLineEdit()
    field.setReadOnly(True)
    field.setPlaceholderText(placeholder)
    field.setAccessibleName(placeholder)
    field.textChanged.connect(field.setToolTip)
    return field


def _status_ru(message):
    messages = {
        "Opening the WPD device": "Подключение к телефону",
        "Scanning local files": "Поиск файлов на ПК",
        "Calculating download size": "Подсчёт размера выбранных файлов",
        "Backing up the old phone file to local recovery storage…": "Сохраняем прежний файл с телефона в папке восстановления…",
        "Removing the staged upload to free phone storage…": "Освобождаем место на телефоне…",
        "Replacing the old phone file…": "Заменяем файл на телефоне…",
        "Uploading the replacement under its final name…": "Записываем новый файл под исходным именем…",
        "Replacement failed; attempting to restore the original…": "Не удалось заменить файл. Восстанавливаем оригинал…",
        "Remote rename is unavailable; saving the old file locally before replacement…": "Телефон не поддерживает переименование. Создаём резервную копию на ПК…",
        "Staging the new file before overwrite…": "Записываем временную копию перед заменой…",
        "Remote rename is unavailable; using verified local recovery fallback…": "Для замены используем проверенную резервную копию на ПК…",
        "Created the diagnostic file; verifying its size and reading it back…": "Тестовый файл записан. Проверяем размер и содержимое…",
        "Write/read content check passed; probing rename support…": "Содержимое совпало. Проверяем переименование…",
        "Overwrite read-back passed; cleaning up test objects…": "Перезапись подтверждена. Удаляем тестовые файлы…",
        "Cancelled by user; completed files remain.": "Скопированные файлы сохранены.",
        "Cancelled by user": "Отменено пользователем"
}
    if message.startswith('Found ') and message.endswith(' root storage object(s).'):
        return 'Найдено хранилищ: ' + message.split()[1]
    if message.startswith('Created temporary test folder '):
        return 'Создана временная папка ' + message.removeprefix('Created temporary test folder ')
    if message.startswith('Rename support: '):
        return 'Проверяем перезапись. Переименование ' + ('доступно.' if message.startswith('Rename support: yes;') else 'недоступно.')
    return messages.get(message, messages.get(message.rstrip('…'), message))


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("USB Turbo Transfer")
        self.resize(1080, 720)
        self._threads = []
        self.browser = BrowseConnection()
        self._tree_generation = 0
        self._loaded = set()
        self._source = None
        self._destination = None
        self._download_basket = None
        self._worker = None
        self._transfer_started = None
        self._log_file = None
        self._build_ui()
        self.refresh_devices()

    def _build_ui(self):
        root = QWidget()
        layout = QVBoxLayout(root)
        device_row = QHBoxLayout()
        self.devices = QComboBox()
        self.devices.setMinimumContentsLength(12)
        self.devices.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.refresh_button = QPushButton("Обновить")
        self.refresh_button.clicked.connect(self.refresh_devices)
        self.connect_button = QPushButton("Открыть хранилище")
        self.connect_button.clicked.connect(self.load_root)
        device_row.addWidget(QLabel("Устройство:"))
        device_row.addWidget(self.devices, 1)
        device_row.addWidget(self.refresh_button)
        device_row.addWidget(self.connect_button)
        self.diagnostics_button = QPushButton("Проверить передачу")
        self.diagnostics_button.clicked.connect(self.run_diagnostics)
        device_row.addWidget(self.diagnostics_button)
        self.recovery_button = QPushButton("Копии для восстановления")
        self.recovery_button.clicked.connect(self.open_recovery_folder)
        device_row.addWidget(self.recovery_button)
        layout.addLayout(device_row)

        self.device_status = QLabel("Разблокируйте телефон и выберите режим USB «Передача файлов (MTP)».")
        self.device_status.setWordWrap(True)
        layout.addWidget(self.device_status)
        splitter = QSplitter(Qt.Orientation.Vertical)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Хранилище и папки телефона", "Тип", "Размер"])
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        self.tree.itemExpanded.connect(self.load_children)
        self.tree.itemDoubleClicked.connect(self.load_children)
        self.tree.itemSelectionChanged.connect(self._tree_selection_changed)
        self.tree.setColumnWidth(0, 450)
        self.devices.currentIndexChanged.connect(self._device_changed)
        splitter.addWidget(self.tree)

        transfer_panel = QWidget()
        panel = QVBoxLayout(transfer_panel)
        panel.setContentsMargins(0, 6, 0, 0)
        paths = QGridLayout()
        paths.setColumnStretch(1, 1)
        panel.addLayout(paths)
        self.choose_source = QPushButton("Выбрать папку на ПК…")
        self.choose_source.clicked.connect(self.pick_source)
        self.source_label = _path_field("Исходная папка на ПК")
        self.upload_button = QPushButton("С ПК на телефон")
        self.upload_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ArrowUp))
        self.upload_button.clicked.connect(self.start_upload)
        paths.addWidget(self.choose_source, 0, 0)
        paths.addWidget(self.source_label, 0, 1, 1, 2)
        paths.addWidget(self.upload_button, 0, 3, 2, 1)
        self.phone_target = None
        self.pick_phone = QPushButton("Куда сохранить на телефоне…")
        self.pick_phone.clicked.connect(self.pick_phone_folder)
        self.phone_path = _path_field("Папка назначения на телефоне")
        paths.addWidget(self.pick_phone, 1, 0)
        paths.addWidget(self.phone_path, 1, 1, 1, 2)
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setFrameShadow(QFrame.Shadow.Sunken)
        paths.addWidget(divider, 2, 0, 1, 4)

        self.pick_phone_download_button = QPushButton("Выбрать на телефоне…")
        self.pick_phone_download_button.setToolTip("Выбрать файлы и папки в памяти телефона или на SD-карте")
        self.pick_phone_download_button.clicked.connect(self.pick_phone_download)
        self.phone_download_label = _path_field("Исходные файлы и папки на телефоне")
        self.clear_phone_download_button = QPushButton("Сбросить")
        self.clear_phone_download_button.setEnabled(False)
        self.clear_phone_download_button.clicked.connect(self.clear_phone_download)
        paths.addWidget(self.pick_phone_download_button, 3, 0)
        paths.addWidget(self.phone_download_label, 3, 1)
        paths.addWidget(self.clear_phone_download_button, 3, 2)
        self.choose_destination = QPushButton("Куда сохранить на ПК…")
        self.choose_destination.clicked.connect(self.pick_destination)
        self.destination_label = _path_field("Папка назначения на ПК")
        self.open_destination_button = QPushButton("Открыть")
        self.open_destination_button.setToolTip("Открыть папку назначения в Проводнике")
        self.open_destination_button.setEnabled(False)
        self.open_destination_button.clicked.connect(self.open_destination)
        self.download_button = QPushButton("С телефона на ПК")
        self.download_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ArrowDown))
        self.download_button.clicked.connect(self.start_download)
        paths.addWidget(self.choose_destination, 4, 0)
        paths.addWidget(self.destination_label, 4, 1)
        paths.addWidget(self.open_destination_button, 4, 2)
        paths.addWidget(self.download_button, 3, 3, 2, 1)
        for button in (self.upload_button, self.download_button):
            button.setMinimumHeight(self.choose_source.sizeHint().height() * 2)
            button.setStyleSheet("font-weight: 600; padding: 0 10px;")

        options = QHBoxLayout()
        self.buffer = QComboBox()
        for size in BUFFER_SIZES:
            self.buffer.addItem(f"{size // 1024} КиБ", size)
        self.buffer.setCurrentIndex(3)
        options.addWidget(QLabel("Буфер передачи:"))
        options.addWidget(self.buffer)
        self.verify_hash = QCheckBox("Проверять запись на телефон по SHA-256 (медленнее)")
        options.addWidget(self.verify_hash)
        self.cancel_button = QPushButton("Отменить передачу")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_transfer)
        self.pause_button = QPushButton("Пауза")
        self.pause_button.setEnabled(False)
        self.pause_button.clicked.connect(self.toggle_pause)
        options.addWidget(self.pause_button)
        options.addWidget(self.cancel_button)
        panel.addLayout(options)

        self.current = QLabel("Готово к работе")
        self.current.setTextFormat(Qt.TextFormat.PlainText)
        self.current.setWordWrap(True)
        self.stats = QLabel("Передано: 0 МБ     •     Скорость: 0,00 МБ/с")
        self.stats.setStyleSheet("font-weight: 600; padding: 2px 0;")
        self._speed_timer = QTimer(self)
        self._speed_timer.setInterval(500)
        self._speed_timer.timeout.connect(self._refresh_speed)
        self._done_bytes = self._total_bytes = self._sample_bytes = 0
        self._sample_time = time.perf_counter()
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        panel.addWidget(self.current)
        panel.addWidget(self.stats)
        panel.addWidget(self.progress)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(5000)
        panel.addWidget(self.log)
        splitter.addWidget(transfer_panel)
        splitter.setChildrenCollapsible(False)
        splitter.setSizes([300, 380])
        layout.addWidget(splitter)
        self.setCentralWidget(root)

    def _keep_thread(self, thread):
        # Only browsing requests can overlap. They share one serialized helper.
        if not isinstance(thread, ChildrenWorker):
            self.browser.close()
        self._threads.append(thread)
        self._update_controls()
        thread.finished.connect(self._thread_done)
        thread.start()

    def _thread_done(self):
        thread = self.sender()
        if thread in self._threads:
            self._threads.remove(thread)
        self._update_controls()

    def _update_controls(self):
        idle = not self._threads
        for control in (self.refresh_button, self.devices, self.connect_button,
                        self.pick_phone, self.diagnostics_button, self.upload_button,
                        self.download_button, self.choose_source, self.choose_destination,
                        self.pick_phone_download_button, self.buffer, self.verify_hash):
            control.setEnabled(idle)
        self.clear_phone_download_button.setEnabled(idle and bool(self.phone_download_label.text()))
        self.tree.setEnabled(all(isinstance(t, ChildrenWorker) for t in self._threads))

    def closeEvent(self, event):
        if self._threads:
            self.current.setText("Дождитесь завершения операции или отмените передачу перед закрытием.")
            event.ignore()
            return
        self.browser.close()
        super().closeEvent(event)

    def selected_device(self):
        return self.devices.currentData()

    def refresh_devices(self):
        self.device_status.setText("Поиск подключённых устройств…")
        worker = DeviceScanWorker()
        worker.completed.connect(self._devices_loaded)
        worker.failed.connect(self._show_error)
        self._keep_thread(worker)

    def _devices_loaded(self, devices):
        self.devices.blockSignals(True)
        self.devices.clear()
        for device_id, name in devices:
            label = f"{name or 'Переносное устройство'} — {device_id}"
            self.devices.addItem(label, device_id)
        self.devices.blockSignals(False)
        self.device_status.setText(
            f"Найдено устройств: {len(devices)}. Разблокируйте телефон и выберите «Передача файлов (MTP)»."
            if devices else (
                "Устройство не найдено. Проверьте кабель, разблокируйте телефон и выберите «Передача файлов (MTP)». "
                "Если Windows показывает код ошибки, подробности можно посмотреть в диспетчере устройств."
            )
        )

        self.load_root()

    def _device_changed(self):
        self.load_root()

    def load_root(self):
        self.clear_phone_target()
        self.clear_phone_download()
        self.browser.close()
        self._tree_generation += 1
        self.tree.clear()
        self._loaded.clear()
        if self.selected_device():
            self.device_status.setText("Читаем список накопителей…")
            self._read_branch(self.tree.invisibleRootItem(), ROOT_OBJECT_ID)

    def load_children(self, item):
        data = item.data(0, Qt.ItemDataRole.UserRole) or {}
        if data.get("kind") == "directory":
            self._read_branch(item, data["object_id"])

    def _read_branch(self, item, object_id):
        if object_id in self._loaded:
            return
        self._loaded.add(object_id)
        generation = self._tree_generation
        worker = ChildrenWorker(self.selected_device(), object_id, self.browser)

        def loaded(parent, children):
            if generation == self._tree_generation:
                self._children_loaded(item, parent, children)

        def failed(message):
            if generation != self._tree_generation:
                return
            self._loaded.discard(object_id)
            if object_id != ROOT_OBJECT_ID:
                item.setExpanded(False)
            self.clear_phone_target()
            self.device_status.setText("Не удалось прочитать папку. Раскройте её снова или нажмите «Открыть хранилище».")
            self.device_status.setToolTip(message)
            self.log.appendPlainText(message)

        worker.completed.connect(loaded)
        worker.failed.connect(failed)
        self._keep_thread(worker)

    def _children_loaded(self, item, parent_id, children):
        item.takeChildren()
        is_root = parent_id == ROOT_OBJECT_ID
        for obj in sorted(children, key=lambda value: (value["kind"] != "directory", str(value["name"]).casefold())):
            size = int(obj.get("size", 0))
            kind = obj.get("kind", "unsupported")
            display_size = format_size(size) if kind == "file" else "—"
            name = str(obj.get("name") or "<без имени>")
            storage = is_root and kind == "directory"
            label = storage_label(name) if storage else name
            child = QTreeWidgetItem([label, {"directory": "Папка", "file": "Файл"}.get(kind, "Недоступно"), display_size])
            icon = (QStyle.StandardPixmap.SP_DriveHDIcon if storage else
                    QStyle.StandardPixmap.SP_DirIcon if kind == "directory" else QStyle.StandardPixmap.SP_FileIcon)
            child.setIcon(0, self.style().standardIcon(icon))
            if storage:
                child.setText(1, "Накопитель")
                child.setToolTip(0, name)
            child.setData(0, Qt.ItemDataRole.UserRole, dict(obj))
            if obj.get("error"):
                child.setToolTip(0, str(obj["error"]))
                child.setDisabled(True)
            if kind == "directory":
                child.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
            item.addChild(child)
        if not children and not is_root:
            item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicatorWhenChildless)
        self.device_status.setToolTip("")
        if is_root:
            self.device_status.setText("Раскройте накопитель стрелкой слева или нажмите «Выбрать на телефоне…» для копирования на ПК." if children else
                                      "Накопители недоступны. Разблокируйте телефон и выберите передачу файлов по USB.")
        else:
            self.device_status.setText(f"Элементов в папке: {len(children)}.")

    def run_diagnostics(self):
        device = self.selected_device()
        if not device:
            self._show_error("Сначала выберите устройство.")
            return
        answer = QMessageBox.question(
            self, "Проверка передачи по USB",
            "Создать на телефоне временную папку, записать и прочитать тестовый файл, "
            "проверить его перезапись и удалить созданные для проверки файл и папку?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.diagnostics_button.setEnabled(False)
        worker = DiagnosticsWorker(device)
        worker.status.connect(lambda text: self.device_status.setText(_status_ru(text)))
        worker.completed.connect(self._diagnostics_complete)
        worker.failed.connect(self._diagnostics_failed)
        self._keep_thread(worker)

    def open_recovery_folder(self):
        recovery_dir = app_data_dir() / "recovery"
        if not recovery_dir.is_dir():
            QMessageBox.information(self, "Копии для восстановления", "Папка с резервными копиями ещё не создана.")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(recovery_dir))):
            self._show_error(f"Не удалось открыть папку восстановления:\n{recovery_dir}")

    def _diagnostics_complete(self, result):
        QMessageBox.information(
            self, "Диагностика USB",
            f"Найдено хранилищ: {result['root_objects']}\n"
            f"Запись и чтение: SHA-256 совпадает\n"
            f"Переименование: {'поддерживается' if result['rename_supported'] else 'недоступно'}\n"
            f"Проверка перезаписи: {'пройдена' if result['overwrite_supported'] else 'не подтверждена'}\n"
            f"Временная папка удалена",
        )

    def _diagnostics_failed(self, message):
        self._show_error("Не удалось завершить диагностику. При ошибке удаления проверьте указанную временную папку.\n\n" + message)

    def pick_source(self):
        path = QFileDialog.getExistingDirectory(self, "Выберите исходную папку на ПК", str(self._source or ""))
        if path:
            self._source = Path(path)
            self.source_label.setText(str(self._source))

    def pick_destination(self):
        path = QFileDialog.getExistingDirectory(self, "Выберите папку назначения на ПК", str(self._destination or ""))
        if path:
            self._destination = Path(path)
            self.destination_label.setText(str(self._destination))
            self.open_destination_button.setEnabled(True)
        return bool(path)

    def open_destination(self):
        if not self._destination or not self._destination.is_dir():
            self._show_error("Папка на ПК недоступна. Выберите другую папку.")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._destination))):
            self._show_error("Не удалось открыть выбранную папку в Проводнике.")

    def clear_phone_target(self):
        self.phone_target = None
        self.phone_path.clear()

    def pick_phone_folder(self):
        device = self.selected_device()
        if not device:
            self._show_error("Подключите телефон и выберите устройство.")
            return
        dialog = PhoneFolderDialog(self, device)
        try:
            if dialog.exec() and self.selected_device() == device:
                self.phone_target = dialog.trail[-1][0]
                self.phone_path.setText(dialog.path.text())
                return True
        finally:
            dialog.deleteLater()
        return False

    def _tree_basket(self):
        basket = SelectionBasket()
        for item in self.tree.selectedItems():
            if item.isDisabled():
                continue
            obj = item.data(0, Qt.ItemDataRole.UserRole)
            if not obj or not obj.get("name"):
                continue
            parents = []
            node = item.parent()
            while node is not None:
                parents.append(node.data(0, Qt.ItemDataRole.UserRole))
                node = node.parent()
            parents.reverse()
            ancestors = tuple(str(parent["object_id"]) for parent in parents)
            parts = tuple(str(parent["name"]) for parent in parents) + (str(obj["name"]),)
            basket.add(obj, ancestors, parts)
        return basket

    def _display_download_selection(self, basket):
        entries = list(basket.entries.values())
        count = len(entries)
        paths = [display_path(entry.parts) for entry in entries[:12]]
        if not count:
            self.phone_download_label.clear()
        elif count == 1:
            self.phone_download_label.setText(paths[0])
        else:
            folders = sum(entry.obj["kind"] == "directory" for entry in entries)
            self.phone_download_label.setText(f"Выбрано папок: {folders}, файлов: {count - folders}")
        if count > len(paths):
            paths.append(f"И ещё {count - len(paths)}…")
        self.phone_download_label.setToolTip("\n".join(paths))
        self.clear_phone_download_button.setEnabled(not self._threads and bool(count))

    def _tree_selection_changed(self):
        self._download_basket = None
        self._display_download_selection(self._tree_basket())

    def clear_phone_download(self):
        self.tree.clearSelection()
        self._download_basket = None
        self._display_download_selection(SelectionBasket())

    def pick_phone_download(self):
        device = self.selected_device()
        if not device:
            self._show_error("Подключите телефон и выберите устройство.")
            return False
        dialog = PhoneDownloadDialog(self, device, self._download_basket)
        try:
            if dialog.exec() and self.selected_device() == device:
                self.tree.clearSelection()
                self._download_basket = dialog.basket.copy()
                self._display_download_selection(self._download_basket)
                return True
        finally:
            dialog.deleteLater()
        return False

    def _selected_objects(self):
        return (self._download_basket or self._tree_basket()).objects()

    def start_upload(self):
        if not self._source or not self._source.is_dir():
            self.pick_source()
        if not self._source or not self._source.is_dir():
            return
        if not self.phone_target and not self.pick_phone_folder():
            return
        self._start_transfer("upload", source=self._source, remote_parent=self.phone_target)

    def start_download(self):
        if not self.selected_device():
            self._show_error("Подключите телефон и выберите устройство.")
            return
        if not self._download_basket and not self.tree.selectedItems():
            if not self.pick_phone_download():
                return
        try:
            objects = self._selected_objects()
        except ValueError as exc:
            self._show_error(str(exc))
            return
        if not objects:
            self._show_error("Выберите доступные файлы или папки на телефоне.")
            return
        if not self._destination or not self._destination.is_dir():
            if not self.pick_destination():
                return
        basket = self._download_basket or self._tree_basket()
        storages = [display_path(e.parts) for e in basket.entries.values()
                    if not e.ancestors and e.obj["kind"] == "directory"]
        if storages:
            answer = QMessageBox.question(
                self, "Копирование всего накопителя",
                f"Скопировать всё содержимое «{', '.join(storages)}» в папку {self._destination}?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._start_transfer("download", objects=objects, destination=self._destination)

    def _append_log(self, filename, size, action, result):
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        entry = {"time": datetime.now(timezone.utc).isoformat(), "path": filename,
                 "size": size, "action": action, "result": result}
        log_path = LOG_DIR / f"transfer-{datetime.now().strftime('%Y%m%d')}.jsonl"
        with log_path.open("a", encoding="utf-8") as output:
            output.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _start_transfer(self, direction, source=None, remote_parent=ROOT_OBJECT_ID,
                        objects=None, destination=None):
        device = self.selected_device()
        if not device:
            self._show_error("Выберите подключённое устройство.")
            return
        if self._worker and self._worker.isRunning():
            return
        self._transfer_started = self._sample_time = time.perf_counter()
        self._done_bytes = self._total_bytes = self._sample_bytes = 0
        self._show_stats(0)
        self._speed_timer.start()
        self.progress.resetFormat()
        self.current.setToolTip("")
        self.progress.setValue(0)
        self.current.setText("Подготовка к передаче…")
        self._worker = TransferWorker(direction, device, source, remote_parent,
                                      objects or [], destination, self.buffer.currentData(),
                                      self._append_log, self.verify_hash.isChecked())
        self._worker.total_ready.connect(self._set_total)
        self._worker.progress.connect(self._transfer_progress)
        self._worker.status.connect(lambda text: self.current.setText(_status_ru(text)))
        self._worker.log_entry.connect(self._display_log)
        self._worker.completed.connect(self._transfer_complete)
        self._worker.cancelled.connect(self._transfer_cancelled)
        self._worker.failed.connect(self._transfer_failed)
        self.cancel_button.setEnabled(True)
        self.pause_button.setEnabled(True)
        self.pause_button.setText("Пауза")
        self.upload_button.setEnabled(False)
        self.download_button.setEnabled(False)
        self._worker.finished.connect(self._transfer_thread_finished)
        self._keep_thread(self._worker)

    def _set_total(self, size):
        self._total_bytes = size
        self._show_stats(0)

    def _show_stats(self, rate):
        amount = f"{format_size(self._done_bytes)} из {format_size(self._total_bytes)}"
        speed = f"{rate:.2f}".replace(".", ",")
        self.stats.setText(f"Передано: {amount}     •     Скорость: {speed} МБ/с")

    def _refresh_speed(self):
        now = time.perf_counter()
        seconds = max(now - self._sample_time, 0.001)
        self._show_stats((self._done_bytes - self._sample_bytes) / seconds / 1024**2)
        self._sample_time, self._sample_bytes = now, self._done_bytes

    def _transfer_progress(self, filename, total_bytes, current, total_size, file_size, instant_rate, peak_rate):
        self._done_bytes, self._total_bytes = total_bytes, total_size
        self.current.setText(f"{filename} — {format_size(current)} из {format_size(file_size)}")
        if total_size:
            self.progress.setValue(min(1000, int(total_bytes * 1000 / total_size)))
            self.progress.setFormat(f"{self.progress.value() / 10:.1f} %".replace(".", ","))
        if self._transfer_started:
            elapsed = max(time.perf_counter() - self._transfer_started, 0.001)
            average = total_bytes / elapsed / 1024**2
            remaining = max(total_size - total_bytes, 0) / max(average * 1024**2, 1)
            self.current.setToolTip(
                f"В среднем: {average:.2f} МБ/с • Пик: {peak_rate:.2f} МБ/с • Осталось: {remaining:.0f} с"
                .replace(".", ",")
            )

    def _display_log(self, filename, size, action, result):
        action = {"copy": "Копирование", "overwrite": "Перезапись", "download": "Получение", "create directory": "Создание папки"}.get(action, action)
        result = "Успешно" if result == "success" else result.replace("error: ", "Ошибка: ", 1)
        self.log.appendPlainText(f"{datetime.now().strftime('%H:%M:%S')}  {action:<10} {format_size(size):>12}  {result}  {filename}")

    def _transfer_complete(self, summary):
        elapsed = max(summary.elapsed_seconds, 0.001)
        rate = summary.bytes_transferred / elapsed / (1024 * 1024)
        self._speed_timer.stop()
        self.current.setToolTip("")
        if not summary.errors:
            self.progress.resetFormat()
            self.progress.setValue(1000)
        rates = f"В среднем: {rate:.2f} МБ/с     •     Пик: {summary.peak_rate_mib_s:.2f} МБ/с"
        self.stats.setText(f"Передано: {format_size(summary.bytes_transferred)}     •     " + rates.replace(".", ","))
        self.current.setText(
            f"Передано файлов: {summary.succeeded}, перезаписано: {summary.overwritten}, "
            f"пропущено: {summary.skipped}, ошибок: {len(summary.errors)}. Время: {elapsed:.1f} с"
        )
        self.log.appendPlainText(f"Итог. Файлов: {summary.file_count}, папок: {summary.directory_count}, "
                                 f"успешно: {summary.succeeded}, пропущено: {summary.skipped}, ошибок: {len(summary.errors)}")
        if self._worker and self._worker.direction == "download" and summary.succeeded:
            self.log.appendPlainText(f"Папка на ПК: {self._destination}")
        for error in summary.errors:
            self.log.appendPlainText("Ошибка: " + error)
        for warning in summary.warnings:
            self.log.appendPlainText("Предупреждение: " + warning.removeprefix("WARNING: "))

    def _transfer_cancelled(self, reason):
        self._speed_timer.stop()
        self._show_stats(0)
        self.current.setText(f"Передача отменена. {_status_ru(reason)}")

    def _transfer_failed(self, message):
        self._speed_timer.stop()
        self._show_stats(0)
        self.current.setText(message.splitlines()[0] if message else "Ошибка передачи")
        self.log.appendPlainText("Ошибка: " + message)
        self._show_error(message)

    def _transfer_thread_finished(self):
        self.cancel_button.setEnabled(False)
        self.pause_button.setEnabled(False)
        self._worker = None

    def cancel_transfer(self):
        if self._worker:
            self._worker.cancel()
            self.current.setText("Запрошена отмена. Ожидаем завершения текущей операции…")

    def toggle_pause(self):
        if not self._worker:
            return
        if self.pause_button.text() == "Пауза":
            self._worker.pause()
            self.pause_button.setText("Продолжить")
            self.current.setText("Передача приостановится после текущего файла.")
        else:
            self._worker.resume()
            self.pause_button.setText("Пауза")
            self.current.setText("Возобновляем передачу…")

    def _show_error(self, message):
        QMessageBox.warning(self, "USB Turbo Transfer", str(message))


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("USB Turbo Transfer")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
