# Keeps what each plan was based on and what it chose, so its decisions can be explained later.
import copy
import pickle
import zlib
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Optional

import numpy as np

STEP = timedelta(minutes=5)
STEP_HOURS = 5 / 60
HISTORY_HOURS = 24
MIN_BLOCK_STEPS = 3 # Shorter runs of a mode are joined to the block before, as they're rarely worth asking about

# MPC parameters needed to solve the plan again. Optional loads are left out, as their planned power is added to the load.
PARAMETERS = (
    "soc_init", "solar_forecast", "load_forecast", "price_buy", "price_sell", "demand_mask", "solar_eod_reward_mask", "grid_import_limit",
    "grid_export_limit", "p_max_charge", "p_max_discharge", "inverter_p_max", "solar_dc_max", "soc_min", "soc_max", "demand_peak_price",
)


@dataclass
class Flows:
    """Power (kW) for each step of a plan, and the battery's energy (kWh) with one extra end value."""
    grid_import: np.ndarray
    grid_export: np.ndarray
    charge: np.ndarray
    discharge: np.ndarray
    curtail: np.ndarray
    soc: np.ndarray

    @classmethod
    def from_model(cls, model: Any) -> "Flows":
        def value(variable) -> np.ndarray:
            return np.maximum(np.array(variable.value, dtype=float), 0.0)
        grid_import, grid_export = value(model.grid_import), value(model.grid_export)
        both = np.minimum(grid_import, grid_export) # The grid can only go one way at a time
        return cls(grid_import - both, grid_export - both, value(model.p_charge), value(model.p_discharge), value(model.solar_curtail), value(model.soc))

    @property
    def battery_export(self) -> np.ndarray:
        return np.minimum(self.grid_export, self.discharge)

    @property
    def solar_export(self) -> np.ndarray:
        return self.grid_export - self.battery_export


@dataclass
class PlanRecord:
    """One plan: its inputs, its result and whether it was controlling the system."""
    start: datetime
    modes: list[str]
    parameters: dict[str, Any]
    prices_buy: np.ndarray  # Real prices ($/kWh). The adjusted ones the plan uses are in parameters.
    prices_sell: np.ndarray
    optional_load: np.ndarray # Planned power of all the optional loads (kW)
    flows: Flows
    not_controlling: Optional[str] = None # Why the plan wasn't being followed, e.g. a manual override

    @classmethod
    def from_mpc(cls, mpc: Any, output: dict[str, Any], not_controlling: Optional[str] = None) -> "PlanRecord":
        parameters = {name: copy.copy(getattr(mpc, f"{name}_param").value) for name in PARAMETERS}
        optional_load = np.zeros(len(output["time_index"]))
        for power in mpc.optional_load_power.values():
            optional_load += np.maximum(power.value, 0.0)
        parameters["load_forecast"] = parameters["load_forecast"] + optional_load
        return cls(
            start=datetime.fromisoformat(output["time_index"][0]), modes=[str(mode) for mode in output["plan_modes"]], parameters=parameters,
            prices_buy=np.array(mpc.prices_buy, dtype=float), prices_sell=np.array(mpc.prices_sell, dtype=float),
            optional_load=optional_load, flows=Flows.from_model(mpc), not_controlling=not_controlling,
        )

    def __len__(self) -> int:
        return len(self.modes)

    def time(self, step: int) -> datetime:
        return self.start + STEP * step

    @property
    def household_load(self) -> np.ndarray:
        return np.maximum(self.parameters["load_forecast"] - self.optional_load, 0.0)

    @property
    def house_on_grid(self) -> np.ndarray:
        """Grid power supplying the house, not the battery or optional loads (kW)."""
        return np.clip(self.flows.grid_import - self.optional_load, 0.0, self.household_load)

    @property
    def grid_charge(self) -> np.ndarray:
        """Grid power charging the battery (kW)."""
        return np.maximum(self.flows.grid_import - self.parameters["load_forecast"], 0.0)

    def next_solar_step(self, after: int) -> int:
        """First step from `after` when solar covers the load for 30 minutes, or a day later if it doesn't."""
        covered = self.parameters["solar_forecast"] >= self.parameters["load_forecast"]
        last = min(after + 288, len(self))
        for step in range(after, last):
            if covered[step:step + 6].all():
                return step
        return last


@dataclass(frozen=True)
class Block:
    """Steps start to end (exclusive) of a plan with the same mode."""
    start: int
    end: int
    mode: str

    def kwh(self, power: np.ndarray) -> float:
        return float(np.sum(power[self.start:self.end])) * STEP_HOURS


def plan_blocks(modes: list[str], steps: int) -> list[Block]:
    """Split the first steps of a plan into blocks. A block that starts within steps is included to its end."""
    blocks: list[Block] = []
    start = 0
    for step in range(1, len(modes) + 1):
        if step < len(modes) and modes[step] == modes[start]:
            continue
        if blocks and (step - start < MIN_BLOCK_STEPS or modes[start] == blocks[-1].mode):
            blocks[-1] = replace(blocks[-1], end=step)
        else:
            blocks.append(Block(start, step, modes[start]))
        start = step
        if start >= steps:
            break
    return blocks


@dataclass
class PastBlock:
    """A time the plan kept choosing the same mode, with the plan that started it."""
    start: datetime
    end: datetime
    mode: str
    not_controlling: Optional[str]
    _plan: bytes = field(repr=False)

    @property
    def record(self) -> PlanRecord:
        return pickle.loads(zlib.decompress(self._plan)) # Only ever made by PlanHistory.add, and never leaves memory

    @property
    def long_enough(self) -> bool:
        return self.end - self.start >= STEP * MIN_BLOCK_STEPS


class PlanHistory:
    """The latest plan, and the plan behind each change of mode over the last day. Kept in memory, so it's lost on a restart."""

    def __init__(self) -> None:
        self.latest: Optional[PlanRecord] = None
        self.first_start: Optional[datetime] = None # When this run of the app started recording
        self._blocks: list[PastBlock] = []

    def add(self, record: PlanRecord) -> None:
        self.latest = record
        self.first_start = self.first_start or record.start
        mode, end = record.modes[0], record.start + STEP
        last = self._blocks[-1] if self._blocks else None
        if last and last.start == record.start: # Planned again within the same 5 minutes, so this replaces it
            self._blocks.pop()
            last = self._blocks[-1] if self._blocks else None
        # A gap means the app wasn't planning, so it's not the same block
        if last and last.mode == mode and last.not_controlling == record.not_controlling and record.start - last.end <= STEP * 2:
            last.end = end
        else:
            if last:
                last.end = min(last.end, record.start)
            self._blocks.append(PastBlock(record.start, end, mode, record.not_controlling, zlib.compress(pickle.dumps(record))))
        cutoff = record.start - timedelta(hours=HISTORY_HOURS)
        self._blocks = [block for block in self._blocks if block.end > cutoff]

    def past_blocks(self) -> list[PastBlock]:
        """Finished blocks, latest first. The current one is left out, as the latest plan explains it."""
        joined: list[PastBlock] = []
        for block in self._blocks[:-1]:
            if not block.long_enough:
                continue
            last = joined[-1] if joined else None
            if last and last.mode == block.mode and last.not_controlling == block.not_controlling and block.start - last.end < STEP * MIN_BLOCK_STEPS:
                joined[-1] = replace(last, end=block.end)
            else:
                joined.append(block)
        return joined[::-1]
