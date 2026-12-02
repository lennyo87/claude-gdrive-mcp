"""trash_drive_file: trash and restore only, never a permanent delete."""

import asyncio
import inspect

import gdrive.drive_tools as dt


class _Req:
    def __init__(self, result):
        self._result = result

    def execute(self):
        return self._result


class _Files:
    def __init__(self, trashed):
        self.state = {"id": "f1", "name": "Bericht.pdf", "trashed": trashed}
        self.updates = []

    def get(self, **kw):
        return _Req(dict(self.state))

    def update(self, **kw):
        self.updates.append(kw)
        self.state.update(kw["body"])
        return _Req({**self.state, "webViewLink": "https://drive.google.com/x"})

    def delete(self, **kw):  # pragma: no cover - must never be called
        raise AssertionError("permanent delete must never be called")

    def emptyTrash(self, **kw):  # pragma: no cover
        raise AssertionError("emptyTrash must never be called")


class _Service:
    def __init__(self, trashed):
        self._files = _Files(trashed)

    def files(self):
        return self._files


# The undecorated function: (service, user_google_email, file_id, restore)
_raw = inspect.unwrap(dt.trash_drive_file)


def test_moves_to_trash():
    svc = _Service(trashed=False)
    out = asyncio.run(_raw(svc, "you@gmail.com", "f1"))
    assert svc._files.updates == [
        {
            "fileId": "f1",
            "body": {"trashed": True},
            "fields": "id, name, trashed, webViewLink",
            "supportsAllDrives": True,
        }
    ]
    assert "Moved to trash" in out and "Bericht.pdf" in out


def test_restores_from_trash():
    svc = _Service(trashed=True)
    out = asyncio.run(_raw(svc, "you@gmail.com", "f1", restore=True))
    assert svc._files.updates[0]["body"] == {"trashed": False}
    assert "Restored from trash" in out


def test_no_change_when_already_in_target_state():
    svc = _Service(trashed=True)
    out = asyncio.run(_raw(svc, "you@gmail.com", "f1"))
    assert svc._files.updates == []
    assert "already in the trash" in out
