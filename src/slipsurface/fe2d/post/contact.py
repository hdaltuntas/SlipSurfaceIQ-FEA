"""Contact-audit family entry point.

The individual modules keep their own evidence dictionaries; this facade only
groups the read-only per-stage contact checks.
"""

from .contact_activation_equilibrium import contact_activation_equilibrium_by_stage
from .contact_equilibrium import contact_equilibrium_by_stage, contact_stage_equilibrium
from .contact_history import contact_history_segments, contact_point_history
from .contact_partial_equilibrium import contact_partial_equilibrium_by_stage
from .contact_resultants import contact_resultants, moment_origin
from .contact_results import contact_points, normal_contact_tags
from .contact_support_equilibrium import contact_support_equilibrium_by_stage
from .contact_topology_equilibrium import contact_topology_equilibrium_by_stage

__all__ = [
    "contact_activation_equilibrium_by_stage",
    "contact_equilibrium_by_stage",
    "contact_history_segments",
    "contact_partial_equilibrium_by_stage",
    "contact_point_history",
    "contact_points",
    "contact_resultants",
    "contact_stage_equilibrium",
    "contact_support_equilibrium_by_stage",
    "contact_topology_equilibrium_by_stage",
    "moment_origin",
    "normal_contact_tags",
]
