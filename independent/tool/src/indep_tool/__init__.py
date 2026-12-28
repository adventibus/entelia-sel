"""An independent Tool executor: ``indep.notes``, a key-value notes store with outside effects.

Written from ``docs/spec/executors/tool.md`` Part I, ``docs/spec/executors/README.md`` and the Entelia SDK only.
"""

from .notes import Notes, NotesState

__all__ = ["Notes", "NotesState"]
