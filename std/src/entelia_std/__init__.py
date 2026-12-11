"""What every standard executor shares above the SDK (docs/spec/programs.md §1): the call protocol
(SEL3, ``protocol``), the program base with the environment and keyed calls (``base``), the Tool
record and its Worker discipline (SEL4, H_NR: ``tool``, ``runtime``), the scope order (SEL11,
``scope``), external authorization (SEL2, ``authz``) and credential mediation (SEL9,
``credentials``). No executor's backend is here: each package carries its own.
"""

from .runtime import serve

__all__ = ["serve"]
