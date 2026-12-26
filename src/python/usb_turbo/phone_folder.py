from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QPushButton, QVBoxLayout, QStyle,
)

from .transfer import ROOT_OBJECT_ID
from .workers import ChildrenWorker


def storage_label(name: str) -> str:
    normalized = name.strip().casefold()
    if normalized in {"internal storage", "internal shared storage", "phone storage",
                      "внутренний общий накопитель", "внутренняя память"}:
        return "Память телефона"
    if normalized in {"sd card", "sd-карта", "sd-карта памяти", "external sd card"}:
        return "SD-карта"
    return name


class PhoneFolderDialog(QDialog):
    """Browse only real WPD directories and return the opened folder's ID."""

    def __init__(self, parent, device):
        super().__init__(parent)
        self.device = device
        self.trail = [(ROOT_OBJECT_ID, "Телефон")]
        self.setWindowTitle("Куда сохранить на телефоне")
        self.resize(560, 420)
        layout = QVBoxLayout(self)
        self.path = QLabel()
        self.path.setTextFormat(Qt.TextFormat.PlainText)
        self.path.setWordWrap(True)
        layout.addWidget(self.path)
        self.folders = QListWidget()
        layout.addWidget(self.folders)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.up = QPushButton("Назад")
        self.retry = QPushButton("Обновить")
        self.choose = QPushButton("Выбрать эту папку")
        cancel = QPushButton("Отмена")
        for button in (self.up, self.retry, self.choose, cancel):
            row.addWidget(button)
            button.setAutoDefault(False)
        self.up.clicked.connect(self.go_up)
        self.retry.clicked.connect(self.load)
        self.choose.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        self.folders.itemActivated.connect(self.enter)
        self.load()

    def enter(self, item):
        self.trail.append((item.data(Qt.ItemDataRole.UserRole), item.text()))
        self.load()

    def go_up(self):
        self.trail.pop()
        self.load()

    def load(self):
        self.path.setText(" / ".join(name for _, name in self.trail))
        self.folders.clear()
        self.up.setEnabled(False)
        self.retry.setEnabled(False)
        self.choose.setEnabled(False)
        self.status.setText("Читаем список папок на телефоне…")
        worker = ChildrenWorker(self.device, self.trail[-1][0], self.parentWidget().browser)
        worker.completed.connect(self.loaded)
        worker.failed.connect(self.failed)
        self.parentWidget()._keep_thread(worker)

    def loaded(self, parent_id, objects):
        if parent_id != self.trail[-1][0]:
            return
        for obj in sorted(objects, key=lambda x: str(x.get("name", "")).casefold()):
            if obj.get("kind") == "directory" and not obj.get("error"):
                storage = parent_id == ROOT_OBJECT_ID
                icon = QStyle.StandardPixmap.SP_DriveHDIcon if storage else QStyle.StandardPixmap.SP_DirIcon
                name = obj["name"]
                item = QListWidgetItem(self.style().standardIcon(icon),
                                       storage_label(name) if storage else name, self.folders)
                item.setToolTip(name)
                item.setData(Qt.ItemDataRole.UserRole, obj["object_id"])
        inside = len(self.trail) > 1
        self.up.setEnabled(inside)
        self.retry.setEnabled(True)
        self.choose.setEnabled(inside)
        if self.folders.count():
            self.status.setText("Откройте папку двойным щелчком или нажмите Enter." if inside
                                else "Откройте нужное хранилище двойным щелчком или нажмите Enter.")
        else:
            self.status.setText("Вложенных папок нет." if inside else "Хранилища недоступны. Разблокируйте телефон и нажмите «Обновить».")

    def failed(self, message):
        self.up.setEnabled(len(self.trail) > 1)
        self.retry.setEnabled(True)
        self.status.setText("Не удалось открыть папку. Разблокируйте телефон, выберите USB-режим «Передача файлов» и нажмите «Обновить».\n" + message)
