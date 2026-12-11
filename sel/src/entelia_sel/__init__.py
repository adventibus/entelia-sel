"""The shared library of the standard Entelia Agent System (docs/spec/programs.md): the SEL
protocol, the program base (``Std``, ``ToolService``), the SEL Worker runtime (``serve``, named by
every package's manifest), the adapters, the contract checkers and the standard configuration.
The programs are the executor packages in ``packages/``; the SDK (``entelia.packages``,
``entelia-worker``) finds and runs them."""

from .runtime import serve
from .standard import m0

__all__ = ["m0", "serve"]
