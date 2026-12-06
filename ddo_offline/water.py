"""Swimming geometry and the movement fields observed in the live Grotto."""

from dataclasses import dataclass

SWIM_FORWARD_SPEED = 5.145
BREATH_SECONDS = 17.0
CLIMB_SPEED = 0.99
GROTTO_SILVER_KEY_DID = 0x7000B906
GROTTO_POOL_LADDER_IID = bytes.fromhex("7c010001384e1a04")
GROTTO_DRY_LADDER_IID = bytes.fromhex("f8000001384e1a04")


@dataclass(frozen=True)
class Ladder:
    iid: bytes
    x: float
    y: float
    bottom_z: float
    top_z: float
    room: int = 111
    exit_position: tuple[float, float, float, int] | None = None


# The first grounded top-out is still in room 6 (870.800 s). Room 12 is reached
# later by walking off this landing (936.784 s on the second climb).
GROTTO_DRY_LADDER = Ladder(
    GROTTO_DRY_LADDER_IID, -7.81, 19.47, -199.95, -194.98, 6,
    exit_position=(-8.21, 20.33, -193.30, 6),
)


@dataclass(frozen=True)
class WaterVolume:
    opening: tuple[float, float, float, float]  # min x, min y, max x, max y
    lip_z: float
    surface_z: float
    bottom_z: float
    room: int
    exit_room: int
    exit_axis: int
    exit_positive: bool
    entry_after: str | None = None
    ladder: Ladder | None = None

    def inside_opening(self, x: float, y: float) -> bool:
        min_x, min_y, max_x, max_y = self.opening
        return min_x <= x <= max_x and min_y <= y <= max_y

    def clamp_to_opening(self, x: float, y: float) -> tuple[float, float]:
        min_x, min_y, max_x, max_y = self.opening
        return max(min_x, min(max_x, x)), max(min_y, min(max_y, y))

    def across_exit(self, x: float, y: float) -> bool:
        coordinates = (x, y)
        cross_axis = 1 - self.exit_axis
        if not self.opening[cross_axis] <= coordinates[cross_axis] <= self.opening[cross_axis + 2]:
            return False
        along = coordinates[self.exit_axis]
        return along > self.opening[self.exit_axis + 2] if self.exit_positive else along < self.opening[self.exit_axis]


# client_cell_1.dat 0x8021A4E3: EnvCell 111 portal 1 links up to cell 40.
# client_general.dat 0x0100002E: the portal spans local +/-7.5 at z=10,
# with the lower portal at z=0. The placed pool water volume has z=-201.15.
ZONE_WATER_VOLUMES = {
    ("the_grotto_dungeon", 0xE3A45F): WaterVolume(
        (-7.5, 157.5, 7.5, 172.5), -200.0, -201.15, -210.0, 111, 237,
        exit_axis=1, exit_positive=True,
        entry_after="locked_door_found",
        ladder=Ladder(GROTTO_POOL_LADDER_IID, -1.14, 170.28, -204.95, -201.23),
    ),
}

# The live zone's Ladder (0x700019BE) create and transform, at 1019.297 s.
GROTTO_POOL_LADDER_SPAWN = {
    "kind": "data", "seq": 0, "pieces": [
        ["03000200007c010001384e1a04532000", "0004f5243336b9f28741005fa4e301086f008aef91bfe6ea2a43c24a4dc30000"],
        ["0400010000007c010001384e1a0480833300", "000480810d00000000be1900707c010001384e1a04730e000000000302d7005d24354700417908007402000000000000020000"],
    ],
}
