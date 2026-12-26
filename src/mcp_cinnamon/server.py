"""Register explicit operations only, with separate MCP read/write annotations."""

from collections.abc import Callable
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from . import service as api

READ: tuple[Callable[..., Any], ...] = (
    api.inspect_desktop,
    api.list_windows,
    api.list_workspaces,
    api.list_monitors,
    api.list_applications,
    api.list_layouts,
    api.preview_layout,
)
WRITE: tuple[Callable[..., Any], ...] = (
    api.focus_window,
    api.move_window,
    api.resize_window,
    api.maximize_window,
    api.minimize_window,
    api.switch_workspace,
    api.move_to_workspace,
    api.create_workspace,
    api.launch_application,
    api.save_layout,
    api.restore_layout,
    api.undo_layout,
    api.send_notification,
    api.label_window,
)


def build() -> FastMCP:
    mcp = FastMCP(
        "mcp-cinnamon",
        instructions="Cinnamon X11. Workspaces start at 1. Preview before restoring. Never infer window identities from order.",
    )
    for function in READ + WRITE:
        read = function in READ
        mcp.add_tool(
            function,
            annotations=ToolAnnotations(
                readOnlyHint=read,
                destructiveHint=False,
                idempotentHint=read,
                openWorldHint=function == api.launch_application,
            ),
        )
    return mcp
