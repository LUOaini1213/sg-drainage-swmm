"""Re-run the SWMM models behind the headline volumes and compare them with the
committed results.  Without this, results/ and README.md could agree with each
other and both be wrong."""
import pytest

from sgdrain import pipeline, rational, tide_pipeline
from conftest import read_csv, read_json


def close(v):
    """Tolerance for a SWMM overtopping volume (m3) across platforms."""
    return pytest.approx(v, rel=0.02, abs=2)


def volume_increase_pct(net, new, old):
    def vol(secs):
        return sum(secs[r.id][0] * secs[r.id][1] * r.length for r in net.reaches)
    return 100 * (vol(new) / vol(old) - 1)


def with_changes(secs, changed):
    out = dict(secs)
    for rid, ch in changed.items():
        assert ch["from"] == f"{secs[rid][0]:.1f} x {secs[rid][1]:.1f}"
        b, d = (float(x) for x in ch["to"].split(" x "))
        out[rid] = (b, d, secs[rid][2])
    return out


def assert_failures_match(net, secs, T, uplift, committed):
    res, _, _ = pipeline.run_swmm(net, secs, T, uplift, "test", None)
    f = pipeline.swmm_failures(net, res, secs)
    assert f["flood_volume_m3"] == close(committed["flood_volume_m3"])
    assert sorted(f["flooded_nodes"]) == sorted(committed["flooded_nodes"])
    assert len(f["flooded_nodes"]) == committed["n_flooded_nodes"]
    assert sorted(f["reaches_into_freeboard"]) == sorted(committed["reaches_into_freeboard"])


def assert_greedy_matches(net, secs, T, uplift, log):
    up = with_changes(secs, log["changed"])
    assert log["n_changed"] == len(log["changed"])
    assert volume_increase_pct(net, up, secs) == pytest.approx(log["drain_volume_increase_pct"], abs=0.051)
    res, _, _ = pipeline.run_swmm(net, up, T, uplift, "test", None)
    assert res.total_flood_volume_m3 == pytest.approx(0, abs=1)


@pytest.mark.parametrize("key", list(pipeline.STRESS_SCENARIOS))
def test_stress_storms(net, secs, key):
    sc = read_json("stress_summary.json")["scenarios"][key]
    T, u = pipeline.STRESS_SCENARIOS[key]["T"], pipeline.STRESS_SCENARIOS[key]["uplift"]
    assert_failures_match(net, secs, T, u, sc["swmm_existing"])
    up = rational.sections(rational.run(net, T, u, mode="upsize", fixed=secs))
    assert with_changes(secs, sc["upsized_reaches"]) == up
    assert sc["n_upsized"] == len(sc["upsized_reaches"])
    assert volume_increase_pct(net, up, secs) == pytest.approx(sc["drain_volume_increase_pct"], abs=0.051)
    assert_failures_match(net, up, T, u, sc["swmm_upsized"])
    assert_greedy_matches(net, secs, T, u, sc["swmm_greedy_upsizing"])


def test_design_storm(net, secs, T):
    s = read_json("swmm_summary.json")
    d = s["design"]
    assert_failures_match(net, secs, T, 0.0, d)
    assert d["n_reaches_into_freeboard"] == len(d["reaches_into_freeboard"])
    assert_greedy_matches(net, secs, T, 0.0, s["greedy_upsizing_design_storm"])
    soil, _, _ = pipeline.run_swmm(net, secs, T, 0.0, "test", None,
                                   hydro_override=pipeline.SOIL_SENSITIVITY)
    assert soil.total_flood_volume_m3 == close(s["sandy_loam"]["flood_volume_m3"])


def test_storm_shape(net, secs, T, design):
    committed = read_csv("storm_shape_sensitivity.csv")
    fresh = pipeline.storm_shape_sensitivity(net, secs, T, design)
    assert len(fresh) == len(committed) == len(pipeline.STORM_SHAPE_BLOCKS_MIN) + 1
    for f, c in zip(fresh, committed):
        assert f["storm"] == c["storm"] and f["block_min"] == int(c["block_min"])
        for k in ("peak_mm_hr", "swmm_over_rational_min", "swmm_over_rational_max", "outfall_ratio"):
            assert f[k] == pytest.approx(float(c[k]), rel=0.01), (f["storm"], f["block_min"], k)
        assert f["flood_volume_m3"] == close(float(c["flood_volume_m3"]))
    shape = read_json("swmm_summary.json")["storm_shape"]
    for key, row in (("base", committed[0]), ("coarsest_block", committed[-2]), ("uniform", committed[-1])):
        for k, v in shape[key].items():
            assert str(v) == row[k] or float(row[k]) == pytest.approx(v), (key, k)


def test_sea_at_the_outfall_ground_and_pump(net, secs, T):
    s = read_json("tide_summary.json")
    g = read_json("tide_inputs.json")["datum"]["outfall_ground_local"]
    v = s["pump"]["storms"]["design_10yr_design"]["verification"]

    def flood(outfall):
        res, _ = tide_pipeline.run(net, secs, T, 0.0, "test", outfall)
        return res.total_flood_volume_m3

    free = flood(None)
    assert free == close(v["free_flood_m3"])
    shut = flood({"type": "FIXED", "stage": g, "gated": True})
    assert shut - free == close(v["gate_shut_no_pump"]["d_flood_m3"])
    pumped = flood({"type": "PUMPED", "stage": g, "pump_m3s": v["pump_m3s"], "sump_area_m2": v["sump_area_m2"]})
    assert pumped - free == close(v["gate_shut_pumped"]["d_flood_m3"])
    ctx = tide_pipeline.tide_context(net)
    sea = flood(tide_pipeline.tidal_outfall(tide_pipeline.shifted_series(ctx, 0.0), False))
    assert sea - free == close(s["sweep_at_ground"]["d_flood_m3_open"])
