# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Recorded sessions as a dataset: reading any stretch, spectra and notches, exports, tag positions, replay seeking."""
import json
import time

import numpy as np
import pytest

from rigkit import export as ex
from rigkit import live, replay, spectral
from rigkit.dataset import Dataset, as_utc_seconds
from rigkit.rig import Rig
from rigkit.runfile import index_run, read_run


@pytest.fixture(scope="module")
def session(tmp_path_factory):
    """A practice session folder: two loggers' run files, the frozen configuration, live record with marks,
    and a test PC job file."""
    from rigkit import config
    from rigkit.library import Library
    from rigkit.simnode import SimNode

    folder = tmp_path_factory.mktemp("session")
    cfg = config.load(pytest.importorskip("conftest").EXAMPLE)
    SimNode.RUN_FILE_SECONDS, keep = 4.0, SimNode.RUN_FILE_SECONDS
    try:
        rig = Rig.simulated(cfg, Library())
        store = live.LiveStore(log_path=folder / "live.jsonl")
        col = live.Collector(rig, store)
        rig.time_sync(count=5, interval_s=0.01)
        rig.arm("r1", start_in_s=0.0)
        time.sleep(0.3)
        col.poll_once(now=0.0)
        col.mark("door closed")
        time.sleep(4.0)
        col.mark("generator on", "warning")
        rig.stop()
        for node in ("teensy_a", "teensy_b"):
            name = next(f["name"] for f in rig.list_files(node) if f["name"].startswith("run_"))
            (folder / "cards" / node).mkdir(parents=True)
            (folder / "cards" / node / name).write_bytes(rig.read_file(node, name))
    finally:
        SimNode.RUN_FILE_SECONDS = keep
    (folder / "config.json").write_text(json.dumps(cfg))
    return folder


def test_index_matches_the_whole_file_reader_and_is_cached(session):
    path = next(session.rglob("teensy_a/*.rkr"))
    header, index = index_run(path)
    whole = read_run(path)
    samples = index["type"] == 1
    assert header["streams"] == whole.streams and samples.sum() == sum(len(b) for b in whole.blocks)
    assert (path.with_name(path.name + ".idx.npz")).exists()
    again = index_run(path)[1]
    assert np.array_equal(again["offset"], index["offset"])
    with open(path, "ab") as f:                       # the file changed: the kept index is not trusted
        f.write(b"\0")
    assert len(index_run(path)[1]["offset"]) == len(index["offset"])


def test_dataset_reads_any_stretch_in_physical_units_on_utc(session):
    ds = Dataset(session)
    assert ds.simulated and ds.problems == [] and 3.5 < ds.duration_s < 4.6
    table = ds.devices().set_index("device")
    assert set(table.index) >= {"acc_0", "imu_0", "mic_left", "ct_test_pc"} and table.loc["acc_0", "unit"] == "g"
    part = ds.read("acc_0", start=1.0, seconds=0.5)
    assert abs(len(part) - 13333) <= 2 and part.channels == ["x", "y", "z"] and part.gaps == 0
    assert abs(part.seconds[0] - 1.0) < 1e-4 and abs(part.seconds[-1] - 1.5) < 1e-4
    assert abs(part.data[:, 2].mean() - 1.0) < 0.001 and abs(part.t[0] - time.time()) < 300
    whole = read_run(next(session.rglob("teensy_a/*.rkr"))).frame("acc_0")
    first = ds.read("acc_0", seconds=0.01)
    assert np.allclose(first.data, whole[["x", "y", "z"]].values[:len(first)])          # the same numbers as the full reader
    by_iso = ds.read("acc_0", start=part.frame().utc.iloc[0].isoformat(), seconds=0.1)   # a time of day works as well
    assert abs(by_iso.seconds[0] - 1.0) < 1e-3
    assert len(ds.read("acc_0", start=100.0, seconds=1.0)) == 0
    pieces = list(ds.windows("imu_0", 1.0))
    assert len(pieces) in (4, 5) and sum(len(p) for p in pieces) == len(ds.read("imu_0"))
    with pytest.raises(KeyError):
        ds.read("no_such_sensor")
    assert list(ds.marks().text) == ["door closed", "generator on"]
    assert as_utc_seconds(2.5, 1000.0) == 1002.5 and as_utc_seconds(1.9e9, 1000.0) == 1.9e9


def test_dataset_joins_part_files_and_turns_axes(session, tmp_path, cfg):
    from rigkit.runfile import RunWriter

    streams = [{"device": "acc_0", "dtype": "int16", "channels": ["x", "y", "z"], "rate_hz": 1000.0, "scale": 0.001, "unit": "g"}]
    for part, t0 in enumerate((0, 1_000_000)):
        with open(tmp_path / f"run_x_p{part:03d}.rkr", "wb") as f:
            w = RunWriter(f, "n", "x", streams, start_utc_ns=1_800_000_000 * 10**9)
            w._seq[0] = 10 * part                      # a logger's block numbers run on from one part file to the next
            if part == 0:
                w.time_pair(0, 1_800_000_000 * 10**9)
                w.time_pair(2_000_000, 1_800_000_002 * 10**9)
            for k in range(10):
                w.samples(0, t0 + k * 100_000, np.tile(np.int16([100 * part + k, 0, 1000]), (100, 1)))
            w.close(t0 + 1_000_000)
    ds = Dataset(tmp_path, cfg=cfg)
    assert ds.devices().files[0] == 2 and abs(ds.duration_s - 2.0) < 1e-6 and abs(ds.t0 - 1_800_000_000) < 1e-6
    across = ds.read("acc_0", start=0.95, seconds=0.1)                    # runs over the join of the two files
    assert len(across) == 100 and across.gaps == 0 and set(np.round(across.data[:, 0], 3)) == {0.009, 0.1}
    turned = ds.read("acc_0", seconds=0.1, axes="case")
    assert turned.channels == ["x_case", "y_case", "z_case"] and np.isclose(np.linalg.norm(turned.data[0]), np.linalg.norm([0, 0, 1.0]))


def test_spectrum_notches_peaks_and_spectrogram():
    rate = 20000.0
    t = np.arange(int(rate * 4)) / rate
    x = 0.5 * np.sin(2 * np.pi * 1800 * t) + 0.01 * np.sin(2 * np.pi * 333 * t) + 0.001 * np.random.default_rng(0).standard_normal(len(t))
    f, a = spectral.spectrum(x, rate, resolution_hz=1.0)
    assert abs(f[a[:, 0].argmax()] - 1800) <= 1 and abs(a.max() - 0.5 / np.sqrt(2)) < 0.005        # RMS of the line
    assert spectral.parse_notches("1750-1850, 60±2, 120+-3; 1800 Hz") == [(1750, 1850), (58, 62), (117, 123), (1782.0, 1818.0)]
    assert spectral.parse_notches([(10, 20)]) == [(10.0, 20.0)] and spectral.parse_notches("") == []
    with pytest.raises(ValueError):
        spectral.parse_notches("around the generator")
    top = spectral.peaks(f, a[:, 0], 2)
    assert abs(top[0, 0] - 1800) <= 1 and abs(top[1, 0] - 333) <= 1
    assert abs(spectral.peaks(f, a[:, 0], 1, notches="1750-1850")[0, 0] - 333) <= 1               # the next thing down shows
    y = spectral.apply_notches(x, rate, "1750-1850")
    f2, a2 = spectral.spectrum(y, rate, resolution_hz=1.0)
    assert a2[np.argmin(abs(f2 - 1800)), 0] < 1e-4 and abs(a2[np.argmin(abs(f2 - 333)), 0] - a[np.argmin(abs(f - 333)), 0]) < 1e-4
    for average in ("mean", "median", "max", "none"):
        assert abs(spectral.spectrum(x, rate, 2.0, average=average)[0][spectral.spectrum(x, rate, 2.0, average=average)[1][:, 0].argmax()] - 1800) <= 2
    burst = x.copy()
    burst[30000:30400] += 2.0 * np.sin(2 * np.pi * 5000 * t[:400])
    at_5k = lambda avg: spectral.spectrum(burst, rate, 50.0, average=avg)[1][100, 0]          # noqa: E731
    assert at_5k("max") > 5 * at_5k("mean") > 5 * at_5k("median")                             # how each treats a short event
    sf, st, sv = spectral.stft(burst, rate, resolution_hz=50.0, f_max=8000)
    assert sv.shape == (len(sf), len(st)) and sf[-1] <= 8000
    col = sv[np.argmin(abs(sf - 5000))]
    assert abs(st[col.argmax()] - 1.51) < 0.05                                                # the burst, at its time
    db = spectral.spectrum(x, rate, 1.0, scale="db")[1].max()
    assert abs(db - 20 * np.log10(0.5 / np.sqrt(2))) < 0.2
    roll = spectral.RollingSpectrum(4)
    for k in range(6):
        roll.add(x[k * 3000:k * 3000 + 200], rate)
    rf, ra = roll.result()
    assert len(roll._power) == 4 and abs(rf[ra[:, 0].argmax()] - 1800) <= 100 and 0.3 < ra.max() < 0.4


def test_export_csv_for_spreadsheets(session, tmp_path, monkeypatch):
    ds = Dataset(session)
    plan = ex.export(ds, tmp_path / "none", dry_run=True)
    assert not (tmp_path / "none").exists() and set(plan.device.dropna()) == set(ds.streams) and plan.estimated_MB.sum() > 1
    out = tmp_path / "csv"
    manifest = ex.export(ds, out, fmt="csv", devices=["acc_0", "ct_test_pc"], start=0.2, seconds=2.0, rate_hz=1000)
    raw = (out / "acc_0_000.csv").read_bytes()
    assert raw[:3] == b"\xef\xbb\xbf" and b"\r\n" in raw                                      # opens directly in a spreadsheet
    import pandas as pd

    table = pd.read_csv(out / "acc_0_000.csv", encoding="utf-8-sig")
    assert list(table.columns) == ["t_s", "utc", "x [g]", "y [g]", "z [g]"]
    assert 1950 <= len(table) <= 2000 and abs(table.t_s.iloc[0] - 0.2) < 0.002 and abs(table["z [g]"].mean() - 1.0) < 0.001
    assert table["x [g]"].std() < 0.016 and pd.to_datetime(table.utc.iloc[0]).year >= 2026
    row = manifest.set_index("file").loc["acc_0_000.csv"]
    assert 980 < row.rate_hz < 1000 and row.unit == "g" and row["rows"] == len(table)
    assert list(pd.read_csv(out / "marks.csv", encoding="utf-8-sig").text) == ["door closed"]   # only marks inside the stretch
    assert "SIMULATED DATA" in (out / "README.txt").read_text() and (out / "config.json").exists()
    assert "manifest.csv" in {p.name for p in out.iterdir()}
    monkeypatch.setattr(ex, "EXCEL_ROWS", 20000)                                               # stand-in for the row limit
    parts = ex.export(ds, tmp_path / "split", devices=["acc_0"], seconds=2.0)
    assert len(parts[parts.device == "acc_0"]) == 3 and parts["rows"].max() <= 20400            # the sensor runs a little fast; the real limit leaves 4 % for that
    joined = pd.concat(pd.read_csv(tmp_path / "split" / f, encoding="utf-8-sig") for f in parts[parts.device == "acc_0"].file)
    assert np.all(np.diff(joined.t_s) > 0) and abs(len(joined) - 53334) <= 60                   # no sample twice, none missing


def test_export_mat_and_batches_around_marks(session, tmp_path):
    from scipy.io import loadmat

    ds = Dataset(session)
    ex.export(ds, tmp_path / "mat", fmt="mat", devices=["acc_0", "imu_0"], notches="100-140", video="none")
    m = loadmat(tmp_path / "mat" / "acc_0_000.mat", squeeze_me=True)
    full = ds.read("acc_0")
    assert m["data"].shape == full.data.shape and list(m["channels"]) == ["x", "y", "z"] and m["unit"] == "g"
    assert abs(m["rate_hz"] - 26667) < 5 and m["t_s"][0] < 1e-3 and m["notches_hz"].tolist() == [100.0, 140.0]
    assert m["data"][:, 0].std() < 0.3 * full.data[:, 0].std()                                 # the 120 Hz line is gone
    assert loadmat(tmp_path / "mat" / "imu_0_000.mat")["data"].shape[1] == 6
    windows = ex.around_marks(ds, before_s=0.5, after_s=0.3)
    assert len(windows) == 2 and 0.3 <= windows[0][1] <= 0.8 and windows[0][2].startswith("window_01")
    assert windows[1][0] + windows[1][1] <= ds.duration_s + 1e-9                              # cut at the end of the record
    assert len(ex.around_marks(ds, before_s=10, after_s=10)) == 1                              # overlapping windows are joined
    assert len(ex.around_marks(ds, level="warning")) == 1 and ex.around_marks(ds, contains="nothing like it") == []
    batch = ex.export_batch(ds, tmp_path / "batch", windows, fmt="mat", devices=["mic_left"])
    assert set(batch.window) == {w[2] for w in windows}
    assert (tmp_path / "batch" / windows[1][2] / "mic_left_000.mat").exists()
    with pytest.raises(ValueError):
        ex.export(ds, tmp_path / "x", fmt="xlsx")
    with pytest.raises(KeyError):
        ex.export(ds, tmp_path / "x", devices=["nothing"])


def test_tag_positions_from_video_without_the_pictures(session, tmp_path, cfg):
    pytest.importorskip("cv2")
    import shutil

    from rigkit import camera

    folder = tmp_path / "s"
    shutil.copytree(session, folder)
    (folder / "video").mkdir()
    feed = camera.CameraFeed(camera.practice_frame, name="cam_0", fps=30, tags_every=0, record_to=folder / "video" / "cam_0").start()
    feed.jpeg(after=115, timeout=15)
    feed.stop()
    import pandas as pd

    listed = pd.read_csv(folder / "video" / "cam_0_frames.csv")      # put the recording at the session's own time
    listed["utc_ns"] = (Dataset(folder).t0 * 1e9 + listed.frame / 30 * 1e9).astype("int64")
    listed.to_csv(folder / "video" / "cam_0_frames.csv", index=False)
    cfg = json.loads(json.dumps(cfg))
    cfg["devices"]["cam_0"]["settings"]["tags"] = {"1": {"label": "gpu_end", "size_mm": 30}}
    cfg["devices"]["cam_0"]["mount"].update(position_m=[0.5, 0.2, 0.2], look_at_m=[0.0, 0.2, 0.2])   # looking along -x of the case
    ds = Dataset(folder, cfg=cfg)
    tags = ds.tags()
    assert (folder / "video" / "cam_0_tags.csv").exists() and set(tags.tag) == {0, 1} and set(tags.camera) == {"cam_0"}
    still, moving = tags[tags.tag == 0], tags[tags.tag == 1]
    assert still.dx_px.abs().max() < 1.5 and 28 < moving.dx_px.max() - moving.dx_px.min() < 40     # the practice tag sways 18 px each way
    assert set(moving.label) == {"gpu_end"} and still.dx_mm.isna().all()                          # no size given for tag 0
    mm_per_px = 30 / 120
    assert np.allclose(moving.dx_mm, moving.dx_px * mm_per_px, atol=0.3)
    assert np.allclose(moving.dy_case_mm, moving.dx_mm, atol=1e-6) and moving.dx_case_mm.abs().max() < 1e-6   # picture right is case +y here
    assert np.allclose(moving.dz_case_mm, -moving.dy_mm, atol=1e-6) and moving.t_s.is_monotonic_increasing
    out = tmp_path / "small"
    manifest = ex.export(ds, out, devices=["ct_test_pc"])
    assert "tags.csv" in set(manifest.file) and not (out / "video").exists()                      # positions, not pictures
    assert sum(p.stat().st_size for p in out.iterdir()) < 0.2 * (folder / "video" / "cam_0.avi").stat().st_size
    assert (ex.export(ds, tmp_path / "with", devices=["ct_test_pc"], video="copy").file == "video/cam_0.avi").any()
    assert "tags.csv" not in set(ex.export(ds, tmp_path / "without", devices=["ct_test_pc"], video="none").file)


def test_replay_seeks_by_time_and_by_mark(session):
    player = replay.Replay(live.LiveStore(), session, speed=1.0)
    assert 3.5 < player.settings["duration_s"] < 6 and [m["text"] for m in player.marks()] == ["door closed", "generator on"]
    late = [e for e in player.events(player.t_first + 3.0) if e["kind"] == "stats"]
    assert late and min(e["t"] for e in late) >= player.t_first + 3.0 - 1e-6                     # nothing from before the place
    player.start()
    try:
        assert abs(player.set(seek_s=3.0)["duration_s"] - player.settings["duration_s"]) < 1e-9
        deadline = time.time() + 5
        while time.time() < deadline and player.position_s < 3.1:
            time.sleep(0.02)
        seen = [e for e in player.store.since(0) if e["kind"] == "wave"]
        assert seen and 3.0 <= player.position_s < 3.9 and min(e["t"] for e in seen) < player.t_first + 3.0   # lead-in came at once
        player.set(paused=True)
        player.seek(0.0)
        time.sleep(0.3)
        assert player.seek_mark(1)["text"] == "door closed" and player.seek_mark(1)["text"] == "generator on"
        assert player.seek_mark(1) is None and player.seek_mark(-1)["text"] == "door closed"
        assert player.seek_mark(1, level="error") is None
    finally:
        player.stop()


def test_explorers_draw_and_follow_their_controls(session, rig_for_live=None):
    pytest.importorskip("ipywidgets")
    from rigkit import explore

    ds = Dataset(session)
    view = explore.spectrum_explorer(ds, "acc_0", start=0.5, seconds=1.0)
    assert view.image.value[:4] == b"\x89PNG" and len(view.part) > 20000
    assert abs(view.peaks[0]["frequency_hz"] - 120) < 3 and view.peaks[0]["channel"] == "x"
    before = view.image.value
    view.controls["notches"].value = "110-130"
    assert view.image.value != before and all(abs(p["frequency_hz"] - 120) > 10 for p in view.peaks)
    view.controls["notches"].value = "nonsense"
    assert "cannot read the notch" in view.info.value                                      # said, not raised
    view.controls["notches"].value = ""
    view.device.value = "mic_left"
    assert list(view.channels.options) == ["pressure"] and abs(view.peaks[0]["frequency_hz"] - 240) < 3
    view.fwd.click()
    assert abs(view.start.value - 1.5) < 1e-6
    view.next_mark.click()
    assert view.start.value > 3.0
    fig, peaks = explore.plot_spectra(np.arange(4000) / 1000, np.sin(2 * np.pi * 50 * np.arange(4000) / 1000), 1000.0, ["a"], "V",
                                      scale="db", log_f=True, marks=[(1.0, "error", "x")])
    assert explore.png(fig)[:4] == b"\x89PNG" and abs(peaks[0]["frequency_hz"] - 50) < 1


def test_live_spectrum_from_continuous_signal_and_from_snapshots(cfg, lib):
    pytest.importorskip("ipywidgets")
    from rigkit import explore
    from rigkit.dashboard import LiveSession

    rig = Rig.simulated(cfg, lib)
    store = live.LiveStore()
    col = live.Collector(rig, store)
    view = explore.live_spectrum(LiveSession(store, col, None), "acc_0", period_s=3600)
    try:
        view.redraw()
        assert "no live signal" in view.info.value
        rig.time_sync(count=3, interval_s=0.01)
        rig.arm("ls", start_in_s=0.0)
        view.rate.value = 200.0
        view.on.value = True                                               # the view's own switch drives the collector
        assert col.settings["live"]["acc_0"] and col.settings["live_rates"]["acc_0"] == 200.0
        for k in range(10):
            time.sleep(0.15)
            col.poll_once(now=10.0 + k)
        view.redraw()
        assert view.image.value[:4] == b"\x89PNG" and view._x is not None and len(view._x) > 150
        view.rate.value = 100000.0                                         # more than the bus carries: snapshots
        for k in range(10):
            time.sleep(0.2)
            col.poll_once(now=100.0 + k)
        assert [e for e in store.since(0) if e["kind"] == "snap"]
        fig, peaks = view.figure()
        assert view._snap is not None and len(view._fall) >= 3 and fig is not None
        assert any(abs(p["frequency_hz"] - 120) < 170 for p in peaks)      # the 120 Hz line, at 165 Hz per line
        col.set(live_rates={"acc_0": 0})
        assert "acc_0" not in col.settings["live_rates"]
    finally:
        view.stop()
        rig.stop()
