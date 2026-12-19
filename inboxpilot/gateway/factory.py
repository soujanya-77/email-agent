"""Gateway factory selecting MCP / REST and demo / Google backends."""

from __future__ import annotations

from ..config import Settings
from .base import WorkspaceGateway
from .demo import DemoWorkspaceGateway
from .google import GoogleWorkspaceGateway
from .mcp import McpWorkspaceGateway


async def create_gateway(settings: Settings, *, start: bool = True) -> WorkspaceGateway:
    settings.ensure_dirs()
    gateway: WorkspaceGateway
    if settings.workspace_transport == "mcp":
        gateway = McpWorkspaceGateway(settings)
    elif settings.workspace_mode == "demo":
        gateway = DemoWorkspaceGateway(
            settings.data_dir,
            owner_name=settings.owner_name,
            owner_email=settings.owner_email,
            tz_name=settings.timezone,
        )
    else:
        gateway = GoogleWorkspaceGateway(settings)
    if start:
        await gateway.start()
    return gateway
