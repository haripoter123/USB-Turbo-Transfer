from unittest.mock import patch
from pathlib import Path

from PySide6.QtCore import Qt

from usb_turbo.main import MainWindow
from usb_turbo.phone_download import PhoneDownloadDialog, SelectionBasket
from usb_turbo.transfer import download_selection


def obj(id, name, kind="file", size=10):
    return {"object_id": id, "name": name, "kind": kind, "size": size}


def test_multi_folder_and_parent_dedup():
    b = SelectionBasket()
    b.add(obj("a", "photo.jpg"), ("memory", "dcim"), ("Memory", "DCIM", "photo.jpg"))
    b.add(obj("b", "photo.jpg"), ("memory", "pictures"), ("Memory", "Pictures", "photo.jpg"))
    assert [x["destination_relative"] for x in b.objects()] == ["DCIM/photo.jpg", "Pictures/photo.jpg"]
    b.add(obj("dcim", "DCIM", "directory"), ("memory",), ("Memory", "DCIM"))
    assert set(b.entries) == {"b", "dcim"}
    b.add(obj("a", "photo.jpg"), ("memory", "dcim"), ("Memory", "DCIM", "photo.jpg"))
    assert set(b.entries) == {"b", "dcim"}
    b.remove("dcim")
    assert b.objects()[0]["destination_relative"] == "photo.jpg"


def test_across_storages():
    b = SelectionBasket()
    b.add(obj("a", "photo.jpg"), ("memory", "dcim"), ("Memory", "DCIM", "photo.jpg"))
    b.add(obj("b", "photo.jpg"), ("sd", "sd-dcim"), ("SD", "DCIM", "photo.jpg"))
    assert [x["destination_relative"] for x in b.objects()] == ["Memory/DCIM/photo.jpg", "SD/DCIM/photo.jpg"]


def test_rejects_same_destination_and_invalid_objects():
    b = SelectionBasket()
    b.add(obj("bad", "bad", "unsupported"), ("memory",), ("Memory", "bad"))
    b.add({**obj("broken", "bad"), "error": "unavailable"}, ("memory",), ("Memory", "bad"))
    assert not b.entries
    b.add(obj("a", "PHOTO.jpg"), ("memory",), ("Memory", "PHOTO.jpg"))
    b.add(obj("b", "photo.jpg"), ("memory",), ("Memory", "photo.jpg"))
    import pytest
    with pytest.raises(ValueError):
        b.objects()


class FakeBrowser:
    def __init__(self):
        self.storage = {
            "DEVICE": [obj("memory", "Memory", "directory")],
            "memory": [obj("dcim", "DCIM", "directory"), obj("pictures", "Pictures", "directory")],
            "dcim": [obj("a", "one.jpg"), obj("ignore", "ignore.jpg")],
            "pictures": [obj("b", "two.jpg")],
        }

    def children(self, device_id, parent_id):
        assert device_id == "phone"
        return self.storage[parent_id]

    def close(self):
        pass


def test_dialog_and_main_download_only_checked(qtbot, tmp_path):
    with patch.object(MainWindow, "refresh_devices"):
        window = MainWindow()
    qtbot.addWidget(window)
    window.browser = FakeBrowser()
    window.devices.blockSignals(True)
    window.devices.addItem("Phone", "phone")
    window.devices.blockSignals(False)
    dialog = PhoneDownloadDialog(window, "phone")
    qtbot.addWidget(dialog)

    def await_list():
        qtbot.waitUntil(lambda: not dialog._loading and not window._threads, timeout=5000)

    def item(name):
        return next(dialog.items.topLevelItem(i) for i in range(dialog.items.topLevelItemCount())
                    if dialog.items.topLevelItem(i).text(0) == name)

    await_list()
    dialog.enter(item("Memory"))
    await_list()
    dialog.enter(item("DCIM"))
    await_list()
    item("one.jpg").setCheckState(0, Qt.CheckState.Checked)
    assert dialog.selected.count() == 1
    dialog.go_up()
    await_list()
    dialog.enter(item("Pictures"))
    await_list()
    item("two.jpg").setCheckState(0, Qt.CheckState.Checked)
    assert dialog.selected.count() == 2
    dialog.accept_selection()
    assert dialog.result() == dialog.DialogCode.Accepted

    window._download_basket = dialog.basket.copy()
    window._destination = Path(tmp_path)
    with patch.object(window, "_start_transfer") as start:
        window.start_download()
    start.assert_called_once()
    args, kwargs = start.call_args
    assert args == ("download",)
    assert kwargs["destination"] == tmp_path
    assert [item["object_id"] for item in kwargs["objects"]] == ["a", "b"]
    assert [item["destination_relative"] for item in kwargs["objects"]] == ["DCIM/one.jpg", "Pictures/two.jpg"]
    window.clear_phone_download()
    assert window._download_basket is None


def test_open_folder_to_pc(qtbot, tmp_path, monkeypatch):
    """Exercise the two pickers, nested files, empty folders and the space check together."""
    import pytest
    from types import SimpleNamespace

    monkeypatch.setenv("USB_TURBO_DATA_DIR", str(tmp_path / "state"))
    with patch.object(MainWindow, "refresh_devices"):
        window = MainWindow()
    qtbot.addWidget(window)
    window.browser = FakeBrowser()
    window.browser.storage["dcim"] = [obj("sub", "Фото", "directory"), obj("empty", "Empty", "directory")]
    window.browser.storage["sub"] = [obj("test", "снимок.jpg", size=5)]
    window.browser.storage["empty"] = []
    window.devices.addItem("Phone", "phone")
    qtbot.waitUntil(lambda: not window._threads)
    window.show()

    def choose(dialog):
        for name in ("Memory", "DCIM"):
            qtbot.waitUntil(lambda: not dialog._loading and not window._threads)
            item = dialog.items.topLevelItem(0)
            assert item.text(0) == name
            dialog.enter(item)
        qtbot.waitUntil(lambda: not dialog._loading and not window._threads)
        dialog.whole_folder.click()
        return dialog.result()

    out = tmp_path / "ПК"
    out.mkdir()
    with patch.object(PhoneDownloadDialog, "exec", choose):
        window.pick_phone_download_button.click()
    assert window.phone_download_label.text() == "Memory / DCIM"
    with patch("usb_turbo.main.QFileDialog.getExistingDirectory", return_value=str(out)):
        window.choose_destination.click()
    with patch.object(window, "_start_transfer") as start:
        window.download_button.click()
    args, options = start.call_args
    assert args == ("download",) and options["destination"] == out

    class Phone:
        def __init__(self):
            self.reads = []

        def children(self, oid):
            self.reads.append(oid)
            return window.browser.children("phone", oid)

        def download(self, oid, path, chunk_size, progress):
            assert oid == "test"
            Path(path).write_bytes(b"photo")
            progress(5)
            return 5

    totals = []
    phone = Phone()
    def copy():
        return download_selection("phone", **options, session=phone, cancel=lambda: False,
                                  progress=lambda *_: None, log=lambda *_: None, total_ready=totals.append)

    with patch("usb_turbo.transfer.shutil.disk_usage", return_value=SimpleNamespace(free=4)):
        with pytest.raises(OSError, match="Недостаточно места на ПК"):
            copy()
    assert not list(out.iterdir())
    phone.reads.clear()
    result = copy()
    assert not result.errors and result.succeeded == 1 and totals == [5]
    assert phone.reads == ["dcim", "sub", "empty"]
    assert (out / "DCIM/Фото/снимок.jpg").read_bytes() == b"photo"
    assert (out / "DCIM/Empty").is_dir()
    window.load_root()
    qtbot.waitUntil(lambda: not window._threads)
    assert not window.phone_download_label.text()
