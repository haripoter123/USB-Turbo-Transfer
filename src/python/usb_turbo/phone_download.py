from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QStyle, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from .phone_folder import storage_label
from .transfer import ROOT_OBJECT_ID, format_size, validate_component
from .workers import ChildrenWorker


def display_path(parts):
    return " / ".join((storage_label(parts[0]), *parts[1:])) if parts else ""


@dataclass(frozen=True)
class SelectedPhoneObject:
    obj: dict
    ancestors: tuple[str, ...]
    parts: tuple[str, ...]


class SelectionBasket:
    """Keep explicit choices across folder changes without double-copying children."""

    def __init__(self, entries=()):
        self.entries = {str(entry.obj["object_id"]): entry for entry in entries}

    def copy(self):
        return SelectionBasket(self.entries.values())

    def covered(self, ancestors):
        return any(ancestor in self.entries for ancestor in ancestors)

    def add(self, obj, ancestors, parts):
        object_id = str(obj.get("object_id", ""))
        if (not object_id or object_id == ROOT_OBJECT_ID or obj.get("error")
                or obj.get("kind") not in ("file", "directory") or self.covered(ancestors)):
            return
        if obj["kind"] == "directory":
            for key, entry in list(self.entries.items()):
                if object_id in entry.ancestors:
                    del self.entries[key]
        self.entries[object_id] = SelectedPhoneObject(dict(obj), tuple(ancestors), tuple(parts))

    def remove(self, object_id):
        self.entries.pop(str(object_id), None)

    def objects(self):
        entries = list(self.entries.values())
        if not entries:
            return []
        common = 0
        for parents in zip(*(entry.ancestors for entry in entries)):
            if all(parent == parents[0] for parent in parents):
                common += 1
            else:
                break
        result = []
        paths = []
        for entry in entries:
            obj = dict(entry.obj)
            path = entry.parts[common:]
            if not path:
                path = (str(obj["name"]),)
            for part in path:
                try:
                    validate_component(part)
                except ValueError as exc:
                    raise ValueError(f"Windows не может сохранить имя «{part}». "
                                     "Переименуйте объект на телефоне или снимите отметку.") from exc
            paths.append(tuple(part.casefold() for part in path))
            obj["destination_relative"] = "/".join(path)
            result.append(obj)
        paths.sort()
        for first, second in zip(paths, paths[1:]):
            if second[:len(first)] == first:
                raise ValueError("Выбранные объекты имеют одинаковые пути назначения. "
                                 "Скопируйте их в разные папки, чтобы не заменить один другим.")
        return result


class PhoneDownloadDialog(QDialog):
    """Read-only MTP browser with a persistent multi-folder selection basket."""

    def __init__(self, parent, device, basket=None):
        super().__init__(parent)
        self.device = device
        self.basket = basket.copy() if basket is not None else SelectionBasket()
        self.trail = [(ROOT_OBJECT_ID, "Телефон")]
        self._loading = False
        self.setWindowTitle("Что копировать с телефона")
        self.resize(800, 600)
        layout = QVBoxLayout(self)
        self.path = QLabel()
        self.path.setTextFormat(Qt.TextFormat.PlainText)
        self.path.setWordWrap(True)
        self.path.setStyleSheet("font-weight: 600; padding: 4px 0;")
        layout.addWidget(self.path)

        nav = QHBoxLayout()
        self.up = QPushButton("Назад")
        self.up.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ArrowUp))
        self.retry = QPushButton("Обновить")
        self.whole_folder = QPushButton("Выбрать эту папку")
        self.select_all = QPushButton("Отметить всё в папке")
        self.unselect_all = QPushButton("Снять отметки в папке")
        for button in (self.up, self.retry, self.whole_folder, self.select_all, self.unselect_all):
            button.setAutoDefault(False)
            nav.addWidget(button)
        layout.addLayout(nav)

        self.items = QTreeWidget()
        self.items.setHeaderLabels(["Файл / папка", "Тип", "Размер"])
        self.items.setRootIsDecorated(False)
        self.items.setUniformRowHeights(True)
        self.items.setColumnWidth(0, 410)
        self.items.setColumnWidth(1, 135)
        layout.addWidget(self.items, 3)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.selected_label = QLabel()
        layout.addWidget(self.selected_label)
        self.selected = QListWidget()
        self.selected.setUniformItemSizes(True)
        self.selected.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        layout.addWidget(self.selected, 2)

        footer = QHBoxLayout()
        self.remove = QPushButton("Убрать из выбора")
        self.clear = QPushButton("Очистить выбор")
        self.confirm = QPushButton("Выбрать")
        cancel = QPushButton("Отмена")
        for button in (self.remove, self.clear, self.confirm, cancel):
            footer.addWidget(button)
            button.setAutoDefault(False)
        layout.addLayout(footer)

        self.up.clicked.connect(self.go_up)
        self.retry.clicked.connect(self.load)
        self.whole_folder.clicked.connect(self.select_folder)
        self.select_all.clicked.connect(self.mark_current)
        self.unselect_all.clicked.connect(self.unmark_current)
        self.items.itemActivated.connect(self.enter)
        self.items.itemChanged.connect(self.changed)
        self.remove.clicked.connect(self.remove_selected)
        self.selected.itemSelectionChanged.connect(self.update_controls)
        self.clear.clicked.connect(self.clear_selection)
        self.confirm.clicked.connect(self.accept_selection)
        cancel.clicked.connect(self.reject)
        self.load()

    @property
    def ancestors(self):
        return tuple(str(object_id) for object_id, _ in self.trail[1:])

    @property
    def path_parts(self):
        return tuple(name for _, name in self.trail[1:])

    def enter(self, item, _column=0):
        obj = item.data(0, Qt.ItemDataRole.UserRole)
        if self._loading or not obj or item.isDisabled():
            return
        if obj.get("kind") == "directory":
            self.trail.append((str(obj["object_id"]), str(obj["name"])))
            self.load()
        elif item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            item.setCheckState(0, Qt.CheckState.Unchecked if item.checkState(0) == Qt.CheckState.Checked
                               else Qt.CheckState.Checked)

    def select_folder(self):
        if not self.whole_folder.isEnabled():
            return
        object_id, name = self.trail[-1]
        single = not self.basket.entries
        self.basket.add({"object_id": object_id, "name": name, "kind": "directory"},
                        self.ancestors[:-1], self.path_parts)
        self.sync()
        if single:
            self.accept_selection()

    def go_up(self):
        if not self._loading and len(self.trail) > 1:
            self.trail.pop()
            self.load()

    def load(self):
        if self._loading:
            return
        self._loading = True
        self._listed = False
        self.path.setText("Телефон" + (" / " + display_path(self.path_parts) if self.path_parts else ""))
        self.items.clear()
        self.status.setText("Читаем содержимое телефона…")
        self.sync()
        worker = ChildrenWorker(self.device, self.trail[-1][0], self.parentWidget().browser)
        worker.completed.connect(self.loaded)
        worker.failed.connect(self.failed)
        self.parentWidget()._keep_thread(worker)

    def loaded(self, parent_id, objects):
        if parent_id != self.trail[-1][0]:
            return
        self._loading = False
        self._listed = True
        root = parent_id == ROOT_OBJECT_ID
        self.items.blockSignals(True)
        for obj in sorted(objects, key=lambda x: (x.get("kind") != "directory",
                                                   str(x.get("name", "")).casefold())):
            name = str(obj.get("name") or "<без имени>")
            if (not obj.get("object_id") or not obj.get("name") or obj.get("error")
                    or obj.get("kind") not in ("directory", "file")):
                reason = str(obj.get("error") or "Объект недоступен для копирования")
                item = QTreeWidgetItem([name, "Недоступно", "—"])
                item.setToolTip(0, reason)
                item.setToolTip(1, reason)
                self.items.addTopLevelItem(item)
                item.setDisabled(True)
                continue
            is_dir = obj["kind"] == "directory"
            storage = root and is_dir
            item = QTreeWidgetItem([storage_label(name) if storage else name,
                                    "Накопитель" if storage else ("Папка" if is_dir else "Файл"),
                                    "—" if is_dir else format_size(int(obj.get("size", 0)))])
            icon = (QStyle.StandardPixmap.SP_DriveHDIcon if storage else
                    QStyle.StandardPixmap.SP_DirIcon if is_dir else QStyle.StandardPixmap.SP_FileIcon)
            item.setIcon(0, self.style().standardIcon(icon))
            item.setData(0, Qt.ItemDataRole.UserRole, dict(obj))
            self.items.addTopLevelItem(item)
        self.items.blockSignals(False)
        if root:
            self.status.setText("Откройте накопитель двойным щелчком. Галочка выбирает весь накопитель."
                                if objects else "Разблокируйте телефон, включите передачу файлов и нажмите «Обновить».")
        else:
            self.status.setText("Отметьте файлы или папки галочками. Двойной щелчок или Enter открывает папку."
                                if objects else "Папка пуста. Её можно скопировать целиком.")
        self.sync()

    def failed(self, message):
        self._loading = False
        self.status.setText("Не удалось прочитать папку. Проверьте USB и нажмите «Обновить».\n" + message)
        self.sync()

    def changed(self, item, column):
        if column != 0 or self._loading:
            return
        obj = item.data(0, Qt.ItemDataRole.UserRole)
        if not obj:
            return
        if item.checkState(0) == Qt.CheckState.Checked:
            self.basket.add(obj, self.ancestors, self.path_parts + (str(obj["name"]),))
        else:
            self.basket.remove(obj["object_id"])
        self.sync()

    def mark_current(self):
        if not self._loading:
            for i in range(self.items.topLevelItemCount()):
                obj = self.items.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)
                if obj:
                    self.basket.add(obj, self.ancestors, self.path_parts + (str(obj["name"]),))
            self.sync()

    def unmark_current(self):
        if not self._loading:
            for i in range(self.items.topLevelItemCount()):
                obj = self.items.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)
                if obj:
                    self.basket.remove(obj["object_id"])
            self.sync()

    def remove_selected(self):
        for item in self.selected.selectedItems():
            self.basket.remove(item.data(Qt.ItemDataRole.UserRole))
        self.sync()

    def clear_selection(self):
        self.basket.entries.clear()
        self.sync()

    def sync(self):
        covered = self.basket.covered(self.ancestors)
        self._available = 0
        self.items.blockSignals(True)
        for i in range(self.items.topLevelItemCount()):
            item = self.items.topLevelItem(i)
            obj = item.data(0, Qt.ItemDataRole.UserRole)
            if not obj:
                continue
            self._available += 1
            flags = item.flags()
            item.setFlags(flags & ~Qt.ItemFlag.ItemIsUserCheckable if covered
                          else flags | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Checked if covered or str(obj["object_id"]) in self.basket.entries
                               else Qt.CheckState.Unchecked)
            item.setToolTip(0, "Входит в уже выбранную папку" if covered else str(obj["name"]))
        self.items.blockSignals(False)
        self.selected.clear()
        known_size = 0
        folders = 0
        for object_id, entry in self.basket.entries.items():
            is_dir = entry.obj["kind"] == "directory"
            folders += int(is_dir)
            if not is_dir:
                known_size += int(entry.obj.get("size", 0))
            row = QListWidgetItem(display_path(entry.parts) + ("  [папка]" if is_dir else ""))
            row.setToolTip(row.text())
            row.setData(Qt.ItemDataRole.UserRole, object_id)
            self.selected.addItem(row)
        count = len(self.basket.entries)
        extra = "Размер папок будет подсчитан перед копированием" if folders else format_size(known_size)
        self.selected_label.setText(f"Выбрано папок: {folders}, файлов: {count - folders}    •    {extra}")
        self.confirm.setText(f"Выбрать ({count})")
        self.update_controls()

    def update_controls(self):
        idle = not self._loading
        self.up.setEnabled(idle and len(self.trail) > 1)
        self.retry.setEnabled(idle)
        self.items.setEnabled(idle)
        inside = len(self.trail) > 1
        enabled = idle and self._listed and inside and not self.basket.covered(self.ancestors)
        action = "Добавить" if self.basket.entries else "Выбрать"
        self.whole_folder.setText(action + (" накопитель" if len(self.trail) == 2 else " эту папку"))
        self.whole_folder.setEnabled(enabled)
        self.select_all.setEnabled(enabled and bool(self._available))
        self.unselect_all.setEnabled(enabled and bool(self._available))
        self.confirm.setEnabled(idle and bool(self.basket.entries))
        self.remove.setEnabled(idle and bool(self.selected.selectedItems()))
        self.clear.setEnabled(idle and bool(self.basket.entries))

    def accept_selection(self):
        try:
            objects = self.basket.objects()
        except ValueError as exc:
            QMessageBox.warning(self, "Выбор файлов", str(exc))
            return
        if objects and not self._loading:
            self.accept()
