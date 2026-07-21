"""
Digital twin of the plant floor.

Zones are laid out on a coarse floor grid (used for the heat-map and the
evacuation graph). Each zone carries a risk *profile* — which hazards it is
prone to and how many workers normally occupy it. This is the single source of
truth consumed by the sensor simulator, hazard engine and evacuation router.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import List, Tuple


@dataclass
class Zone:
    id: str
    name: str
    category: str
    grid: Tuple[int, int]          # (row, col) on the floor grid
    base_occupancy: int            # typical worker count
    hazards: List[str]             # hazards this zone is prone to
    is_exit: bool = False          # muster point / plant egress
    critical_asset: bool = False   # high-value / high-consequence area
    neighbors: List[str] = field(default_factory=list)


# Floor grid is 4 rows x 5 cols. Zones sit on cells; movement is 4-connected
# through shared corridors, modelled by the `neighbors` adjacency below.
FLOOR_ROWS, FLOOR_COLS = 4, 5

ZONES: List[Zone] = [
    # ---- Row 0 : production north ----
    Zone("Z1", "Reactor Hall A", "Process", (0, 0), 6,
         ["gas", "temperature", "fire"], critical_asset=True,
         neighbors=["Z2", "Z6"]),
    Zone("Z2", "Reactor Hall B", "Process", (0, 1), 6,
         ["gas", "temperature", "fire"], critical_asset=True,
         neighbors=["Z1", "Z3", "Z7"]),
    Zone("Z3", "Distillation Unit", "Process", (0, 2), 4,
         ["gas", "temperature", "smoke", "fire"], critical_asset=True,
         neighbors=["Z2", "Z4", "Z8"]),
    Zone("Z4", "Compressor Bay", "Utilities", (0, 3), 3,
         ["vibration", "noise", "temperature"],
         neighbors=["Z3", "EXIT_N", "Z9"]),
    Zone("EXIT_N", "North Muster Point", "Egress", (0, 4), 0,
         [], is_exit=True, neighbors=["Z4", "Z10"]),

    # ---- Row 1 : storage / handling ----
    Zone("Z6", "Solvent Storage", "Storage", (1, 0), 2,
         ["gas", "smoke", "fire"], critical_asset=True,
         neighbors=["Z1", "Z7", "Z11"]),
    Zone("Z7", "Chemical Warehouse", "Storage", (1, 1), 4,
         ["gas", "smoke", "fire"],
         neighbors=["Z2", "Z6", "Z8", "Z12"]),
    Zone("Z8", "Central Corridor", "Circulation", (1, 2), 2,
         ["smoke"], neighbors=["Z3", "Z7", "Z9", "Z13"]),
    Zone("Z9", "Boiler Room", "Utilities", (1, 3), 3,
         ["temperature", "smoke", "fire", "vibration"], critical_asset=True,
         neighbors=["Z4", "Z8", "Z10", "Z14"]),
    Zone("Z10", "Electrical Substation", "Utilities", (1, 4), 2,
         ["fire", "temperature"], critical_asset=True,
         neighbors=["EXIT_N", "Z9", "EXIT_E"]),

    # ---- Row 2 : logistics ----
    Zone("Z11", "Loading Bay West", "Logistics", (2, 0), 5,
         ["vibration", "noise"],
         neighbors=["Z6", "Z12", "EXIT_W"]),
    Zone("Z12", "Packaging Line", "Logistics", (2, 1), 8,
         ["temperature", "vibration"],
         neighbors=["Z7", "Z11", "Z13"]),
    Zone("Z13", "Quality Lab", "Support", (2, 2), 3,
         ["gas", "smoke"],
         neighbors=["Z8", "Z12", "Z14"]),
    Zone("Z14", "Maintenance Shop", "Support", (2, 3), 4,
         ["fire", "vibration", "noise"],
         neighbors=["Z9", "Z13", "EXIT_E"]),
    Zone("EXIT_E", "East Muster Point", "Egress", (2, 4), 0,
         [], is_exit=True, neighbors=["Z10", "Z14"]),

    # ---- Row 3 : offices / control ----
    Zone("EXIT_W", "West Muster Point", "Egress", (3, 0), 0,
         [], is_exit=True, neighbors=["Z11", "Z16"]),
    Zone("Z16", "Control Room", "Command", (3, 1), 5,
         ["fire"], critical_asset=True,
         neighbors=["Z12", "EXIT_W", "Z17"]),
    Zone("Z17", "Admin Offices", "Support", (3, 2), 12,
         ["fire"], neighbors=["Z13", "Z16", "Z18"]),
    Zone("Z18", "Canteen", "Support", (3, 3), 20,
         ["fire", "smoke"], neighbors=["Z14", "Z17", "EXIT_S"]),
    Zone("EXIT_S", "South Muster Point", "Egress", (3, 4), 0,
         [], is_exit=True, neighbors=["Z18"]),
]

ZONE_MAP = {z.id: z for z in ZONES}

# --- self-heal the adjacency graph: make every edge bidirectional and drop
# --- any dangling references so the evacuation router can never crash.
for _z in ZONES:
    _z.neighbors = [n for n in _z.neighbors if n in ZONE_MAP]
for _z in ZONES:
    for _n in list(_z.neighbors):
        if _z.id not in ZONE_MAP[_n].neighbors:
            ZONE_MAP[_n].neighbors.append(_z.id)

EXITS = [z.id for z in ZONES if z.is_exit]
OPERATIONAL_ZONES = [z for z in ZONES if not z.is_exit]


def get_zone(zone_id: str) -> Zone:
    return ZONE_MAP[zone_id]


def total_base_occupancy() -> int:
    return sum(z.base_occupancy for z in ZONES)
