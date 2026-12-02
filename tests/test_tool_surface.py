"""The connector exposes Drive tools only, and none that share or delete."""

import asyncio

from core.server import server
import gdrive.drive_tools  # noqa: F401  (registers the tools)

EXPECTED_DRIVE_TOOLS = {
    "search_files",
    "list_recent_files",
    "get_file_metadata",
    "read_file_content",
    "download_file_content",
    "list_drive_items",
    "create_drive_folder",
    "create_file",
    "create_resumable_upload_session",
    "import_to_google_doc",
    "copy_drive_file",
    "update_drive_file",
    "trash_drive_file",
    "get_drive_shareable_link",
    "get_drive_file_permissions",
    "check_drive_file_public_access",
}

FORBIDDEN_TOOLS = {
    "manage_drive_access",
    "set_drive_file_permissions",
    "docs_get",
    "docs_batch_update",
    "docs_replace_all_text",
    "spreadsheets_get",
    "spreadsheets_batch_update",
    "presentations_get",
    "presentations_batch_update",
}


def _tool_names():
    return {t.name for t in asyncio.run(server.list_tools())}


def test_drive_tools_present():
    names = _tool_names()
    assert EXPECTED_DRIVE_TOOLS <= names


def test_sharing_and_workspace_editor_tools_removed():
    assert not (FORBIDDEN_TOOLS & _tool_names())


def test_only_drive_tools_besides_legacy_auth():
    # start_google_auth exists for stdio/legacy mode only and is hidden when
    # OAuth 2.1 is on (filter_server_tools).
    assert _tool_names() - EXPECTED_DRIVE_TOOLS <= {"start_google_auth"}


def test_no_permanent_delete_or_permission_writes_in_drive_code():
    import inspect

    src = inspect.getsource(gdrive.drive_tools)
    for needle in (
        "files().delete",
        ".emptyTrash",
        "permissions().create",
        "permissions().update",
        "permissions().delete",
        "transferOwnership",
        "writersCanShare\"] =",
    ):
        assert needle not in src, needle


def test_update_drive_file_has_no_sharing_parameters():
    import inspect

    params = inspect.signature(gdrive.drive_tools.update_drive_file).parameters
    assert "writers_can_share" not in params
    assert "copy_requires_writer_permission" not in params
    # rename and move stay; trash has its own tool
    for p in ("name", "add_parents", "remove_parents"):
        assert p in params
    assert "trashed" not in params


def test_trash_tool_signature():
    import inspect

    params = inspect.signature(gdrive.drive_tools.trash_drive_file).parameters
    assert "file_id" in params and "restore" in params
    assert not ({"trashed", "delete", "permanent"} & set(params))
    assert params["restore"].default is False


def test_scopes_are_drive_only():
    from auth.scopes import get_scopes_for_tools

    scopes = set(get_scopes_for_tools(["drive"]))
    assert not any("spreadsheets" in s or "presentations" in s for s in scopes)
    assert "https://www.googleapis.com/auth/drive" in scopes
