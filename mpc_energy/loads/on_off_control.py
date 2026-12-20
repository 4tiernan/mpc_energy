# Turns a planned power, which can be anything up to the rated power, into full power runs for loads that can only be on or off.
import numpy as np

MIN_PLANNED_KW = 0.05 # Less than this is solver noise
MIN_PLANNED_KWH = 0.05
MERGE_GAP_SLOTS = 6 # Planned periods closer than this are delivered in one run


def on_off_schedule(plan_kw, rated_kw: float, dt: float, min_run_slots: int, on_now: bool) -> np.ndarray:
    """
    Whether the load should be on in each timestep, delivering the same energy as the plan. E.g. 1 kW planned for an hour becomes
    about 17 minutes of a 3.6 kW element.

    Each planned period becomes one run, placed where the plan wants the most power. Runs last at least min_run_slots, unless
    the load is already on, when it just continues until the remaining energy is delivered.
    """
    plan = np.nan_to_num(np.asarray(plan_kw, dtype=float))
    schedule = np.zeros(len(plan), dtype=bool)
    active = np.where(plan > MIN_PLANNED_KW)[0]
    if rated_kw <= 0 or len(active) == 0:
        return schedule

    for period in np.split(active, np.where(np.diff(active) > MERGE_GAP_SLOTS)[0] + 1):
        start, end = int(period[0]), int(period[-1]) + 1
        energy_kwh = float(plan[start:end].sum()) * dt
        run_slots = int(round(energy_kwh / (rated_kw * dt)))
        if start == 0 and on_now:
            schedule[:run_slots] = True
            continue
        if energy_kwh < MIN_PLANNED_KWH:
            continue

        run_slots = max(run_slots, min_run_slots)
        if run_slots < end - start:
            window_kw = np.convolve(plan[start:end], np.ones(run_slots), mode="valid")
            start += int(np.argmax(window_kw >= 0.95 * window_kw.max())) # The earliest of the best, so small plan changes don't keep delaying it
        schedule[start:start + run_slots] = True
    return schedule
