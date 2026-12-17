"""What a stand-in for the SDK's activation answers when a Tool runs without a Worker."""

from entelia import errors


class NoEngine:
    def outcome(self, x: int, n: int) -> None:
        """There is no Engine to ask: what it knows of a commit is not known now."""
        raise errors.Unavailable("no Engine")
