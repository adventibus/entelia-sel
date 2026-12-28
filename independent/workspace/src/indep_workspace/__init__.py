"""An independent Workspace (docs/spec/executors/workspace.md Part I), written from the contract and the Entelia SDK
only: its own request checks, its own filesystem storage, its own state."""

from .program import Workspace, WorkspaceState

__all__ = ["Workspace", "WorkspaceState"]
