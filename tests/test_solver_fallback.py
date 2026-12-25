import cvxpy as cp
import pytest

from test_effective_price import make_mpc, mpc_module, solve_plan  # noqa: F401 (mpc_module is a fixture)

PLAN = dict(start_hour=12, soc=8, solar_peak=9, feed_in=lambda h: 0.02)


@pytest.mark.parametrize("failure", ["optimal_inaccurate", "error"])
def test_unreliable_solution_is_retried(mpc_module, monkeypatch, failure):  # noqa: F811
    mpc = make_mpc(mpc_module)
    solve, solvers = mpc.prob.solve, []

    def fake_solve(solver, **kwargs):
        solvers.append(solver)
        if solver == cp.CLARABEL:
            if failure == "error":
                raise cp.SolverError("failed")
            solve(solver=solver, **kwargs)
            mpc.prob._status = failure
        else:
            solve(solver=solver, **kwargs)

    monkeypatch.setattr(mpc.prob, "solve", fake_solve)
    solve_plan(mpc, **PLAN) # Checks the final status is optimal
    assert solvers == [cp.CLARABEL, cp.HIGHS]


def test_reliable_solution_is_not_retried(mpc_module, monkeypatch):  # noqa: F811
    mpc = make_mpc(mpc_module)
    solve, solvers = mpc.prob.solve, []
    monkeypatch.setattr(mpc.prob, "solve", lambda solver, **kwargs: (solvers.append(solver), solve(solver=solver, **kwargs)))
    solve_plan(mpc, **PLAN)
    assert solvers == [cp.CLARABEL]
