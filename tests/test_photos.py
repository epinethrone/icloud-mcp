"""Photos through the Mac helper: tools only when ENABLE_PHOTOS is on, exactly the given arguments go to the Mac, the size and
limit caps are applied on the server, and the helper runs the PhotoKit program with one JSON argument. Read-only by construction:
the operation table has no Photos write operation at all."""
import asyncio
import dataclasses
import json

import pytest

from icloud_mcp import bridge as bridge_mod
from icloud_mcp.config import Settings
from icloud_mcp.server import create_server

FOUND = {"photos": [{"id": "ABC/L0/001", "filename": "IMG_0001.HEIC", "media_type": "image", "created": "2026-09-01T12:00:00Z",
                     "width": 4032, "height": 3024, "favorite": False, "hidden": False}], "total_matched": 1, "returned": 1}


@pytest.fixture
def s(tmp_path, monkeypatch):
    for k, v in dict(ICLOUD_USERNAME="me@icloud.com", ICLOUD_APP_PASSWORD="pw", DATA_DIR=str(tmp_path),
                     MCP_PUBLIC_URL="https://mcp.example.com", MCP_OWNER_PASSWORD="o" * 16, BRIDGE_TOKEN="b" * 40,
                     ENABLE_PHOTOS="true").items():
        monkeypatch.setenv(k, v)
    return Settings.from_env()


def tools(settings):
    async def go():
        mcp, _ = create_server(settings)
        return {t.name for t in await mcp.list_tools()}
    return asyncio.run(go())


def test_photos_tools_exist_only_when_enabled(s):
    assert {"photos_search_photos", "photos_list_albums", "photos_get_photo", "photos_get_photo_data"} <= tools(s)
    assert not {"photos_search_photos", "photos_list_albums", "photos_get_photo", "photos_get_photo_data"} & tools(dataclasses.replace(s, enable_photos=False))
    assert s.bridge_enabled and "icloud_get_helper_status" in tools(s)                 # Photos alone starts the Mac bridge


def test_photos_is_read_only_in_the_operation_table():
    assert {op for op in bridge_mod.OPS if op.startswith("photos_")} == {"photos_search", "photos_albums", "photos_metadata", "photos_data", "photos_status"}
    assert bridge_mod.OP_MIN_HELPER["photos_search"] == "0.9.9"


def test_exactly_the_given_arguments_go_to_the_mac_and_caps_are_applied(s):
    seen = []

    async def go():
        mcp, _ = create_server(s)
        mcp._icloud_bridge.call = lambda op, a=None: seen.append((op, a)) or FOUND
        await mcp.call_tool("photos_search_photos", {"after": "2026-09-01", "place": "Utrecht", "limit": 500})
        await mcp.call_tool("photos_list_albums", {})
        await mcp.call_tool("photos_get_photo", {"photo_id": "ABC/L0/001"})
        await mcp.call_tool("photos_get_photo_data", {"photo_id": "ABC/L0/001", "size": "preview", "max_bytes": 99_000_000})
    asyncio.run(go())
    assert seen == [("photos_search", {"after": "2026-09-01", "place": "Utrecht", "limit": 200}),
                    ("photos_albums", {}),
                    ("photos_metadata", {"id": "ABC/L0/001"}),
                    ("photos_data", {"id": "ABC/L0/001", "size": "preview", "max_bytes": 7340032})]


def test_the_helper_runs_the_photos_program_with_one_json_argument():
    import importlib.util
    import pathlib
    path = pathlib.Path(__file__).resolve().parents[1] / "mac-helper" / "icloud_mac_helper.py"
    spec = importlib.util.spec_from_file_location("helper_for_photos", path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    cmd = helper.build_command("photos_search", {"keyword": "screenshot"})
    assert cmd[0].endswith("bin/photos-cli") and cmd[1] == "photos_search" and json.loads(cmd[2]) == {"keyword": "screenshot"}
    assert helper.VERSION == "0.9.11"


def test_instructions_with_photos_name_only_offered_tools(s):
    import re
    mcp, _ = create_server(s)
    offered = {t.name for t in asyncio.run(mcp.list_tools())}
    every = tools(dataclasses.replace(s, enable_reminders=True, enable_notes=True, enable_drive=True, enable_maps=True))
    named = set(re.findall(r"\b(?:" + "|".join(sorted(every, key=len, reverse=True)) + r")\b", mcp.instructions))
    assert "photos_search_photos" in mcp.instructions and named <= offered, named - offered
    assert len(mcp.instructions) <= 10500
