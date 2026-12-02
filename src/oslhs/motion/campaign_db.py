"""
Pickup campaign database: every server pickup test / campaign writes everything it records here as it happens, next
to its CSV files (rule: AGENTS.md "All data goes to SQLite").

ADDED 2026-10-28.   DB = sandbox/tests/scale_cal/calibration.sqlite
CHANGED 2026-10-28 14:30 (user: one database): merged into calibration.sqlite, next to the gravimetric calibration
tables. ORIGINAL: sandbox/data/pickup_campaigns.sqlite with unprefixed table names (runs, pickups, ejects, ...); that
file was copied in whole and renamed pickup_campaigns.sqlite.merged_into_calibration. The tables here are prefixed so
they are easy to find next to the calibration tables (and calibration's own `runs` is a different table):
pickup_* = the robot's pickups / ejects, tipcheck_* = the camera tip check and its detector studies.
build_db.py rebuilds only its own (unprefixed) tables and keeps pickup_*, tipcheck_*, catalog_* and v_pickup_* /
v_tipcheck_*.
Every table and column is described in the database itself: catalog_tables and catalog_columns (CATALOG below).

Tables (times: unix seconds `t` + local ISO text `ts`; lengths in mm, dx/dy = actual - target):
    pickup_runs            one per run: stamp, script, argv, settings, seed, plan, start / end, stop reason, counts
    pickup_attempts        one per pickup attempt: pickups.csv's columns plus the head X/Y error at every stage:
                           approach_* (precise_xy landing at ZP 0), post_descent_* (after lowering, before any
                           correction), descent_end_* / push_end_* / push_mean_* / push_max_* (flat-server motion
                           recorder X/Y samples in the descent and push phases), seated, streak (seated in a row so far)
    pickup_ejects          one per eject: what was ejected, server message, camera verdict history, blow-out retries,
                           whether the next descent was blocked
    pickup_force_samples   the ZP torque samples of each pickup (force.csv)
    pickup_timelapse       one per time-lapse video; pickup_timelapse_frames: every frame's time and its pickup tag
    pickup_events          free-form log lines (incidents, stops, retries, notes)
    pickup_health          drive + camera health check before every trial (method_compare.py, 2026-10-29)
    cover_runs / cover_steps / cover_health / cover_events
                           deep-well plate cover gripper test (cover_gripper_test.py, 2026-10-30)
    transfer_runs / transfer_steps / transfer_health / transfer_events
                           plate transfer to the Byonoy reader, walked through step by step, one part per test
                           script (test_byonoy_lid_remove.py, 2026-11-03)
    pickup_xy_moves        every X/Y landing move and microadjustment of a pickup (method_compare.py, 2026-10-29)
    autocal_runs / autocal_probes / autocal_columns
                           force-sensing tip rack calibration: bare-head ZP probes (tip_autocal.py, 2026-11-06)
    drive_params           drive tuning parameters (gains, inertia, feed-forward, windows, jerk) in force during a
                           run, from the flat server's read-only start-up dump (x_tune_check.py, 2026-11-08)
    xyq_runs / xyq_moves / xyq_qtable / xyq_health / xyq_events
                           X/Y motion-profile tuning: velocity x acc x dec bandit over random moves (xy_qlearn.py,
                           2026-11-02)
    tipcheck_checks        one per camera check: kind (post_pickup / eject_in_place / eject_pose / eject_retry), where
                           the head was, region, scale, verdict, confidence, score, channel string, expected, frame paths
    tipcheck_features      per check x scope (region, ch1..ch8): DFT wedge ratio (fft), DFT candidates (cands), Sobel
                           vertical share (sobel), Hough line length (lines), the local decision and its score; since
                           2026-10-28 also the voting 'masked' features dcands / msobel / fftb (xiaocam.tips)
    tipcheck_arrays        per check: DFT log power spectrum of the region and of each channel strip, Sobel
                           near-vertical column / row profiles (numpy .npy bytes; load with campaign_db.load_array)
    tipcheck_sobel_sweep*, tipcheck_dft_*, tipcheck_sobel_hough_preview: offline detector studies (their scripts)
Views: v_pickup_attempts (attempt + its run's stamp / settings), v_tipcheck_region (check + its region features).
Never raises into the robot loop: a failed write is printed (DB WRITE FAILED) and the run goes on.
"""

import io
import json
import os
import sqlite3
import threading
import time

# DB = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data",
#                   "pickup_campaigns.sqlite")  # ORIGINAL
from oslhs.config import CAL_DB as DB  # (oslhs) was: next to this file

SCHEMA = """
CREATE TABLE IF NOT EXISTS cover_runs (run_id INTEGER PRIMARY KEY, stamp TEXT UNIQUE, script TEXT, argv TEXT,
    settings TEXT, plan TEXT, start_state TEXT, end_state TEXT, data_dir TEXT, t_start REAL, ts_start TEXT,
    t_end REAL, ts_end TEXT, stop_reason TEXT, n_actions INTEGER, n_ok INTEGER);
CREATE TABLE IF NOT EXISTS cover_steps (id INTEGER PRIMARY KEY, run_id INTEGER, n INTEGER, cycle INTEGER,
    action TEXT, src INTEGER, dst INTEGER, step TEXT, axis TEXT, target REAL, reached REAL, x REAL, y REAL, zp REAL,
    zg REAL, t_start REAL, ts_start TEXT, t_end REAL, dur_s REAL, ok INTEGER, error TEXT, gripper_code INTEGER,
    gripper_msg TEXT, covers_after TEXT, snapshot TEXT, tag TEXT, carried INTEGER);
CREATE TABLE IF NOT EXISTS cover_health (run_id INTEGER, n INTEGER, t REAL, ts TEXT, source TEXT, name TEXT,
    ok INTEGER, position REAL, detail TEXT);
CREATE TABLE IF NOT EXISTS cover_events (run_id INTEGER, t REAL, ts TEXT, kind TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS transfer_runs (run_id INTEGER PRIMARY KEY, stamp TEXT UNIQUE, script TEXT, part TEXT,
    argv TEXT, settings TEXT, plan TEXT, data_dir TEXT, t_start REAL, ts_start TEXT, t_end REAL, ts_end TEXT,
    stop_reason TEXT, n_steps INTEGER, n_ok INTEGER, last_step TEXT);
CREATE TABLE IF NOT EXISTS transfer_steps (id INTEGER PRIMARY KEY, run_id INTEGER, idx INTEGER, step TEXT,
    axis TEXT, target_x REAL, target_y REAL, target_z REAL, x REAL, y REAL, zp REAL, zg REAL, t_start REAL,
    ts_start TEXT, t_end REAL, dur_s REAL, ok INTEGER, skipped INTEGER, error TEXT, detail TEXT, tag TEXT);
CREATE TABLE IF NOT EXISTS transfer_health (run_id INTEGER, t REAL, ts TEXT, source TEXT, name TEXT, ok INTEGER,
    position REAL, detail TEXT);
CREATE TABLE IF NOT EXISTS transfer_events (run_id INTEGER, t REAL, ts TEXT, kind TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS transfer_reads (run_id INTEGER, t REAL, ts TEXT, step TEXT, wavelength_nm INTEGER,
    temperature_c REAL, dur_s REAL, data TEXT, mean REAL, min REAL, max REAL, csv TEXT);
CREATE TABLE IF NOT EXISTS piploc_columns (id INTEGER PRIMARY KEY, run_id INTEGER, plate INTEGER, col INTEGER,
    target_x REAL, target_y REAL, target_zp REAL, x REAL, y REAL, zp REAL, dx REAL, dy REAL, dzp REAL,
    xy_tries INTEGER, hold_s REAL, t_start REAL, ts_start TEXT, dur_s REAL, ok INTEGER, error TEXT, seat_zp REAL,
    tip_rack INTEGER, tip_col INTEGER, tag TEXT);
CREATE TABLE IF NOT EXISTS calval_compare (run_dir TEXT, family TEXT, label TEXT, pressure_mbar REAL, subset TEXT,
    n INTEGER, shot_rmse_ul REAL, cell_rmse_ul REAL, model_rmse_ul REAL, model_rmse_lo REAL, model_rmse_hi REAL, bias_ul REAL, sd_ul REAL, rel_rmse_pct REAL,
    n_cells INTEGER, shots_per_cell REAL, worst_cell_ul REAL, made TEXT);
CREATE TABLE IF NOT EXISTS calval_learning (method TEXT, hours REAL, n_shots INTEGER, rmse_ul REAL,
    rmse_adaptive_r3_ul REAL, rmse_m2validate_ul REAL, floor_ul REAL, made TEXT);
CREATE TABLE IF NOT EXISTS calval_cells (run_dir TEXT, pressure_mbar REAL, target_ul REAL, channel INTEGER, n INTEGER,
    mean_error_ul REAL, sd_ul REAL);
CREATE TABLE IF NOT EXISTS fft_pca (run_stamp TEXT, frame_idx INTEGER, scope TEXT, n INTEGER, x INTEGER, y INTEGER,
    size INTEGER, pc1 REAL, pc2 REAL, cluster INTEGER, path TEXT);
CREATE TABLE IF NOT EXISTS fft_pca_runs (run_stamp TEXT, frame_idx INTEGER, scope TEXT, samples INTEGER,
    features INTEGER, k INTEGER, silhouette REAL, explained TEXT, k_sweep TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS fft_raw_timelapse (run_stamp TEXT, idx INTEGER, t REAL, path TEXT, tag TEXT, roi TEXT,
    width INTEGER, height INTEGER, fx BLOB, row_fx BLOB, fy BLOB, col_fy BLOB);
CREATE TABLE IF NOT EXISTS tipcheck_timelapse (run_stamp TEXT, idx INTEGER, t REAL, path TEXT, tag TEXT, roi TEXT,
    channels INTEGER, calibrated INTEGER, present INTEGER, confidence REAL, score REAL, dcands REAL, msobel REAL,
    fftb REAL, fft REAL, cands REAL, sobel REAL, lines REAL, channel_verdicts TEXT, channel_scores TEXT, dft BLOB,
    sobel_col BLOB, sobel_row BLOB);
CREATE TABLE IF NOT EXISTS cover_timelapse_frames (run_id INTEGER, idx INTEGER, t REAL, ts TEXT, path TEXT, tag TEXT);
CREATE TABLE IF NOT EXISTS pickup_runs (run_id INTEGER PRIMARY KEY, stamp TEXT UNIQUE, script TEXT, argv TEXT,
    settings TEXT, seed INTEGER, plan TEXT, data_dir TEXT, t_start REAL, ts_start TEXT, t_end REAL, ts_end TEXT,
    stop_reason TEXT, n_done INTEGER, n_seated INTEGER, best_streak INTEGER);
CREATE TABLE IF NOT EXISTS pickup_attempts (id INTEGER PRIMARY KEY, run_id INTEGER, n INTEGER, t REAL, ts TEXT,
    rack INTEGER, col INTEGER, tag TEXT, push_profile TEXT, target_x REAL, target_y REAL, approach_zp REAL,
    approach_dx REAL, approach_dy REAL, approach_tries INTEGER, approach_ok INTEGER,
    post_descent_dx REAL, post_descent_dy REAL, corrected INTEGER,
    descent_end_dx REAL, descent_end_dy REAL, push_end_dx REAL, push_end_dy REAL,
    push_mean_dx REAL, push_mean_dy REAL, push_max_dx REAL, push_max_dy REAL,
    deepest_zp REAL, end_zp REAL, push_s REAL, push_result TEXT, fault INTEGER, seated INTEGER, streak INTEGER,
    contact_zp REAL, push_peak_nm REAL, push_hold_nm REAL, push_mean_nm REAL, t_at_limit_s REAL,
    push_impulse_nms REAL, n_torque INTEGER, server_message TEXT, steps TEXT, extra TEXT);
CREATE TABLE IF NOT EXISTS pickup_ejects (id INTEGER PRIMARY KEY, run_id INTEGER, after_n INTEGER, t REAL, ts TEXT,
    rack INTEGER, col INTEGER, message TEXT, tip_check TEXT, first_verdict TEXT, final_verdict TEXT,
    verified INTEGER, retries INTEGER, blowout_ms INTEGER, next_descent_blocked TEXT, max_blowout_mbar INTEGER,
    eject_waggle_mm REAL);
CREATE TABLE IF NOT EXISTS pickup_force_samples (run_id INTEGER, n INTEGER, rack INTEGER, col INTEGER, seated INTEGER,
    phase TEXT, t REAL, t_rel REAL, torque_nm REAL, pos_mm REAL, step TEXT);
CREATE TABLE IF NOT EXISTS tipcheck_checks (check_id INTEGER PRIMARY KEY, run_id INTEGER, n INTEGER, t REAL, ts TEXT,
    kind TEXT, label TEXT, rack INTEGER, col INTEGER, head_x REAL, head_y REAL, head_zp REAL, scale REAL,
    roi TEXT, roi_px TEXT, verdict TEXT, present INTEGER, confidence REAL, score REAL, channels TEXT,
    stuck TEXT, expected TEXT, calibrated INTEGER, duration_s REAL, annotated_path TEXT, raw_path TEXT,
    result TEXT);
CREATE TABLE IF NOT EXISTS tipcheck_features (check_id INTEGER, scope TEXT, fft REAL, cands REAL, sobel REAL,
    lines REAL, present INTEGER, confidence REAL, score REAL, dcands REAL, msobel REAL, fftb REAL);
CREATE TABLE IF NOT EXISTS tipcheck_arrays (check_id INTEGER, name TEXT, dtype TEXT, shape TEXT, data BLOB);
CREATE TABLE IF NOT EXISTS pickup_timelapse (id INTEGER PRIMARY KEY, run_id INTEGER, path TEXT, fps REAL,
    interval_s REAL, n_frames INTEGER, width INTEGER, height INTEGER, t_start REAL, t_end REAL,
    frames_deleted INTEGER);
CREATE TABLE IF NOT EXISTS pickup_timelapse_frames (run_id INTEGER, idx INTEGER, t REAL, src_w INTEGER, src_h INTEGER,
    tag TEXT);
CREATE TABLE IF NOT EXISTS pickup_events (run_id INTEGER, t REAL, ts TEXT, kind TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS tipcheck_sobel_sweep (sweep_ts TEXT, skip_top REAL, strength TEXT, max_angle REAL, measure TEXT,
    check_id INTEGER, state TEXT, value REAL);
CREATE TABLE IF NOT EXISTS tipcheck_sobel_sweep_summary (sweep_ts TEXT, skip_top REAL, strength TEXT, max_angle REAL,
    measure TEXT, tips_min REAL, tips_mean REAL, empty_max REAL, empty_mean REAL, margin REAL, dprime REAL,
    n_tips INTEGER, n_empty INTEGER);
CREATE INDEX IF NOT EXISTS i_pickups_run ON pickup_attempts(run_id, n);
CREATE INDEX IF NOT EXISTS i_checks_run ON tipcheck_checks(run_id, n);
CREATE INDEX IF NOT EXISTS i_features ON tipcheck_features(check_id);
CREATE INDEX IF NOT EXISTS i_arrays ON tipcheck_arrays(check_id);
CREATE INDEX IF NOT EXISTS i_force ON pickup_force_samples(run_id, n);
CREATE TABLE IF NOT EXISTS deck_tip_waypoints (id INTEGER PRIMARY KEY, ts TEXT, rack INTEGER, col INTEGER, label TEXT,
    x REAL, y REAL, zp REAL, world_x REAL, world_y REAL, world_z REAL, session TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS deck_tip_positions (layout TEXT, rack INTEGER, col INTEGER, row TEXT, well TEXT,
    x REAL, y REAL, approach_zp REAL, world_x REAL, world_y REAL, source TEXT,
    PRIMARY KEY (layout, rack, col, row));
CREATE TABLE IF NOT EXISTS xyq_runs (run_id INTEGER PRIMARY KEY, stamp TEXT UNIQUE, script TEXT, argv TEXT,
    settings TEXT, seed INTEGER, v_grid TEXT, acc_grid TEXT, dec_grid TEXT, envelope TEXT, reward TEXT,
    validate_actions TEXT, data_dir TEXT, resumed_from INTEGER, t_start REAL, ts_start TEXT, t_end REAL, ts_end TEXT,
    stop_reason TEXT, n_moves INTEGER, best_action TEXT);
CREATE TABLE IF NOT EXISTS xyq_moves (id INTEGER PRIMARY KEY, run_id INTEGER, n INTEGER, phase TEXT, policy TEXT,
    t REAL, ts TEXT, tag TEXT, state TEXT, dist_bin TEXT, axis_class TEXT, action TEXT, v_mm_s REAL, acc_pct REAL,
    dec_pct REAL, start_x REAL, start_y REAL, target_x REAL, target_y REAL, dist_mm REAL, duration_s REAL,
    ret_dx REAL, ret_dy REAL, settled_dx REAL, settled_dy REAL, read_dx REAL, read_dy REAL, overshoot_x REAL,
    overshoot_y REAL, settle_x_s REAL, settle_y_s REAL, reversals_x INTEGER, reversals_y INTEGER, fault INTEGER,
    n_samples INTEGER, reward REAL, q_before REAL, score REAL, error TEXT);
CREATE TABLE IF NOT EXISTS xyq_qtable (run_id INTEGER, after_n INTEGER, t REAL, state TEXT, action TEXT, n INTEGER,
    mean REAL, sd REAL);
CREATE TABLE IF NOT EXISTS xyq_health (run_id INTEGER, n INTEGER, t REAL, ts TEXT, name TEXT, ok INTEGER,
    position REAL, detail TEXT);
CREATE TABLE IF NOT EXISTS xyq_events (run_id INTEGER, t REAL, ts TEXT, kind TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS xyq_timelapse_frames (run_id INTEGER, idx INTEGER, t REAL, ts TEXT, path TEXT, tag TEXT,
    video TEXT, frames_deleted INTEGER);
CREATE TABLE IF NOT EXISTS xy_approach_trials (trial_id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, ts TEXT,
    stamp TEXT, target TEXT, profile TEXT, v_mm_s REAL, acc_pct REAL, dec_pct REAL, start_x REAL, start_y REAL,
    target_x REAL, target_y REAL, dist_mm REAL, pre_s REAL, first_landing_s REAL, on_target_s REAL, total_s REAL,
    corrections INTEGER, tries INTEGER, first_dx REAL, first_dy REAL, final_dx REAL, final_dy REAL, ok INTEGER,
    landings TEXT, error TEXT, data_dir TEXT);
CREATE INDEX IF NOT EXISTS i_xyq_moves ON xyq_moves(run_id, n);
CREATE INDEX IF NOT EXISTS i_xyq_q ON xyq_qtable(run_id, after_n);
CREATE TABLE IF NOT EXISTS catalog_tables (table_name TEXT PRIMARY KEY, grp TEXT, written_by TEXT, description TEXT);
CREATE TABLE IF NOT EXISTS catalog_columns (table_name TEXT, column_name TEXT, unit TEXT, description TEXT,
    PRIMARY KEY (table_name, column_name));
CREATE VIEW IF NOT EXISTS v_pickup_attempts AS
SELECT r.stamp AS run_stamp, r.settings AS run_settings, a.* FROM pickup_attempts a JOIN pickup_runs r USING (run_id);
CREATE VIEW IF NOT EXISTS v_tipcheck_region AS
SELECT c.*, f.fft, f.cands, f.sobel, f.lines, f.dcands, f.msobel, f.fftb
FROM tipcheck_checks c LEFT JOIN tipcheck_features f ON f.check_id = c.check_id AND f.scope = 'region';
CREATE TABLE IF NOT EXISTS autocal_runs (run_id INTEGER PRIMARY KEY, stamp TEXT UNIQUE, script TEXT, argv TEXT,
    rack INTEGER, cols TEXT, base_layout TEXT, settings TEXT, data_dir TEXT, t_start REAL, ts_start TEXT, t_end REAL,
    ts_end TEXT, stop_reason TEXT, n_probes INTEGER, n_cols_done INTEGER, pitch_mm REAL, y_slope_mm_per_col REAL,
    rim_slant_mm_per_col REAL, col0_x REAL, col0_y REAL, col11_x REAL, col11_y REAL, saved_layout TEXT);
CREATE TABLE IF NOT EXISTS autocal_probes (id INTEGER PRIMARY KEY, run_id INTEGER, n INTEGER, rack INTEGER,
    col INTEGER, axis TEXT, side INTEGER, offset_mm REAL, cmd_x REAL, cmd_y REAL, x REAL, y REAL, free INTEGER,
    contact_zp REAL, end_zp REAL, peak_nm REAL, n_torque INTEGER, t0 REAL, t1 REAL, ts TEXT, tag TEXT);
CREATE TABLE IF NOT EXISTS autocal_columns (id INTEGER PRIMARY KEY, run_id INTEGER, rack INTEGER, col INTEGER,
    pred_x REAL, pred_y REAL, cx REAL, cy REAL, x_lo REAL, x_hi REAL, y_lo REAL, y_hi REAL, half_x REAL, half_y REAL,
    rim_zp REAL, probes INTEGER, t REAL, ts TEXT);
CREATE TABLE IF NOT EXISTS drive_params (id INTEGER PRIMARY KEY, source TEXT, run_id INTEGER, dump_t REAL,
    dump_ts TEXT, dump_file TEXT, axis TEXT, name TEXT, pnu INTEGER, fas_id TEXT, value REAL, value_text TEXT,
    error TEXT, t REAL, ts TEXT);
"""

# ADDED 2026-10-28 14:30: what every table and column means, written into catalog_tables / catalog_columns.
# table: (group, written by, description, {column: (unit, description)})
_XY = "mm, actual - target"
CATALOG = {
    "pickup_runs": ("pickup", "server_pickup_test.py / pickup_campaign.py", "One row per pickup test / campaign run.", {
        "run_id": ("", "key; every pickup_* / tipcheck_* row of the run carries it"),
        "stamp": ("", "YYYY-MM-DD_HHMMSS start stamp; also the CSV run folder name"),
        "script": ("", "script that ran"), "argv": ("", "its command-line arguments (the pickup flags)"),
        "settings": ("", "the settings in words (push, X/Y acc, blow-out, tip check, stop rule)"),
        "seed": ("", "random seed of the column plan"), "plan": ("", "planned pickups, rRcC in order"),
        "data_dir": ("path", "folder with the run's CSVs and tip check frames"),
        "t_start": ("unix s", "start"), "ts_start": ("local time", "start"), "t_end": ("unix s", "end (NULL: died)"),
        "ts_end": ("local time", "end"), "stop_reason": ("", "why the run stopped"),
        "n_done": ("count", "pickups done"), "n_seated": ("count", "pickups seated"),
        "best_streak": ("count", "most seated pickups in a row")}),
    "pickup_attempts": ("pickup", "server_pickup_test.py", "One row per pickup attempt (pickups.csv + X/Y errors).", {
        "id": ("", "key"), "run_id": ("", "pickup_runs.run_id"), "n": ("", "attempt number in the run (1-based)"),
        "t": ("unix s", "when the row was written (after the pickup)"), "ts": ("local time", "same as t"),
        "rack": ("", "tip rack 0 / 1"), "col": ("", "tip rack column 0-11"),
        "tag": ("", "motion recorder tag prefix of the attempt (flat-server data/motion/<date>.sqlite)"),
        "push_profile": ("", "how the tips were pushed on (short = blind drive to push ZP)"),
        "target_x": ("mm machine", "column waypoint X"), "target_y": ("mm machine", "column waypoint Y"),
        "approach_zp": ("mm machine", "descent depth before the push (ZP: larger = lower)"),
        "approach_dx": (_XY, "X error after the X/Y approach at ZP 0"), "approach_dy": (_XY, "Y error, same"),
        "approach_tries": ("count", "X/Y moves needed to land within tolerance (readjustments)"),
        "approach_ok": ("0/1", "approach landed within tolerance"),
        "post_descent_dx": (_XY, "X error after lowering, before any correction. CAUTION: server_pickup_test.py "
                                 "rows with corrected = 1 hold the error AFTER the correction (correct_after_descent "
                                 "returns that; found 2026-10-29); method_compare.py rows (method set) are pre-correction. From "
                                 "2026-11-09 server_pickup_test.py rows are pre-correction too"),
        "post_descent_dy": (_XY, "Y error, same (same caution)"),
        "post_correction_dx": (_XY, "X error after the post-descent correction (= post_descent_dx when none was "
                                    "needed); method_compare.py, and server_pickup_test.py from 2026-11-09"),
        "post_correction_dy": (_XY, "Y error, same"),
        "corrected": ("0/1", "an X/Y correction was made after the descent (readjustment)"),
        "descent_end_dx": (_XY, "X at the end of the descent (motion recorder)"), "descent_end_dy": (_XY, "Y, same"),
        "push_end_dx": (_XY, "X at the end of the push"), "push_end_dy": (_XY, "Y, same"),
        "push_mean_dx": (_XY, "mean X during the push"), "push_mean_dy": (_XY, "mean Y during the push"),
        "push_max_dx": (_XY, "largest |X error| during the push (signed)"), "push_max_dy": (_XY, "Y, same"),
        "deepest_zp": ("mm machine", "deepest ZP reached; seated when >= 96.5 (SEATED_ZP)"),
        "end_zp": ("mm machine", "ZP at the end of the push"), "push_s": ("s", "push duration"),
        "push_result": ("", "how the push ended"), "fault": ("0/1", "a drive fault during the pickup"),
        "seated": ("0/1", "tips seated (deepest_zp >= SEATED_ZP)"),
        "streak": ("count", "seated pickups in a row up to and including this one"),
        "contact_zp": ("mm machine", "ZP where the torque rose (tips touched); 0 = no torque rise found "
                                     "(server_pickup_test.py from 2026-11-09; NULL before)"),
        "push_peak_nm": ("N m", "peak ZP torque in the push"), "push_hold_nm": ("N m", "torque held at the end"),
        "push_mean_nm": ("N m", "mean torque in the push"), "t_at_limit_s": ("s", "time at the torque limit"),
        "push_impulse_nms": ("N m s", "torque integrated over the push"), "n_torque": ("count", "torque samples"),
        "server_message": ("", "flat server's pickup message"), "steps": ("", "server pickup steps (JSON)"),
        # ADDED 2026-11-08: rim contact in the push (scale_cal/rim_contact.py; thresholds there)
        "rim_max_nm": ("N m", "largest |ZP torque| in the rim zone (ZP 90.5-95, first 0.1 s of the push skipped): "
                              "clean < 0.05, brush 0.05-0.11 (nozzle touched a tip rim and slid in), stall >= 0.11"),
        "rim_max_zp": ("mm machine", "ZP of rim_max_nm"),
        "rim_impulse_nms": ("N m s", "|ZP torque| dt over the rim zone (same skip)"),
        "seat_start_zp": ("mm machine", "first ZP past the rim zone with |torque| > 0.08 N m: the cone meeting the "
                                        "tip collar (early = tight tips; 2026-11-08 the tips that would not eject "
                                        "started seating at 97.2 against ~97.9 typical)"),
        "rim_class": ("", "clean / brush / stall from rim_max_nm (none (not pushed): the pickup never pushed)"),
        "seat_start_rule": ("", "how seat_start_zp was found: |torque| > 0.08 N m past the rim zone, else 'no seating "
                                "torque' (the tips slid on; value = deepest ZP of the push); 'not reached' = ZP never got past "
                                "the rim zone (seat_start_zp 0); 'not pushed/lowered: ...' (seat_start_zp 0). "
                                "ADDED 2026-11-09"),
        # ADDED 2026-10-29: method comparison campaign (method_compare.py); NULL for other runs
        "method": ("", "pickup sequence. method_compare.py: old (undamped, no X/Y readjustment, straight drive) / "
                       "old+ (undamped, readjustments, straight drive) / new (damped, readjustments, short push); "
                       "server_pickup_test.py (from 2026-11-09): the push, approach, correction, motion profile and "
                       "deck layout in words"),
        "camera_verdict": ("", "camera after the pickup: tips / empty / unsure / error (POSE verdict when the "
                               "in-place check did not say tips)"),
        "rim_catch": ("0/1", "ZP torque >= rim_catch_threshold_nm while ZP was still above the seat zone "
                             "(see pickup_runs.settings for the thresholds)"),
        "rim_catch_zp": ("mm machine", "ZP of the first rim-catch sample (server_pickup_test.py from 2026-11-09: "
                                       "first rim-zone sample >= 0.05 N m; with rim_catch 0, the rim-zone maximum)"),
        "rim_catch_nm": ("N m", "torque of the first rim-catch sample (same; with rim_catch 0, the rim-zone max)"),
        "outcome": ("", "success (depth seated, camera tips, no rim catch) / failed: <which signals>"),
        "approach_corrections": ("count", "corrective X/Y moves at ZP 0 after the first landing (approach_tries - 1; "
                                          "0 for a method without readjustments)"),
        "descent_corrections": ("count", "corrective X/Y moves after the descent (0 when not corrected)"),
        "total_corrections": ("count", "approach_corrections + descent_corrections: every microadjustment; each "
                                       "move is a row in pickup_xy_moves"),
        "trial_s": ("s", "whole trial time: approach to the end of the eject verification (server_pickup_test.py "
                          "from 2026-11-09; a failed pickup: to its camera check, or its eject when tips came up)"),
        "extra": ("JSON", "every command-line setting of the run + seed (server_pickup_test.py from 2026-11-09), "
                          "plus any other fields of the row")}),
    "pickup_ejects": ("pickup", "server_pickup_test.py", "One row per eject, with its camera verification.", {
        "id": ("", "key"), "run_id": ("", "pickup_runs.run_id"), "after_n": ("", "attempt n that put the tips on"),
        "t": ("unix s", "when written"), "ts": ("local time", "same"), "rack": ("", "rack ejected into"),
        "col": ("", "column ejected into"), "message": ("", "server eject message (never checks the tips)"),
        "tip_check": ("", "camera verdict history, first / retries"), "first_verdict": ("", "first camera verdict"),
        "final_verdict": ("", "last camera verdict"), "verified": ("0/1", "camera said empty in the end"),
        "retries": ("count", "blow-out + re-eject retries"), "blowout_ms": ("ms", "retry blow-out valve time"),
        "next_descent_blocked": ("", "whether the next descent hit leftover tips"),
        "max_blowout_mbar": ("mbar", "strongest retry blow-out pressure"),
        "eject_waggle_mm": ("mm", "X/Y waggle amplitude of the last-resort retry"),
        "reseat_zp": ("mm", "deepest ZP of the reseat (tips picked up again over the column after the blow-out "
                            "re-ejects failed, then ejected again; ADDED 2026-10-30); NULL = no reseat (from "
                            "2026-11-09: 0 = no reseat)")}),
    "pickup_force_samples": ("pickup", "server_pickup_test.py", "ZP torque samples of each pickup (force.csv).", {
        "run_id": ("", "pickup_runs.run_id"), "n": ("", "pickup_attempts.n"), "rack": ("", ""), "col": ("", ""),
        "seated": ("0/1", "the attempt seated"), "phase": ("", "descent / push / ..."), "t": ("unix s", ""),
        "t_rel": ("s", "from the start of the push"), "torque_nm": ("N m", "ZP drive torque"),
        "pos_mm": ("mm machine", "ZP position"), "step": ("", "server step name")}),
    "pickup_timelapse": ("pickup", "pickup_campaign.py", "One row per campaign time-lapse video.", {
        "id": ("", "key"), "run_id": ("", "pickup_runs.run_id"), "path": ("path", "the .mp4"),
        "fps": ("frames/s", "video frame rate"), "interval_s": ("s", "time between captures"),
        "n_frames": ("count", "frames"), "width": ("px", "video width"), "height": ("px", "video height"),
        "t_start": ("unix s", ""), "t_end": ("unix s", ""),
        "frames_deleted": ("0/1", "the photos were deleted after the video was verified")}),
    "pickup_timelapse_frames": ("pickup", "pickup_campaign.py", "Every time-lapse frame.", {
        "run_id": ("", "pickup_runs.run_id"), "idx": ("", "frame index in the video"),
        "t": ("unix s", "capture time"), "src_w": ("px", "captured width (2048 = QXGA)"),
        "src_h": ("px", "captured height"), "tag": ("", "the run tag at capture (which pickup n)")}),
    "pickup_events": ("pickup", "campaign_db.event", "Free-form log lines: incidents, stops, retries, notes.", {
        "run_id": ("", "pickup_runs.run_id"), "t": ("unix s", ""), "ts": ("local time", ""),
        "kind": ("", "stop / eject_retry / tip_check_error / timelapse / ..."), "text": ("", "")}),
    "tipcheck_checks": ("tipcheck", "server_pickup_test.py / pickup_campaign.py",
                        "One row per XIAO camera tip check (QXGA 2048x1536 frames).", {
        "check_id": ("", "key; tipcheck_features / tipcheck_arrays rows carry it"),
        "run_id": ("", "pickup_runs.run_id"), "n": ("", "pickup_attempts.n it belongs to"), "t": ("unix s", ""),
        "ts": ("local time", ""), "kind": ("", "post_pickup / eject_in_place / eject_pose / eject_retry / validate_in_place"),
        "label": ("", "frame label"), "rack": ("", ""), "col": ("", ""),
        "head_x": ("mm machine", "head X at the check"), "head_y": ("mm machine", ""), "head_zp": ("mm machine", ""),
        "scale": ("", "head's apparent size vs POSE (region scaled for X)"),
        "roi": ("image fractions", "tip region x1,y1,x2,y2"), "roi_px": ("px", "same in pixels"),
        "verdict": ("", "tips / empty / unsure"), "present": ("0/1", "region says tips"),
        "confidence": ("0-1", ""), "score": ("", "fused detector score"),
        "channels": ("", "per strip T = tip, - = none (8 chars)"), "stuck": ("", "strips 1-8 that show a tip"),
        "expected": ("", "what should be there (labels for evaluation)"), "calibrated": ("0/1", "references set"),
        "duration_s": ("s", "check time"), "annotated_path": ("path", "annotated frame"),
        "raw_path": ("path", "raw full-resolution frame"), "result": ("JSON", "the full check result")}),
    "tipcheck_features": ("tipcheck", "server_pickup_test.py / pickup_campaign.py",
                          "DFT + Sobel detector features per check, for the whole region and each of 8 strips.", {
        "check_id": ("", "tipcheck_checks.check_id"), "scope": ("", "region or ch1..ch8"),
        "fft": ("ratio", "DFT wedge power ratio (tip edges = vertical-frequency energy)"),
        "cands": ("count", "DFT candidate peaks"), "sobel": ("share", "Sobel strong near-vertical gradient share"),
        "lines": ("px", "Hough line length"), "present": ("0/1", "local decision"), "confidence": ("0-1", ""),
        "score": ("", "local fused score"), "dcands": ("count", "'masked' detector: DFT candidates"),
        "msobel": ("share", "'masked' detector: Sobel share inside the DFT mask"),
        "fftb": ("ratio", "'masked' detector: DFT ratio below the band")}),
    "tipcheck_arrays": ("tipcheck", "server_pickup_test.py / pickup_campaign.py",
                        "Raw DFT spectra and Sobel profiles per check (numpy .npy bytes; campaign_db.load_array).", {
        "check_id": ("", "tipcheck_checks.check_id"),
        "name": ("", "dft (region log10 power, 64x64) / dft_ch (8x64x64) / sobel_col / sobel_row (128 profile)"),
        "dtype": ("", "numpy dtype"), "shape": ("", "JSON list"), "data": ("npy bytes", "")}),
    "tipcheck_sobel_sweep": ("tipcheck", "sobel_sweep.py", "Offline Sobel parameter sweep: value per frame x setting.", {}),
    "tipcheck_sobel_sweep_summary": ("tipcheck", "sobel_sweep.py", "Sobel sweep: tips/empty separation per setting.", {}),
    "tipcheck_sobel_hough_preview": ("tipcheck", "plot_sobel_hough.py", "Offline Sobel + Hough preview per frame.", {}),
    "tipcheck_dft_guide_sweep": ("tipcheck", "dft_guide_sweep.py", "Offline DFT-guided Sobel sweep per frame.", {}),
    "tipcheck_dft_guide_sweep_summary": ("tipcheck", "dft_guide_sweep.py", "DFT guide sweep per setting.", {}),
    "tipcheck_dft_guided_preview": ("tipcheck", "plot_dft_guided_sobel.py", "Offline DFT-guided Sobel preview.", {}),
    "tipcheck_dft_masked_preview": ("tipcheck", "plot_dft_masked_sobel.py", "Offline DFT-masked Sobel preview.", {}),
    "tipcheck_dft_only_preview": ("tipcheck", "plot_dft_only.py", "Offline DFT-only detector preview.", {}),
    "tipcheck_dft_threshold_sweep": ("tipcheck", "dft_threshold_sweep.py", "Offline DFT threshold sweep per frame.", {}),
    "tipcheck_dft_threshold_sweep_summary": ("tipcheck", "dft_threshold_sweep.py", "DFT threshold sweep per setting.", {}),
    "deck_tip_waypoints": ("deck", "campaign_db.deck_tips", "Tip rack positions jogged by hand (jog server waypoints).", {
        "id": ("", "key"), "ts": ("local time", "when jogged"), "rack": ("", "tip rack 0 / 1"),
        "col": ("", "column 0-11 (row A nozzle over it)"), "label": ("", "waypoint label typed in the jog server"),
        "x": ("mm machine", "X"), "y": ("mm machine", "Y"), "zp": ("mm machine", "ZP as jogged (larger = lower)"),
        "world_x": ("mm world", "X + 0.25"), "world_y": ("mm world", "399.6 - Y"), "world_z": ("mm world", "223 - ZP"),
        "session": ("path", "jog session JSONL"), "note": ("", "")}),
    "deck_tip_positions": ("deck", "campaign_db.deck_tips",
                           "Every tip of each rack (8 rows x 12 columns) from the jogged col 0 / col 11 waypoints: "
                           "columns linear between them, rows B-H 9 mm steps in +Y machine (Festo1000uLTipRack).", {
        "layout": ("", "deck layout date (rack placement) the positions belong to"), "rack": ("", "0 / 1"),
        "col": ("", "0-11"), "row": ("", "A-H"), "well": ("", "A1..H12"), "x": ("mm machine", "X of that tip"),
        "y": ("mm machine", "Y of that tip"), "approach_zp": ("mm machine", "approach depth (capped at 91.5)"),
        "world_x": ("mm world", "X + 0.25 (PLR FestoDeck, agrees to 0.001 mm)"), "world_y": ("mm world", "399.6 - Y"),
        "source": ("", "jogged (col 0 / 11, row A) or extrapolated")}),
    "pickup_xy_moves": ("pickup", "method_compare.py",
                        "Every X/Y landing move of a pickup (ADDED 2026-10-29): the first landing and each "
                        "microadjustment, at ZP 0 (approach) and after the descent (post_descent).", {
        "run_id": ("", "pickup_runs.run_id"), "n": ("", "pickup_attempts.n"), "stage": ("", "approach / post_descent"),
        "try": ("", "1 = first landing (or the post-descent check move), 2.. = corrections; XY_TRIES + 1 = back to "
                    "the best point"),
        "correction": ("0/1", "this move was a microadjustment (aimed off by part of the last error)"),
        "cmd_x": ("mm machine", "commanded X (the target, or aimed off from it)"), "cmd_y": ("mm machine", ""),
        "x": ("mm machine", "X read back after the move (encoder)"), "y": ("mm machine", ""),
        "dx": ("mm, actual - target", "X error after the move"), "dy": ("mm, actual - target", ""),
        "t": ("unix s", "when read back"), "note": ("", "")}),
    "pickup_health": ("pickup", "method_compare.py",
                      "Health check before every trial (ADDED 2026-10-29): one row per drive axis and one for the "
                      "camera.", {
        "run_id": ("", "pickup_runs.run_id"), "n": ("", "trial number it precedes"), "t": ("unix s", ""),
        "ts": ("local time", ""), "source": ("", "drive / camera"), "name": ("", "axis X / Y / ZP / ZG, or xiao"),
        "ok": ("0/1", "drive referenced + enabled + no fault; camera connected and streaming"),
        "position": ("mm machine", "axis position (drives)"),
        "detail": ("JSON", "drive: referenced, operation_enabled, fault_present, current_fault_code/name, "
                           "last_fault_buffer_code/name; camera: the service's /api/status")}),
    "cover_runs": ("cover", "cover_gripper_test.py",
                   "Deep-well plate cover gripper unit test runs (ADDED 2026-10-30): one row per run.", {
        "run_id": ("", "run number (cover_steps / cover_health / cover_events.run_id)"), "stamp": ("", "run folder "
        "stamp, tests/scale_cal/data/<stamp>_covertest/"), "script": ("", ""), "argv": ("", "command-line flags"),
        "settings": ("", "waypoints, ZG depths, speeds, settle times"),
        "plan": ("", "the actions in order, e.g. single:0 move:0>1 (one cycle) x cycles"),
        "start_state": ("JSON", "covers on deep0 / deep1 at the start (as given by --start)"),
        "end_state": ("JSON", "covers per plate at the end, as tracked by the script"),
        "data_dir": ("", "run folder (blackbox.md, manifest.md, REPORT.md, snapshots/)"),
        "t_start": ("unix s", ""), "ts_start": ("local time", ""), "t_end": ("unix s", ""), "ts_end": ("local time", ""),
        "stop_reason": ("", "'all actions done' or why it stopped"), "n_actions": ("count", "actions done"),
        "n_ok": ("count", "actions whose every step reached its target with no fault")}),
    "cover_steps": ("cover", "cover_gripper_test.py",
                    "Every step of every cover action (ADDED 2026-10-30): raise, X/Y travel, ZG lowering, grip / "
                    "release, ZG lift, snapshot. The gripper has no sensor (pneumatic, blind): ok means the motion "
                    "reached its target and the gripper call returned; whether the cover moved is in the snapshots.", {
        "run_id": ("", "cover_runs.run_id"), "n": ("", "action number in the run (1..)"), "cycle": ("", "cycle (1..)"),
        "action": ("", "pick / place (an action like move:0>1 is a pick on 0 and a place on 1)"),
        "src": ("plate", "deep plate picked from (0/1)"), "dst": ("plate", "deep plate placed on (0/1)"),
        "step": ("", "retract / travel_xy / lower / grip / release / lift / snapshot"),
        "axis": ("", "moved axis (ZP, ZG, XY) or gripper / camera"), "target": ("mm machine", "commanded position "
        "(XY: X; Y is in y)"), "reached": ("mm machine", "position read back after the step"),
        "x": ("mm machine", "X after the step"), "y": ("mm machine", "Y after the step"),
        "zp": ("mm machine", "ZP after the step"), "zg": ("mm machine", "ZG after the step"),
        "t_start": ("unix s", ""), "ts_start": ("local time", ""), "t_end": ("unix s", ""), "dur_s": ("s", ""),
        "ok": ("0/1", "reached target within tolerance, no exception / fault"), "error": ("", "exception text"),
        "gripper_code": ("", "grip / release: Status.code from the server (0 = ok)"),
        "gripper_msg": ("", "grip / release: Status.message"),
        "covers_after": ("JSON", "covers per plate after the step as tracked by the script"),
        "snapshot": ("path", "camera frame saved after a lift / release (raw, stream resolution)"),
        "carried": ("count", "covers in this pick / place: 1, or 2 for movestack (the whole stack gripped by its "
                             "bottom cover at grip0); ADDED 2026-10-30"),
        "tag": ("", "motion-recorder tag (flat-server data/motion/<date>.sqlite)")}),
    "cover_health": ("cover", "cover_gripper_test.py",
                     "Drive health check before every cover action (ADDED 2026-10-30): one row per axis.", {
        "run_id": ("", "cover_runs.run_id"), "n": ("", "action it precedes"), "t": ("unix s", ""),
        "ts": ("local time", ""), "source": ("", "drive"), "name": ("", "axis"), "ok": ("0/1", "referenced + "
        "enabled + no fault"), "position": ("mm machine", ""), "detail": ("JSON", "gantry diagnostics")}),
    "calval_compare": ("calibration", "m2_vs_adaptive_report.py",
                       "Validation accuracy of the adaptive calibration vs the M2 model (ADDED 2026-11-01), one row per "
                       "validation run x pressure x target set; single-channel aspirates, error = measured - target. "
                       "Rebuilt by each run of the script.", {
        "run_dir": ("", "runs.run_dir"), "family": ("", "adaptive | M2"), "label": ("", "short name"),
        "pressure_mbar": ("mbar", "aspirate pressure"), "subset": ("", "'all targets' or '50-100 by 10'"),
        "n": ("count", "shots"), "shot_rmse_ul": ("uL", "RMSE over every shot (includes weighing noise)"),
        "cell_rmse_ul": ("uL", "RMSE of the mean error per channel x target cell"),
        "model_rmse_ul": ("uL", "cell RMSE with the leftover noise removed: sqrt(cell^2 - mean(sd^2/n)); the "
                          "calibration's systematic error"), "model_rmse_lo": ("uL", "95 % bootstrap CI, low"),
        "model_rmse_hi": ("uL", "95 % bootstrap CI, high"), "bias_ul": ("uL", "mean error"),
        "sd_ul": ("uL", "sd of the error"), "rel_rmse_pct": ("%", "RMSE of error / target"),
        "n_cells": ("count", "channel x target cells"), "shots_per_cell": ("count", "mean shots per cell"),
        "worst_cell_ul": ("uL", "largest |mean error| of any cell"), "made": ("local time", "when computed")}),
    "calval_learning": ("calibration", "calibration_learning_curve.py",
                        "Learning curve (ADDED 2026-11-01): each method refitted every 15 min of its calibration runs "
                        "on the data so far, scored on the same held-out -20 mbar single-channel validation cells.", {
        "method": ("", "adaptive | M2"), "hours": ("h", "cumulative rig hours of the method's calibration runs"),
        "n_shots": ("count", "calibration aspirates used in the fit"),
        "rmse_ul": ("uL", "RMSE of predicted vs measured cell means, both test sets (NULL = too little data)"),
        "rmse_adaptive_r3_ul": ("uL", "same, adaptive round 3 test cells only (tip set 19)"),
        "rmse_m2validate_ul": ("uL", "same, M2 validation test cells only (tip set 22)"),
        "floor_ul": ("uL", "noise left in the test cell means; no model scores below it"),
        "made": ("local time", "when computed")}),
    "calval_cells": ("calibration", "m2_vs_adaptive_report.py",
                     "Mean error per channel x target of each validation run (ADDED 2026-11-01).", {
        "run_dir": ("", "runs.run_dir"), "pressure_mbar": ("mbar", ""), "target_ul": ("uL", ""),
        "channel": ("", "user channel 1-8"), "n": ("count", "shots"), "mean_error_ul": ("uL", "measured - target"),
        "sd_ul": ("uL", "sd of the shots")}),
    "fft_pca": ("tipcheck", "fft_pca_clusters.py",
                "PCA of raw FFT spectra + k-means on (PC1, PC2) (ADDED 2026-10-30). scope 'patches': tiles of one "
                "frame's tip region; scope 'frames': every frame of the run.", {
        "run_stamp": ("", "the run's stamp (cover_runs.stamp)"), "frame_idx": ("", "the frame analysed (tiles) / "
        "marked (frames)"), "scope": ("", "patches | frames"), "n": ("", "tile number (0..) or frame number (1..)"),
        "x": ("px", "tile left edge in the full frame"), "y": ("px", "tile top edge in the full frame"),
        "size": ("px", "tile side"), "pc1": ("", "score on PC1"), "pc2": ("", "score on PC2"),
        "cluster": ("", "k-means cluster, 0 = largest"), "path": ("path", "frame JPEG (frames scope)")}),
    "fft_pca_runs": ("tipcheck", "fft_pca_clusters.py", "One row per fft_pca analysis (ADDED 2026-10-30).", {
        "run_stamp": ("", ""), "frame_idx": ("", ""), "scope": ("", "patches | frames"),
        "samples": ("count", "tiles or frames"), "features": ("count", "spectrum bins per sample (covariance is "
        "features x features)"), "k": ("count", "clusters, best silhouette for 2..6"),
        "silhouette": ("-1..1", "mean silhouette on (PC1, PC2)"), "explained": ("JSON", "variance share of PC1..10"),
        "k_sweep": ("JSON", "[k, silhouette] tried"), "note": ("", "tile size / region")}),
    "fft_raw_timelapse": ("tipcheck", "timelapse_raw_fft.py",
                          "Raw 2D FFT of the tip region of each time-lapse frame (ADDED 2026-10-30): no window, no "
                          "mean removal, no mask, no thresholds; log10 |F|^2, fftshifted.", {
        "run_stamp": ("", "the run's stamp (cover_runs.stamp)"), "idx": ("", "frame number (1..)"),
        "t": ("unix s", "when the frame was taken"), "path": ("path", "the JPEG"),
        "tag": ("", "motion tag of the step the robot was on"), "roi": ("JSON", "region cropped, fractions"),
        "width": ("px", "crop width"), "height": ("px", "crop height"),
        "fx": ("npy float32, cycles/px", "frequency axis of row_fx"),
        "row_fx": ("npy float32, log10 power", "spectrum centre row, fy = 0 (vertical structures)"),
        "fy": ("npy float32, cycles/px", "frequency axis of col_fy"),
        "col_fy": ("npy float32, log10 power", "spectrum centre column, fx = 0 (horizontal structures)")}),
    "tipcheck_timelapse": ("tipcheck", "timelapse_detector_figures.py",
                           "The tip detector (xiaocam.tips) run offline on time-lapse frames (ADDED 2026-10-30): one "
                           "row per frame, region and references as in the service at the time of the analysis.", {
        "run_stamp": ("", "the run's stamp (cover_runs.stamp)"), "idx": ("", "frame number (1..)"),
        "t": ("unix s", "when the frame was taken"), "path": ("path", "the JPEG"),
        "tag": ("", "motion tag of the step the robot was on"), "roi": ("JSON", "tip region used, fractions"),
        "channels": ("count", "channel strips"), "calibrated": ("0/1", "references were set"),
        "present": ("0/1", "region verdict: tips"), "confidence": ("0..1", ""), "score": ("0..1", "0 = like empty, "
        "1 = like tips"), "dcands": ("", "DFT tip candidates (voting)"), "msobel": ("", "Sobel column cover inside "
        "the DFT mask (voting)"), "fftb": ("", "DFT band ratio (voting)"), "fft": ("", "old feature, no vote"),
        "cands": ("", "old feature, no vote"), "sobel": ("", "old feature, no vote"), "lines": ("", "old feature, "
        "no vote"), "channel_verdicts": ("", "T / - per channel strip"), "channel_scores": ("JSON", "score per strip"),
        "dft": ("npy float16 64x64", "region DFT log10 power spectrum (camera_tipcheck.pattern_arrays)"),
        "sobel_col": ("npy float32 128", "Sobel near-vertical share per column"),
        "sobel_row": ("npy float32 128", "Sobel near-vertical share per row")}),
    "cover_timelapse_frames": ("cover", "cover_gripper_test.py --timelapse-fps",
                               "One row per time-lapse frame of a cover run (ADDED 2026-10-30): raw stream JPEGs, "
                               "kept in <run>/timelapse_frames/, compiled into <run>/timelapse.mp4.", {
        "run_id": ("", "cover_runs.run_id"), "idx": ("", "frame number (1..)"), "t": ("unix s", "when taken"),
        "ts": ("local time", ""), "path": ("path", "the JPEG"),
        "tag": ("", "motion tag of the step the robot was on (covertest/<stamp>/n=<action>/<pick|place>/<step>)")}),
    "transfer_runs": ("transfer", "test_byonoy_lid_remove.py",
                      "Plate-transfer-to-Byonoy walkthrough runs (ADDED 2026-11-03): one row per run of one part "
                      "(lid_remove, ...).", {
        "run_id": ("", "run number (transfer_steps / transfer_health / transfer_events.run_id)"),
        "stamp": ("", "run folder stamp, tests/scale_cal/data/<stamp>_<part>/"), "script": ("", ""),
        "part": ("", "which part of the transfer: lid_remove, ..."), "argv": ("", "command-line flags"),
        "settings": ("", "waypoints (byonoy_station constants), speeds, settle times, tolerance"),
        "plan": ("", "the steps in order"), "data_dir": ("", "run folder (blackbox.md, manifest.md, REPORT.md)"),
        "t_start": ("unix s", ""), "ts_start": ("local time", ""), "t_end": ("unix s", ""), "ts_end": ("local time", ""),
        "stop_reason": ("", "'all steps done', 'stopped after <step>', 'operator quit at <step>' or the failure"),
        "n_steps": ("count", "steps run (not skipped)"), "n_ok": ("count", "steps that reached their target"),
        "last_step": ("", "last step completed ok (resume with --from the next one)")}),
    "transfer_steps": ("transfer", "test_byonoy_lid_remove.py",
                       "Every step of a transfer walkthrough (ADDED 2026-11-03): cover, X/Y travel, ZG lower / lift, "
                       "grip / release. The gripper is blind (pneumatic, no sensor): ok means the move reached its "
                       "target and the call returned; whether the lid came along is the operator's call.", {
        "run_id": ("", "transfer_runs.run_id"), "idx": ("", "step number in the part's plan (1..)"),
        "step": ("", "step name, e.g. lower_to_grip"), "axis": ("", "XY, ZG, ZP, gripper, cover"),
        "target_x": ("mm machine", "commanded X (XY steps)"), "target_y": ("mm machine", "commanded Y (XY steps)"),
        "target_z": ("mm machine", "commanded ZG / ZP (Z steps)"),
        "x": ("mm machine", "X read back after the step"), "y": ("mm machine", "Y after"),
        "zp": ("mm machine", "ZP after"), "zg": ("mm machine", "ZG after (counts up going DOWN)"),
        "t_start": ("unix s", ""), "ts_start": ("local time", ""), "t_end": ("unix s", ""), "dur_s": ("s", ""),
        "ok": ("0/1", "reached target within tolerance, no exception, move guard allowed it"),
        "skipped": ("0/1", "operator skipped it (s at the prompt)"), "error": ("", "exception / miss text"),
        "detail": ("JSON", "gripper Status code / message, cover status, operator note"),
        "tag": ("", "motion-recorder tag (flat-server data/motion/<date>.sqlite)")}),
    "transfer_health": ("transfer", "test_byonoy_lid_remove.py",
                        "Drive and top-cover health before a transfer part (ADDED 2026-11-03).", {
        "run_id": ("", "transfer_runs.run_id"), "t": ("unix s", ""), "ts": ("local time", ""),
        "source": ("", "drive / cover"), "name": ("", "axis, or 'top cover'"),
        "ok": ("0/1", "drive referenced + enabled + no fault; cover status answered"),
        "position": ("mm machine", "axis position (drives)"), "detail": ("JSON", "diagnostics / cover /status")}),
    "transfer_events": ("transfer", "test_byonoy_lid_remove.py",
                        "Free-form log lines of transfer runs (stops, operator notes).", {
        "run_id": ("", "transfer_runs.run_id"), "t": ("unix s", ""), "ts": ("local time", ""), "kind": ("", ""),
        "text": ("", "")}),
    "transfer_reads": ("transfer", "test_byonoy_lid_remove.py",
                       "Byonoy Absorbance 96 reads taken during a transfer run (ADDED 2026-11-04): the plate in the "
                       "reader with the reader lid on, read with byonoy.ByonoyAbsorbance96.read_absorbance.", {
        "run_id": ("", "transfer_runs.run_id"), "t": ("unix s", "read finished"), "ts": ("local time", ""),
        "step": ("", "transfer_steps.step that took the read"), "wavelength_nm": ("nm", "signal wavelength"),
        "temperature_c": ("deg C", "reader temperature reported with the result (may be null)"),
        "dur_s": ("s", "read duration"),
        "data": ("absorbance", "JSON 8x12 list, rows A-H x columns 1-12 as the reader returns them (not rotated)"),
        "mean": ("absorbance", "mean of the 96 wells"), "min": ("absorbance", ""), "max": ("absorbance", ""),
        "csv": ("path", "the same plate as CSV in the run folder")}),
    "cover_events": ("cover", "cover_gripper_test.py", "Free-form log lines of cover runs (stops, incidents).", {
        "run_id": ("", "cover_runs.run_id"), "t": ("unix s", ""), "ts": ("local time", ""), "kind": ("", ""),
        "text": ("", "")}),
    "xyq_runs": ("xyq", "xy_qlearn.py",
                 "X/Y motion-profile tuning runs (ADDED 2026-11-02): a bandit (Q-learning with gamma 0) over "
                 "velocity x acceleration x deceleration, random X/Y moves at ZP / ZG 0, accuracy from the encoder.", {
        "run_id": ("", "run number (xyq_moves / xyq_qtable / xyq_health / xyq_events.run_id)"),
        "stamp": ("", "run folder stamp, tests/scale_cal/data/<stamp>_xyqlearn/"), "script": ("", ""),
        "argv": ("", "command-line flags"), "settings": ("", "phase sizes, settle wait, UCB c, bins, all constants"),
        "seed": ("", "random seed (targets, sweep order)"), "v_grid": ("JSON mm/s", "velocities tried"),
        "acc_grid": ("JSON %", "acceleration overrides tried (% of the drive maximum)"),
        "dec_grid": ("JSON %", "deceleration overrides tried (% of the drive maximum) = the damping"),
        "envelope": ("JSON mm machine", "X / Y range targets are drawn from"),
        "reward": ("", "reward formula and weights"),
        "validate_actions": ("JSON", "actions in the validation phase (top K + baseline)"),
        "data_dir": ("", "run folder (blackbox.md, manifest.md, REPORT.md, plots/)"),
        "resumed_from": ("", "run_id whose moves seeded the Q-table (--resume), else NULL"),
        "t_start": ("unix s", ""), "ts_start": ("local time", ""), "t_end": ("unix s", ""), "ts_end": ("local time", ""),
        "stop_reason": ("", "'all phases done' or why it stopped"), "n_moves": ("count", "moves made"),
        "best_action": ("", "best action at the end (v/acc/dec)")}),
    "xyq_moves": ("xyq", "xy_qlearn.py",
                  "One row per X/Y move of a tuning run (ADDED 2026-11-02). Errors are actual - target from the drives' "
                  "encoders (XIST_A, ~0.029 mm steps): ret_* when the move call returned (flat-server motion recorder), "
                  "settled_* SETTLE_S later (recorder), read_* the gRPC read-back at that moment.", {
        "id": ("", ""), "run_id": ("", "xyq_runs.run_id"), "n": ("", "move number in the run (1..)"),
        "phase": ("", "sweep (every state x action once) / learn (UCB) / validate (top K + baseline) / reposition "
                      "(back to the envelope centre with the baseline profile, not learned)"),
        "policy": ("", "sweep / ucb / unvisited / validate / reposition"),
        "t": ("unix s", "move start"), "ts": ("local time", ""),
        "tag": ("", "motion-recorder tag xyq/<stamp>/n=<n>/<action>"),
        "state": ("", "<dist_bin>/<axis_class>"), "dist_bin": ("", "short / medium / long (xy_qlearn_agent.BINS)"),
        "axis_class": ("", "X / Y / diag: direction of the move (within 20 deg of an axis, else diag)"),
        "action": ("", "v<mm/s>/a<acc %>/d<dec %>"), "v_mm_s": ("mm/s", "commanded velocity, both axes"),
        "acc_pct": ("%", "acceleration override (MDI_ACC), both axes"),
        "dec_pct": ("%", "deceleration override (MDI_DEC), both axes"),
        "start_x": ("mm machine", "read back before the move"), "start_y": ("mm machine", ""),
        "target_x": ("mm machine", ""), "target_y": ("mm machine", ""), "dist_mm": ("mm", "straight-line length"),
        "duration_s": ("s", "GantryClient.move_to call (until both axes report target reached)"),
        "ret_dx": (_XY, "when the move returned"), "ret_dy": (_XY, ""),
        "settled_dx": (_XY, "last recorder sample SETTLE_S after the return"), "settled_dy": (_XY, ""),
        "read_dx": (_XY, "gRPC get_location after SETTLE_S"), "read_dy": (_XY, ""),
        "overshoot_x": ("mm", "moving axis: furthest past the target; axis that did not move: largest deviation"),
        "overshoot_y": ("mm", ""),
        "settle_x_s": ("s from move start", "after this the axis stays within SETTLE_MM of the target; NULL = never"),
        "settle_y_s": ("s from move start", ""),
        "reversals_x": ("count", "velocity sign changes after first getting within 0.05 mm (ringing)"),
        "reversals_y": ("count", ""), "fault": ("code", "largest drive fault code in the samples (0 = none)"),
        "n_samples": ("count", "recorder samples used (X + Y)"),
        "reward": ("", "-(worst settled error + w_ret x worst return error + w_os x worst overshoot + w_t x duration); "
                       "a failed / faulted move gets -PENALTY"),
        "q_before": ("", "the cell's mean reward before this move"),
        "score": ("", "UCB score the action was chosen with (learn phase)"),
        "error": ("", "exception text of a failed move")}),
    "tolq_pickups": ("tolq", "pickup_tol_qlearn.py",
                     "One row per pickup of the X/Y tolerance tuning (ADDED 2026-11-06): the action (tol_x, tol_y), "
                     "phase, timings, outcome and reward. The same pickup is also in pickup_attempts (same run_id, n).", {
        "run_id": ("", "pickup_runs key"), "n": ("", "pickup number"), "t": ("unix s", "recorded"), "ts": ("local time", ""),
        "phase": ("", "sweep / learn / validate"), "policy": ("", "planned / unvisited / ucb / validate"),
        "ucb_score": ("s", "UCB score of the chosen action"), "rack": ("", "tip rack 0/1"), "col": ("", "column 0-11"),
        "tol_x": ("mm", "X tolerance (landing and after descent)"), "tol_y": ("mm", "Y tolerance"),
        "action": ("", "x<tol_x>/y<tol_y>"), "target_x": ("mm machine", ""), "target_y": ("mm machine", ""),
        "transit_s": ("s", "fast move to the pre-point (not in the reward)"), "landing_s": ("s", "precise_xy at ZP 0"),
        "descent_s": ("s", "ZP down to the approach height"), "post_descent_s": ("s", "check + correction at depth"),
        "push_s": ("s", "short push"), "raise_s": ("s", "ZP back to 0"),
        "pickup_s": ("s", "landing .. raised = landing+descent+post_descent+push+raise"),
        "approach_tries": ("count", "precise_xy landings"), "approach_dx": ("mm", "final landing error X"),
        "approach_dy": ("mm", "final landing error Y"), "approach_ok": ("0/1", "accepted at ZP 0"),
        "post_descent_dx": ("mm", "X error after the descent (after any correction)"), "post_descent_dy": ("mm", ""),
        "corrected": ("0/1", "re-landed at depth"), "post_descent_ok": ("0/1", "accepted after the descent"),
        "deepest_zp": ("mm", "deepest ZP of the push"), "seated": ("0/1", "deepest_zp >= SEATED_ZP"),
        "camera_verdict": ("", "in-place check after the pickup"), "camera_channels": ("", "T/- per channel"),
        "outcome": ("", "seated / camera_empty / camera_partial_* / approach_not_accepted / ..."),
        "success": ("0/1", "pickup counted good (camera tips on all channels, else depth)"),
        "fail_penalty_s": ("s", "penalty used"), "reward": ("s", "-(pickup_s) - penalty if failed"),
        "detail": ("JSON", "push log")}),
    "tolq_qtable": ("tolq", "pickup_tol_qlearn.py", "Final Q-table of a tolerance tuning run (ADDED 2026-11-06).", {
        "run_id": ("", ""), "t": ("unix s", ""), "ts": ("local time", ""), "state": ("", "always 'pickup'"),
        "action": ("", ""), "tol_x": ("mm", ""), "tol_y": ("mm", ""), "n": ("count", "visits (sweep + learn)"),
        "mean": ("s", "mean reward (= Q)"), "sd": ("s", ""), "success_rate": ("0-1", ""),
        "mean_pickup_s": ("s", "")}),
    "xyq_qtable": ("xyq", "xy_qlearn.py",
                   "Snapshots of the Q-table (ADDED 2026-11-02): every cell's visits and mean reward after move after_n.", {
        "run_id": ("", ""), "after_n": ("", "move number"), "t": ("unix s", ""), "state": ("", ""), "action": ("", ""),
        "n": ("count", "visits"), "mean": ("", "mean reward (= Q)"), "sd": ("", "standard deviation of the rewards")}),
    "xyq_health": ("xyq", "xy_qlearn.py", "Drive health check every HEALTH_EVERY moves (ADDED 2026-11-02).", {
        "run_id": ("", ""), "n": ("", "move it precedes"), "t": ("unix s", ""), "ts": ("local time", ""),
        "name": ("", "axis"), "ok": ("0/1", "referenced + enabled + no fault"), "position": ("mm machine", ""),
        "detail": ("JSON", "gantry diagnostics incl. last fault buffer")}),
    "xyq_events": ("xyq", "xy_qlearn.py", "Free-form log lines of tuning runs (phases, incidents, stops).", {
        "run_id": ("", ""), "t": ("unix s", ""), "ts": ("local time", ""), "kind": ("", ""), "text": ("", "")}),
    "xyq_timelapse_frames": ("xyq", "xyq_timelapse.py",
                             "Camera time-lapse of an X/Y tuning run (ADDED 2026-11-02): one row per frame as it is "
                             "taken, a full-resolution (QXGA) raw JPEG every 5 s, the camera at SVGA between.", {
        "run_id": ("", "xyq_runs.run_id"), "idx": ("", "frame number (0..)"), "t": ("unix s", "when taken"),
        "ts": ("local time", ""), "path": ("path", "the JPEG in <run>/timelapse_frames/ (deleted once the video is "
                                                   "verified, see frames_deleted)"),
        "tag": ("", "tag of the move the robot was on (xyq/<stamp>/n=<move>/<action>)"),
        "video": ("path", "<run>/timelapse.mp4, filled in when the run ends (NULL = not verified)"),
        "frames_deleted": ("0/1", "1 = the JPEGs were deleted because the video holds every frame")}),
    "xy_approach_trials": ("xyq", "xy_approach_timed.py",
                           "Timed X/Y approaches to a tip position with ZP left up (ADDED 2026-11-02, user: go to "
                           "tips0 col0 X/Y with the proposed profile from wherever the head was put, micro-correct "
                           "if needed, log the time on target and the corrections). One row per approach.", {
        "trial_id": ("", ""), "t": ("unix s", "start of the approach"), "ts": ("local time", ""),
        "stamp": ("", "run folder stamp"), "target": ("", "e.g. tips0 col0"),
        "profile": ("", "v<mm/s>/a<acc %>/d<dec %> of the fast move to the pre-point"),
        "v_mm_s": ("mm/s", "fast-move speed"), "acc_pct": ("% of drive max", ""), "dec_pct": ("% of drive max", ""),
        "start_x": ("mm", "machine X where the head was put"), "start_y": ("mm", ""),
        "target_x": ("mm", "waypoint X"), "target_y": ("mm", ""),
        "dist_mm": ("mm", "larger-axis distance start -> target"),
        "pre_s": ("s", "fast move to the pre-point (PRE_MM short in X and Y), incl. settle"),
        "first_landing_s": ("s", "start -> first slow landing read back"),
        "on_target_s": ("s", "start -> first landing within XY_TOL on both axes (NULL = never)"),
        "total_s": ("s", "start -> precise_xy returned"),
        "corrections": ("", "micro-corrections = re-approaches after the first landing (tries - 1)"),
        "tries": ("", "slow landings incl. the 'best point again' one"),
        "first_dx": (_XY, "first landing"), "first_dy": (_XY, ""),
        "final_dx": (_XY, "final position"), "final_dy": (_XY, ""),
        "ok": ("0/1", "final within XY_ACCEPT"), "landings": ("JSON", "every landing (swap_tips_rack1.XY_LOG)"),
        "error": ("", "exception text, if any"), "data_dir": ("path", "run folder (blackbox.md, manifest.md)")}),
    "piploc_columns": ("transfer", "pipette_locations_test.py",
                       "Pipetting location / depth check on a deep-well plate (ADDED 2026-11-05): one row per column "
                       "visited with tips on, at the column's jogged X/Y and pipetting ZP (TB[deepP, col0/col11] "
                       "interpolated). No liquid is moved. The run's steps are in transfer_steps (part "
                       "'pipette_locations').", {
        "run_id": ("", "transfer_runs.run_id"), "plate": ("", "deep-well plate (deep0 / deep1)"),
        "col": ("", "column 0..11 (A1..A12)"), "target_x": ("mm machine", "column X (row A nozzle)"),
        "target_y": ("mm machine", "column Y"), "target_zp": ("mm machine", "pipetting depth commanded (waypoint + "
        "--zp-offset; larger = lower)"), "x": ("mm machine", "X read back at depth"), "y": ("mm machine", "Y at depth"),
        "zp": ("mm machine", "ZP at depth"), "dx": ("mm", "x - target_x"), "dy": ("mm", "y - target_y"),
        "dzp": ("mm", "zp - target_zp"), "xy_tries": ("count", "precise_xy landings before lowering"),
        "hold_s": ("s", "time held at depth"), "t_start": ("unix s", ""), "ts_start": ("local time", ""),
        "dur_s": ("s", "whole visit, ZP 0 to ZP 0"), "ok": ("0/1", "X/Y and ZP within tolerance at depth"),
        "error": ("", "why not ok"), "seat_zp": ("mm machine", "deepest ZP of this run's tip pickup push"),
        "tip_rack": ("", "tip rack the tips came from"), "tip_col": ("", "tip column"),
        "tag": ("", "motion-recorder tag")}),
    "autocal_runs": ("autocal", "tip_autocal.py",
                     "Force-sensing tip rack calibration runs (ADDED 2026-11-06): bare-head ZP probes at a few "
                     "columns, straight-line fit of the column centres.", {
        "run_id": ("", "key (autocal_probes / autocal_columns.run_id)"), "stamp": ("", "run folder stamp"),
        "script": ("", ""), "argv": ("", "command-line flags"), "rack": ("", "tip rack 0 / 1"),
        "cols": ("", "columns probed, in order"), "base_layout": ("", "log.db deck layout used as the first guess"),
        "settings": ("", "probe heights, speed, segment, contact torque, search step / resolution"),
        "data_dir": ("path", "run folder (blackbox.md, manifest.md, probes.csv, summary.json)"),
        "t_start": ("unix s", ""), "ts_start": ("local time", ""), "t_end": ("unix s", ""), "ts_end": ("local time", ""),
        "stop_reason": ("", "why the run ended"), "n_probes": ("count", "probes made"),
        "n_cols_done": ("count", "columns whose centre was found"),
        "pitch_mm": ("mm", "fitted column pitch (X per column)"),
        "y_slope_mm_per_col": ("mm per column", "fitted Y change per column (rack turned)"),
        "rim_slant_mm_per_col": ("mm per column", "fitted rim contact ZP change per column (rack tilted)"),
        "col0_x": ("mm machine", "fitted row A centre of col 0"), "col0_y": ("mm machine", ""),
        "col11_x": ("mm machine", "fitted row A centre of col 11"), "col11_y": ("mm machine", ""),
        "saved_layout": ("", "log.db deck layout written with --save (NULL: not saved)")}),
    "autocal_probes": ("autocal", "tip_autocal.py", "One row per bare-head ZP probe.", {
        "id": ("", "key"), "run_id": ("", "autocal_runs.run_id"), "n": ("", "probe number in the run"),
        "rack": ("", ""), "col": ("", "column being calibrated"),
        "axis": ("", "start (predicted centre) / look (search around it) / X / Y (edge search)"),
        "side": ("", "+1 / -1: which edge; 0 for start / look"), "offset_mm": ("mm", "commanded distance from the centre"),
        "cmd_x": ("mm machine", "commanded X"), "cmd_y": ("mm machine", "commanded Y"),
        "x": ("mm machine", "read-back X at the probe"), "y": ("mm machine", "read-back Y"),
        "free": ("bool", "1: reached the probe ZP with no torque rise (all nozzles inside tip openings)"),
        "contact_zp": ("mm machine", "ZP where the torque first reached the contact threshold (rim)"),
        "end_zp": ("mm machine", "deepest ZP of the probe"), "peak_nm": ("Nm", "peak ZP torque above the probe ZP"),
        "n_torque": ("count", "torque samples in the probe"), "t0": ("unix s", "slow descent start"),
        "t1": ("unix s", "slow descent end"), "ts": ("local time", "t0"), "tag": ("", "motion-recorder tag")}),
    "autocal_columns": ("autocal", "tip_autocal.py", "One row per calibrated column: free window and centre.", {
        "id": ("", "key"), "run_id": ("", "autocal_runs.run_id"), "rack": ("", ""), "col": ("", ""),
        "pred_x": ("mm machine", "predicted centre X (base layout / fit so far)"), "pred_y": ("mm machine", ""),
        "cx": ("mm machine", "measured centre X (midpoint of the X edges)"), "cy": ("mm machine", "same in Y"),
        "x_lo": ("mm machine", "X edge, - side"), "x_hi": ("mm machine", "X edge, + side"),
        "y_lo": ("mm machine", "Y edge, - side"), "y_hi": ("mm machine", "Y edge, + side"),
        "half_x": ("mm", "half the X window (measured at the start Y)"), "half_y": ("mm", "half the Y window"),
        "rim_zp": ("mm machine", "median rim contact ZP of the column's contact probes"),
        "probes": ("count", ""), "t": ("unix s", ""), "ts": ("local time", "")}),
    "drive_params": ("drive", "x_tune_check.py (from the flat server's start-up dump)",
                     "Drive tuning parameters in force during a run: the flat server reads them read-only at start-up "
                     "(festo_gantry/param_dump.py -> flat-server/data/drive_params/latest.json); the test copies "
                     "that dump here, one row per axis x parameter.", {
        "id": ("", "key"), "source": ("", "table of the run (xyq_runs)"), "run_id": ("", "that table's run_id"),
        "dump_t": ("unix s", "when the flat server read the parameters (its start-up)"),
        "dump_ts": ("local time", "dump_t"), "dump_file": ("", "the dump JSON"), "axis": ("", "X / Y / ZG / ZP"),
        "name": ("", "edcon pnu_map name (pcKpp, scKpv, scKiv, inertia, weight, ...)"), "pnu": ("", "PNU number"),
        "fas_id": ("", "FAS parameter id, e.g. P1.220"),
        "value": ("parameter unit", "numeric value (inertia kg m^2, weight kg, windows mm, limits m/s^2, jerk m/s^3)"),
        "value_text": ("", "value when not numeric"), "error": ("", "read error, if the read failed"),
        "t": ("unix s", "when the row was written"), "ts": ("local time", "")}),
    "v_pickup_attempts": ("pickup", "view", "pickup_attempts with the run's stamp and settings.", {}),
    "v_tipcheck_region": ("tipcheck", "view", "tipcheck_checks with the region-level features.", {}),
    "catalog_tables": ("catalog", "campaign_db.py / merge", "What each table is, its group and who writes it.", {}),
    "catalog_columns": ("catalog", "campaign_db.py / merge", "Unit and meaning of each column.", {}),
}


def deck_tips(waypoints, positions):
    """ADDED 2026-10-28: jogged tip rack waypoints (dicts as deck_tip_waypoints' columns) and the full extrapolated
    tip table (dicts as deck_tip_positions' columns; replaces that layout's rows)."""
    def fn(db):
        for w in waypoints:
            _insert(db, "deck_tip_waypoints", w)
        for p in positions:
            db.execute("DELETE FROM deck_tip_positions WHERE layout=? AND rack=? AND col=? AND row=?",
                       (p["layout"], p["rack"], p["col"], p["row"]))
            _insert(db, "deck_tip_positions", p)
    return _write(fn)


def write_catalog(db):
    db.executemany("INSERT OR REPLACE INTO catalog_tables VALUES (?, ?, ?, ?)",
                   [(t, g, w, d) for t, (g, w, d, _) in CATALOG.items()])
    db.executemany("INSERT OR REPLACE INTO catalog_columns VALUES (?, ?, ?, ?)",
                   [(t, c, u, d) for t, (_, _, _, cols) in CATALOG.items() for c, (u, d) in cols.items()])

_lock = threading.Lock()
RUN_ID = None
_catalog_written = False


def _ts(t):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) + f".{int(t % 1 * 1000):03d}"


def _connect():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    db = sqlite3.connect(DB, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    cols = {c[1] for c in db.execute("PRAGMA table_info(tipcheck_features)")}
    for c in ("dcands", "msobel", "fftb"):              # ADDED 2026-10-28: the 'masked' detector's features
        if c not in cols:
            db.execute(f"ALTER TABLE tipcheck_features ADD COLUMN {c} REAL")
    have = {c[1] for c in db.execute("PRAGMA table_info(pickup_attempts)")}
    for c, typ in (("method", "TEXT"), ("camera_verdict", "TEXT"), ("rim_catch", "INTEGER"), ("rim_catch_zp", "REAL"),
                   ("rim_catch_nm", "REAL"), ("outcome", "TEXT"), ("trial_s", "REAL"),   # ADDED 2026-10-29
                   ("approach_corrections", "INTEGER"), ("descent_corrections", "INTEGER"),
                   ("total_corrections", "INTEGER"), ("post_correction_dx", "REAL"), ("post_correction_dy", "REAL"),
                   ("rim_max_nm", "REAL"), ("rim_max_zp", "REAL"), ("rim_impulse_nms", "REAL"),     # ADDED 2026-11-08
                   ("seat_start_zp", "REAL"), ("rim_class", "TEXT"),
                   ("seat_start_rule", "TEXT")):                                              # ADDED 2026-11-09
        if c not in have:
            db.execute(f"ALTER TABLE pickup_attempts ADD COLUMN {c} {typ}")
    db.execute("CREATE TABLE IF NOT EXISTS pickup_health (run_id INTEGER, n INTEGER, t REAL, ts TEXT, source TEXT, "
               "name TEXT, ok INTEGER, position REAL, detail TEXT)")              # ADDED 2026-10-29
    if "carried" not in {c[1] for c in db.execute("PRAGMA table_info(cover_steps)")}:   # ADDED 2026-10-30
        db.execute("ALTER TABLE cover_steps ADD COLUMN carried INTEGER")
    db.execute("CREATE TABLE IF NOT EXISTS pickup_xy_moves (run_id INTEGER, n INTEGER, stage TEXT, try INTEGER, "
               "correction INTEGER, cmd_x REAL, cmd_y REAL, x REAL, y REAL, dx REAL, dy REAL, t REAL, note TEXT)")
    have = {c[1] for c in db.execute("PRAGMA table_info(pickup_ejects)")}
    for c, typ in (("max_blowout_mbar", "INTEGER"), ("eject_waggle_mm", "REAL"),   # ADDED 2026-10-28
                   ("reseat_zp", "REAL")):                                          # ADDED 2026-10-30
        if c not in have:
            db.execute(f"ALTER TABLE pickup_ejects ADD COLUMN {c} {typ}")
    global _catalog_written
    if not _catalog_written:                    # ADDED 2026-10-28: once per process
        with db:
            write_catalog(db)
        _catalog_written = True
    return db


def _write(fn):
    """Run fn(db) in one transaction; returns its value, or None after printing the failure."""
    try:
        with _lock:
            db = _connect()
            try:
                with db:
                    return fn(db)
            finally:
                db.close()
    except Exception as e:
        print(f"DB WRITE FAILED ({DB}): {type(e).__name__}: {e}", flush=True)
        return None


def _insert(db, table, row):
    cols = [c[1] for c in db.execute(f"PRAGMA table_info({table})")]
    known = {k: v for k, v in row.items() if k in cols}
    rest = {k: v for k, v in row.items() if k not in cols}
    # if "extra" in cols and rest:
    #     known["extra"] = json.dumps(rest, default=str)  # ORIGINAL (before 2026-11-09)
    if "extra" in cols and rest:                # CHANGED 2026-11-09: merged into an extra the row already has
        try:
            base_extra = json.loads(known["extra"]) if known.get("extra") else {}
        except (TypeError, ValueError):
            base_extra = {"extra": known.get("extra")}
        known["extra"] = json.dumps({**base_extra, **rest}, default=str)
    known = {k: (json.dumps(v, default=str) if isinstance(v, (list, dict, tuple)) else v) for k, v in known.items()}
    cur = db.execute(f"INSERT INTO {table} ({', '.join(known)}) VALUES ({', '.join('?' * len(known))})",
                     list(known.values()))
    return cur.lastrowid


def _num(v):
    """CSV-style values ('True', '', '0.12') -> SQLite values."""
    if v in ("", None):
        return None
    if v is True or v == "True":
        return 1
    if v is False or v == "False":
        return 0
    return v


def start_run(stamp, script, argv, settings, seed, plan, data_dir):
    global RUN_ID
    t = time.time()
    RUN_ID = _write(lambda db: _insert(db, "pickup_runs", dict(
        stamp=stamp, script=script, argv=argv, settings=settings, seed=seed, plan=plan, data_dir=data_dir,
        t_start=t, ts_start=_ts(t))))
    return RUN_ID


def _unittests_sync():
    """ADDED 2026-11-06 (user): at the end of a run, import new / changed run folders into sandbox/tests/unittests.db
    (one table per run + the guide; unittests_db.py). Never raises: a failure here must not affect the run."""
    try:
        import importlib.util
        from oslhs.config import LEGACY; here = os.path.join(LEGACY, "sandbox", "tests")  # (oslhs) optional legacy unittests.db
        spec = importlib.util.spec_from_file_location("unittests_db", os.path.join(here, "unittests_db.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        n = m.sync(verbose=False)
        print(f"[unittests.db] {n} run(s) imported", flush=True)
    except Exception as e:
        print(f"[unittests.db] not updated: {type(e).__name__}: {e}", flush=True)


def end_run(stop_reason, n_done, n_seated, best_streak):
    t = time.time()
    _write(lambda db: db.execute("UPDATE pickup_runs SET t_end=?, ts_end=?, stop_reason=?, n_done=?, n_seated=?, "
                                 "best_streak=? WHERE run_id=?",
                                 (t, _ts(t), stop_reason, n_done, n_seated, best_streak, RUN_ID)))
    _unittests_sync()                     # ADDED 2026-11-06: unittests.db


def pickup(row):
    t = time.time()
    r = {k: _num(v) for k, v in row.items()}
    r.update(run_id=RUN_ID, t=t, ts=_ts(t))
    r.pop("time", None)
    return _write(lambda db: _insert(db, "pickup_attempts", r))


def update_pickup(n, **fields):
    """ADDED 2026-11-09: fill fields of an attempt already written (camera verdict of a failed pickup, trial_s at
    the end of its eject verification)."""
    if not fields or RUN_ID is None:
        return
    fields = {k: _num(v) for k, v in fields.items()}
    _write(lambda db: db.execute(f"UPDATE pickup_attempts SET {', '.join(k + '=?' for k in fields)} "
                                 "WHERE run_id=? AND n=?", (*fields.values(), RUN_ID, n)))


def force(n, rack, col, seated, samples):
    _write(lambda db: db.executemany(
        "INSERT INTO pickup_force_samples VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(RUN_ID, n, rack, col, int(bool(seated)), s["phase"], s["t"], s["t_rel"], s["torque_nm"], s["pos_mm"],
          s["step"]) for s in samples]))


def eject(row):
    t = time.time()
    r = {k: _num(v) for k, v in row.items()}
    r.update(run_id=RUN_ID, t=t, ts=_ts(t))
    r.pop("time", None)
    return _write(lambda db: _insert(db, "pickup_ejects", r))


def set_eject_blocked(eject_id, blocked):
    if eject_id:
        _write(lambda db: db.execute("UPDATE pickup_ejects SET next_descent_blocked=? WHERE id=?", (str(blocked), eject_id)))


def _npy(a):
    import numpy as np
    buf = io.BytesIO()
    np.save(buf, np.asarray(a), allow_pickle=False)
    return buf.getvalue()


def load_array(blob):
    import numpy as np
    return np.load(io.BytesIO(blob), allow_pickle=False)


def tip_check(kind, res, n=None, rack=None, col=None, head=None, expected=None, measure=None, arrays=None,
              duration_s=None):
    """One camera check (camera_tipcheck result dict) with its features and arrays."""
    t = time.time()
    head = head or {}
    chans = "".join("T" if c["present"] else "-" for c in res.get("channels", []))
    saved = res.get("saved")
    raw = saved[:-4] + "_raw.jpg" if saved else None
    m = measure or res.get("measure")
    arrays = arrays if arrays is not None else res.get("arrays")
    slim = {k: v for k, v in res.items() if k not in ("measure", "arrays", "saved")}

    def fn(db):
        cid = _insert(db, "tipcheck_checks", dict(
            run_id=RUN_ID, n=n, t=t, ts=_ts(t), kind=kind, label=res.get("label"), rack=rack, col=col,
            head_x=head.get("X"), head_y=head.get("Y"), head_zp=head.get("ZP"), scale=res.get("scale"),
            roi=res.get("roi"), roi_px=list(m["roi_px"]) if m else None, verdict=res.get("verdict"),
            present=_num(res.get("present")), confidence=res.get("confidence"), score=res.get("score"),
            channels=chans, stuck=res.get("stuck"), expected=expected, calibrated=_num(res.get("calibrated")),
            duration_s=duration_s, annotated_path=saved, raw_path=raw, result=slim))
        if m:
            scopes = [("region", m["features"], res)]
            scopes += [(f"ch{i + 1}", f, res["channels"][i] if i < len(res.get("channels", [])) else {})
                       for i, f in enumerate(m.get("channel_features", []))]
            db.executemany("INSERT INTO tipcheck_features (check_id, scope, fft, cands, sobel, lines, present, confidence, "
                           "score, dcands, msobel, fftb) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           [(cid, s, f.get("fft"), f.get("cands"), f.get("sobel"), f.get("lines"), _num(d.get("present")),
                             d.get("confidence"), d.get("score"), f.get("dcands"), f.get("msobel"), f.get("fftb"))
                            for s, f, d in scopes])
        if arrays:
            db.executemany("INSERT INTO tipcheck_arrays VALUES (?, ?, ?, ?, ?)",
                           [(cid, k, str(v.dtype), json.dumps(list(v.shape)), _npy(v)) for k, v in arrays.items()])
        return cid
    return _write(fn)


def timelapse(path, fps, interval_s, n_frames, size, t_start, t_end, frames_deleted, frames):
    def fn(db):
        db.executemany("INSERT INTO pickup_timelapse_frames VALUES (?, ?, ?, ?, ?, ?)",
                       [(RUN_ID, i, t, w, h, tag) for i, (t, w, h, tag) in enumerate(frames)])
        return _insert(db, "pickup_timelapse", dict(run_id=RUN_ID, path=path, fps=fps, interval_s=interval_s,
                                             n_frames=n_frames, width=size[0], height=size[1], t_start=t_start,
                                             t_end=t_end, frames_deleted=int(frames_deleted)))
    return _write(fn)


def sobel_sweep(values, summary):
    """ADDED 2026-10-28 (tests/sobel_sweep.py): per-frame feature values and per-setting separation of a sweep of
    the Sobel near-vertical parameters. values / summary: tuples in the tables' column order."""
    def fn(db):
        db.executemany("INSERT INTO tipcheck_sobel_sweep VALUES (?, ?, ?, ?, ?, ?, ?, ?)", values)
        db.executemany("INSERT INTO tipcheck_sobel_sweep_summary VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", summary)
    return _write(fn)


def health(n, rows):
    """ADDED 2026-10-29: health check rows (source, name, ok, position, detail dict) before trial n."""
    t = time.time()
    _write(lambda db: db.executemany("INSERT INTO pickup_health VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                     [(RUN_ID, n, t, _ts(t), s, nm, int(bool(ok)), p, json.dumps(d, default=str))
                                      for s, nm, ok, p, d in rows]))


def xy_moves(n, stage, moves, all_corrections=False):
    """ADDED 2026-10-29: X/Y landing moves of pickup n (swap_tips_rack1.XY_LOG dicts) at stage approach /
    post_descent. At the approach every move after the first landing is a correction; all_corrections=True (after
    the descent) marks every move as one. A dict with try 0 is a read-back without a move."""
    _write(lambda db: db.executemany(
        "INSERT INTO pickup_xy_moves VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(RUN_ID, n, stage, m["try"], int(m["try"] > 0 and (all_corrections or m["try"] > 1)), m["cmd_x"], m["cmd_y"],
          m["x"], m["y"], m["dx"], m["dy"], m.get("t"), m.get("note")) for m in moves]))


# ---------------------------------------------------------------- cover gripper test (ADDED 2026-10-30)
COVER_RUN_ID = None


def cover_start_run(stamp, script, argv, settings, plan, start_state, data_dir):
    global COVER_RUN_ID
    t = time.time()
    COVER_RUN_ID = _write(lambda db: _insert(db, "cover_runs", dict(
        stamp=stamp, script=script, argv=argv, settings=settings, plan=plan, start_state=start_state,
        data_dir=data_dir, t_start=t, ts_start=_ts(t))))
    return COVER_RUN_ID


def cover_end_run(stop_reason, n_actions, n_ok, end_state):
    t = time.time()
    _write(lambda db: db.execute("UPDATE cover_runs SET t_end=?, ts_end=?, stop_reason=?, n_actions=?, n_ok=?, "
                                 "end_state=? WHERE run_id=?",
                                 (t, _ts(t), stop_reason, n_actions, n_ok, json.dumps(end_state), COVER_RUN_ID)))
    _unittests_sync()                     # ADDED 2026-11-06: unittests.db


def cover_step(row):
    r = dict(row, run_id=COVER_RUN_ID)
    if r.get("t_start"):
        r["ts_start"] = _ts(r["t_start"])
    return _write(lambda db: _insert(db, "cover_steps", r))


def cover_health(n, rows):
    t = time.time()
    _write(lambda db: db.executemany("INSERT INTO cover_health VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                     [(COVER_RUN_ID, n, t, _ts(t), s, nm, int(bool(ok)), p, json.dumps(d, default=str))
                                      for s, nm, ok, p, d in rows]))


def cover_timelapse_frame(idx, t, path, tag):
    _write(lambda db: db.execute("INSERT INTO cover_timelapse_frames VALUES (?, ?, ?, ?, ?, ?)",
                                 (COVER_RUN_ID, idx, t, _ts(t), path, tag)))


def cover_event(kind, text):
    t = time.time()
    _write(lambda db: db.execute("INSERT INTO cover_events VALUES (?, ?, ?, ?, ?)",
                                 (COVER_RUN_ID, t, _ts(t), kind, text)))


# ---------------------------------------------------------------- plate transfer walkthrough (ADDED 2026-11-03)
TRANSFER_RUN_ID = None


def transfer_start_run(stamp, script, part, argv, settings, plan, data_dir):
    global TRANSFER_RUN_ID
    t = time.time()
    TRANSFER_RUN_ID = _write(lambda db: _insert(db, "transfer_runs", dict(
        stamp=stamp, script=script, part=part, argv=argv, settings=settings, plan=plan, data_dir=data_dir,
        t_start=t, ts_start=_ts(t))))
    return TRANSFER_RUN_ID


def transfer_end_run(stop_reason, n_steps, n_ok, last_step):
    t = time.time()
    _write(lambda db: db.execute("UPDATE transfer_runs SET t_end=?, ts_end=?, stop_reason=?, n_steps=?, n_ok=?, "
                                 "last_step=? WHERE run_id=?",
                                 (t, _ts(t), stop_reason, n_steps, n_ok, last_step, TRANSFER_RUN_ID)))
    _unittests_sync()                     # ADDED 2026-11-06: unittests.db


def transfer_step(row):
    r = dict(row, run_id=TRANSFER_RUN_ID)
    if r.get("t_start"):
        r["ts_start"] = _ts(r["t_start"])
    return _write(lambda db: _insert(db, "transfer_steps", r))


def transfer_health(rows):
    t = time.time()
    _write(lambda db: db.executemany("INSERT INTO transfer_health VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                     [(TRANSFER_RUN_ID, t, _ts(t), s, nm, int(bool(ok)), p, json.dumps(d, default=str))
                                      for s, nm, ok, p, d in rows]))


def transfer_read(step, wavelength, temperature, dur_s, data, csv_path):
    """ADDED 2026-11-04: one Byonoy plate read of a transfer run."""
    import json as _json
    flat = [v for row in data for v in row]
    t = time.time()
    _write(lambda db: db.execute("INSERT INTO transfer_reads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                 (TRANSFER_RUN_ID, t, _ts(t), step, wavelength, temperature, dur_s, _json.dumps(data),
                                  sum(flat) / len(flat), min(flat), max(flat), csv_path)))


def transfer_event(kind, text):
    t = time.time()
    _write(lambda db: db.execute("INSERT INTO transfer_events VALUES (?, ?, ?, ?, ?)",
                                 (TRANSFER_RUN_ID, t, _ts(t), kind, text)))


def piploc_column(row):
    """ADDED 2026-11-05: one column visit of pipette_locations_test.py."""
    r = dict(row, run_id=TRANSFER_RUN_ID)
    if r.get("t_start"):
        r["ts_start"] = _ts(r["t_start"])
    return _write(lambda db: _insert(db, "piploc_columns", r))


def event(kind, text):
    t = time.time()
    _write(lambda db: db.execute("INSERT INTO pickup_events VALUES (?, ?, ?, ?, ?)", (RUN_ID, t, _ts(t), kind, text)))


# ---------------------------------------------------------------- X/Y motion-profile tuning (ADDED 2026-11-02)
XYQ_RUN_ID = None


def xyq_start_run(**row):
    global XYQ_RUN_ID
    t = time.time()
    XYQ_RUN_ID = _write(lambda db: _insert(db, "xyq_runs", dict(row, t_start=t, ts_start=_ts(t))))
    return XYQ_RUN_ID


def xyq_update_run(**cols):
    if cols.get("t_end"):
        cols["ts_end"] = _ts(cols["t_end"])
    cols = {k: (json.dumps(v) if isinstance(v, (list, dict, tuple)) else v) for k, v in cols.items()}
    _write(lambda db: db.execute(f"UPDATE xyq_runs SET {', '.join(k + '=?' for k in cols)} WHERE run_id=?",
                                 list(cols.values()) + [XYQ_RUN_ID]))


def xyq_move(row):
    r = dict(row, run_id=XYQ_RUN_ID)
    if r.get("t"):
        r["ts"] = _ts(r["t"])
    return _write(lambda db: _insert(db, "xyq_moves", r))


def xyq_set_move(move_id, cols):
    """Fill in a move's recorder metrics and reward (they are computed one move later, see xy_qlearn.py)."""
    if move_id is None:
        return
    _write(lambda db: db.execute(f"UPDATE xyq_moves SET {', '.join(k + '=?' for k in cols)} WHERE id=?",
                                 list(cols.values()) + [move_id]))


def xyq_qsnapshot(after_n, rows):
    """rows: (state, action, n, mean, sd)."""
    t = time.time()
    _write(lambda db: db.executemany("INSERT INTO xyq_qtable VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                     [(XYQ_RUN_ID, after_n, t, *r) for r in rows]))


def xyq_health(n, rows):
    """rows: (axis, ok, position, detail dict)."""
    t = time.time()
    _write(lambda db: db.executemany("INSERT INTO xyq_health VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                     [(XYQ_RUN_ID, n, t, _ts(t), nm, int(bool(ok)), p, json.dumps(d, default=str))
                                      for nm, ok, p, d in rows]))


def xyq_event(kind, text):
    t = time.time()
    _write(lambda db: db.execute("INSERT INTO xyq_events VALUES (?, ?, ?, ?, ?)", (XYQ_RUN_ID, t, _ts(t), kind, text)))


AUTOCAL_RUN_ID = None   # ADDED 2026-11-06: tip_autocal.py


def autocal_start_run(stamp, script, argv, rack, cols, base_layout, settings, data_dir):
    global AUTOCAL_RUN_ID
    t = time.time()
    AUTOCAL_RUN_ID = _write(lambda db: _insert(db, "autocal_runs", dict(
        stamp=stamp, script=script, argv=argv, rack=rack, cols=" ".join(map(str, cols)), base_layout=base_layout,
        settings=settings, data_dir=data_dir, t_start=t, ts_start=_ts(t))))
    return AUTOCAL_RUN_ID


def autocal_probe(row):
    r = dict(row, run_id=AUTOCAL_RUN_ID)
    if r.get("t0"):
        r["ts"] = _ts(r["t0"])
    return _write(lambda db: _insert(db, "autocal_probes", r))


def autocal_column(row):
    t = time.time()
    return _write(lambda db: _insert(db, "autocal_columns", dict(row, run_id=AUTOCAL_RUN_ID, t=t, ts=_ts(t))))


def drive_params(source, run_id, dump, dump_file):
    """ADDED 2026-11-08: store a flat-server parameter dump (param_dump.py JSON) with the run that used it."""
    t = time.time()
    rows = []
    for axis, a in (dump.get("axes") or {}).items():
        for name, p in (a.get("params") or {}).items():
            v = p.get("value")
            num = float(v) if isinstance(v, (int, float, bool)) else None
            rows.append(dict(source=source, run_id=run_id, dump_t=dump.get("t"), dump_ts=dump.get("ts"),
                             dump_file=dump_file, axis=axis, name=name, pnu=p.get("pnu"), fas_id=p.get("id"),
                             value=num, value_text=None if num is not None or v is None else str(v),
                             error=p.get("error"), t=t, ts=_ts(t)))

    def w(db):
        for r in rows:
            _insert(db, "drive_params", r)
    _write(w)


def autocal_end_run(stop_reason, n_probes, n_cols_done, fit=None, saved_layout=None):
    t = time.time()
    f = fit or {}
    _write(lambda db: db.execute(
        "UPDATE autocal_runs SET t_end=?, ts_end=?, stop_reason=?, n_probes=?, n_cols_done=?, pitch_mm=?, "
        "y_slope_mm_per_col=?, rim_slant_mm_per_col=?, col0_x=?, col0_y=?, col11_x=?, col11_y=?, saved_layout=? "
        "WHERE run_id=?", (t, _ts(t), stop_reason, n_probes, n_cols_done, f.get("pitch"), f.get("y_slope"),
                           f.get("rim_slant"), *(f.get("col0") or (None, None)), *(f.get("col11") or (None, None)),
                           saved_layout, AUTOCAL_RUN_ID)))
    _unittests_sync()
