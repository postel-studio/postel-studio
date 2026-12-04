"""Layer-dependency registry tables (C06).

Each module owns one layer's slice of the old `LAYERS` dict; `scripts/gate-layers.py`
assembles them in the original order. `rules.py` holds the shared forbidden-prefix
tuples that the entries reference.
"""

from __future__ import annotations

from layer_tables.l0_github import LAYERS_L0_GITHUB
from layer_tables.l0_remote import LAYERS_L0_REMOTE
from layer_tables.l0_runtime import LAYERS_L0_RUNTIME
from layer_tables.l0_storage import LAYERS_L0_STORAGE
from layer_tables.l1 import LAYERS_L1
from layer_tables.l2 import LAYERS_L2
from layer_tables.l3_handlers import LAYERS_L3_HANDLERS
from layer_tables.l3_protocol import LAYERS_L3_PROTOCOL
from layer_tables.l4 import LAYERS_L4
from layer_tables.packages import LAYERS_PACKAGES

__all__ = [
    "LAYERS_L0_GITHUB",
    "LAYERS_L0_REMOTE",
    "LAYERS_L0_RUNTIME",
    "LAYERS_L0_STORAGE",
    "LAYERS_L1",
    "LAYERS_L2",
    "LAYERS_L3_HANDLERS",
    "LAYERS_L3_PROTOCOL",
    "LAYERS_L4",
    "LAYERS_PACKAGES",
]
