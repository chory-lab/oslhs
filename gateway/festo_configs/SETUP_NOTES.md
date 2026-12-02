# Festo standalone flat-server: setup log (Duke rig, simulated)

Running log, newest at the bottom. Times are local (rig PC).

Constraints in force: sim IPs only (127.0.10.N, never 192.168.0.x); no edits to tracked files in
`liquid-handling-standalone`; log.db read-only; no commits.

## 2026-12-01 20:30 – survey (read-only)

- Server: `C:\Users\ChoryLab\liquid-handling-standalone\flat-server`, branch feature/standalone-config @ 418454b.
  `main.py`: `ApplicationServer(source=..., port=..., logging_enabled=...)`; `__main__` uses defaults only
  (CONFIG=duke -> `flat-server/duke-config.json`, which 418454b deleted; port 50051 fixed in `__main__`).
  So we start it from our own launcher with `source=<our json>` and `port=50061`.
- Libraries: festo-dev-applied-motion 7e91be8, festo-dev-fluid-control 86dc394, festo-dev-gripper 8ad5dfb
  (all feature/standalone-config), festo-dev-configurator 003ff2f (main).
- Schema reference: `festo-dev-configurator/src/configurator/data/superset-config.json` (spec_version 4.0;
  components gantry_2 / gripper_1 / pipettor_1 are the Duke-shaped ones; the flat-server cross-repo test
  uses exactly those three renamed to gantry / gripper / pipettor).
- Validators read: `applied_motion/configurator_adapter.py`, `gantry_factory.py`,
  `fluid_control/configurator_adapter.py`, `fluid_control/fluid_control.py`, `gripper/bootstrap.py`, `gripper/gripper.py`.
- log.db `timing_model` read with `sqlite3.connect('file:log.db?mode=ro', uri=True)` (16 rows, two models).
- rigsim: `src/rigsim/vaem.py` (`Vaem`) and `pgva.py` (`Pgva`) exist, but `profiles.extra_devices` imports
  `PgvaDevice` / `VaemDevice` (names that do not exist), so `Rig()` currently serves only the 4 drives + CPX-E.
  Workaround (no rigsim edit): our launcher adds `Vaem("VAEM")` at 127.0.10.27 and `Pgva("PGVA")` at 127.0.10.23
  itself, served with `rigsim.unit_id.serve` on the same trace.

## 2026-12-01 20:36 – files created

- `C:\Users\ChoryLab\oslhs\gateway\festo_configs\` (directory, new)
- `SETUP_NOTES.md` (this file)

## 2026-12-01 20:37 – venv for flat-server

- Ran `uv sync` in `liquid-handling-standalone/flat-server` (uv 0.9.26). Created `flat-server/.venv` (gitignored),
  Python 3.14.2 (from `.python-version`). Installed: festo-dev-application-services 0.3.0 (editable, sibling dir),
  festo-dev-applied-motion 0.9.0, festo-dev-configurator 0.4.0, festo-dev-fluid-control 0.5.0,
  festo-dev-gripper 0.5.0 (all built from the local checkouts), festo-edcon 1.0.3, pymodbus 3.11.3,
  festo-vaem 0.3.0, festo-pgva 0.2.1, festo-cpx-io 0.11.2, grpcio 1.80.0, protobuf 6.33.6, jsonschema 4.26.0.
- Side effect: `uv sync` rewrote the tracked `flat-server/uv.lock` (+328/-5: their committed lock is stale,
  e.g. applied-motion 0.8.0 -> 0.9.0, configurator 0.3.0 -> 0.4.0, jsonschema/attrs/referencing missing).
  **Reverted** with `git checkout -- uv.lock` (diff saved in my scratchpad as uvlock.diff). The venv keeps the
  newer, checkout-matching packages. From here on only `.venv/Scripts/python.exe` / `uv run --no-sync` is used
  so the lock is not touched again. Finding for Festo: their uv.lock does not match their own sibling checkouts.

## 2026-12-01 20:38 – files created (configs and launchers)

All in `C:\Users\ChoryLab\oslhs\gateway\festo_configs\`:

- `make_duke_config.py`: builds both configs; reads log.db `timing_model` read-only (`file:...?mode=ro`).
  `python make_duke_config.py` writes, `--check` verifies they are current.
- `duke-config.json`: real IPs (192.168.0.x). The sim launcher refuses any config containing `192.168.`.
- `duke-config.sim.json`: identical except 192.168.0.N -> 127.0.10.N (the generator aborts if any 192.168 is left).
- `serve_duke_sim.py`: rigsim `Rig` (4 drives + CPX-E) plus VAEM / PGVA added by the script (workaround above).
  Run from `oslhs/rigsim`: `uv run --no-sync python ..\gateway\festo_configs\serve_duke_sim.py --trace <file> --stop-file <file>`.
- `run_flat_server_sim.py`: imports their unmodified `main.py` and calls
  `ApplicationServer(source=<sim json>, port=50061, logging_enabled=False)`. Guards: socket connect limited to
  loopback (a non-127 connect raises), `GRIPPER_CPX_IP` removed from the environment (the gripper bootstrap prefers
  it over the config), config text containing `192.168.` refused. Own log at `<run>/flat_server.log` (their
  default log dir `C:/Users/stefa/festo_logs` is not used).
- `runs/2026-12-01_sim1/`: trace.sqlite, sim.out, server.out, flat_server.log of the first start.

## Config values and sources

Schema: root `spec_version` "4.0" (checked by all three adapters), each component `component_spec_version` "3.0";
components under `component_config.components`, named `gantry`, `gripper`, `pipettor` (main.py selects these
names and maps them to types via `legacy_component_types`). Shape copied from configurator `superset-config.json`
(gantry_2 / gripper_1 / pipettor_1), keeping what the builders read plus descriptive keys.

| path | value | source |
|---|---|---|
| gantry.backend | "modbus" | CMMT-ST over Modbus (edcon); superset gantry_2 |
| gantry.axes.{X,Y,ZG,ZP}.ip | 192.168.0.100 / .101 / .102 / .103 | Duke rig facts; old duke-config (418454b^); rigsim profiles.IPS |
| gantry.axes.*.name | X, Y, ZG, ZP | required per Modbus axis (`_validate_modbus_axes`) |
| gantry.axes.*.min/max_position | not set (+-inf; the drives' PNU 834/835 limits apply, minus a 1 mm margin the library adds) | no Duke value booked |
| gantry.concurrent_axes | ["X","Y"] | old duke-config, superset gantry_2 |
| gantry.axis_order | ["ZP","ZG","X","Y"] | my choice (homing order, Z first). Only used if referencing runs; main.py forces run_referencing=False |
| gripper.control_signal_module | {"e8do":"CpxE8Do"} | Duke facts / old duke-config |
| gripper.control_signal_channels | grip 1, release 0 | Duke facts / old duke-config / rigsim cpx.Gripper defaults |
| gripper.sensor | absent | Duke has no end-of-stroke sensor (optional in the validator) |
| gripper.control_modules.controller.ip | 192.168.0.41 | Duke facts (superset has 192.168.0.2) |
| ...controller.control_module / modules | CpxE; [CpxEEp, CpxE16Di, CpxE8Do, CpxE4Iol] | Duke facts / old duke-config |
| gripper.mount_gantry / mount_axis | gantry / ZG | descriptive only (not read by the gripper builder) |
| pipettor.fluid-channel-count, channels | 8 | 8-channel head |
| pipettor.mount_axis.name | ZP | Duke facts; main.py resolves it against gantry.axes |
| pipettor.axes_disable_for_pickup | ["X","Y"] | old stack disables X,Y during pickup |
| pipettor.mount_gantry.name | "gantry" | must name our gantry component (superset says gantry_2) |
| pressure_generator.name / uuid | "pgva" / 1 | name must contain "pgva"; uuid -> PGVATCPConfig.unit_id; old stack used 1 |
| pressure_generator.interface | tcp/ip 192.168.0.23:502 | Duke facts |
| valve.name | "vaem" | must contain "vaem" |
| valve.uuid | 0 | old stack value, kept for the record; NOT read (VAEM unit id hard-coded to 1, see below) |
| valve.interface | tcp/ip 192.168.0.27:502 | Duke facts |
| valve.active_valve_terminals | [1..8] | new stack passes channels 1-8 straight to VAEM valve_id; all deselected at init |
| valve.valve_type.all.type.error-handling | true | superset pipettor_1; the VAEM's error handling is switched ON at init |
| calibration.water.aspirate | pressure -20, 8 channels | log.db timing_model "aspirate 2026-11-19 adjusted" |
| calibration.water.dispense | pressure 100, 8 channels | log.db timing_model "dispense 2026-05-25 round 3 (production, +100 mbar)" |

### Timing-coefficient mapping

Festo (`fluid_control.TimingModel.opening_time_for`):
`t_ms = int( (fc.channel_index_coeff * n + fc.flow_offset) * V + (vo.channel_index_coeff * n + vo.volume_offset) )`
with `n = len(active_valve_terminals)` = 8 always (not the number of channels in the command).

Ours (log.db timing_model): `t_ms = slope_ms_per_ul * V + intercept_ms`, fitted at n_open = 8.

Per channel c: `flow_coefficients[c] = {channel_index_coeff: 0, flow_offset: slope}`,
`volume_offset_coefficients[c] = {channel_index_coeff: 0, volume_offset: intercept}`,
`parameters.pressure = pressure_mbar` (int: -20 / 100). Exact at n = 8.

Channel numbering: timing_model.channel is already the VAEM valve number (catalog: "1 = VAEM valve 1 = plate row
H"). The new stack uses the command's channel key as both the calibration key and the VAEM valve_id, so key c =
timing_model.channel c, no remap. A client that speaks PLR channels (0 = row A) must send `8 - plr_channel`, the
conversion the old stack does internally.

Differences: Festo truncates with `int()`; negative times are not guarded (their own TODO); valid volume ranges
(dispense 20-100 uL, aspirate 20-200 uL) cannot be expressed in the config.

## 2026-12-01 20:40 – first start against the simulator: SUCCESS

- 20:40:09 sim started (`serve_duke_sim.py`): X .100, Y .101, ZG .102, ZP .103, CPX-E .41, VAEM .27, PGVA .23 on
  127.0.10.N:502.
- 20:40:20 server started: `.venv\Scripts\python.exe run_flat_server_sim.py --config duke-config.sim.json
  --port 50061 --log runs/2026-12-01_sim1 --hold 5` (exit 0).
- Preflight (gantry, gripper, pipettor validators): passed. Builders: gantry (4 EdconAxis), gripper (CpxE with 4
  modules, sensor=False), pipettor (PGVA + VAEM, 8 channels, liquid class 'water'): all built.
  "STARTUP OK in 10.41 s", "Application server started on port 50061". No WARNING/ERROR lines; the sim guard never
  fired. After 5 s `app.close()`: PGVA set to 0 mbar, VAEM / CPX connections closed, all 4 power stages off.
- Trace frames, startup / 5 s idle / close: X 1266 / 870 / 22, Y 1010 / 866 / 30, ZG 768 / 866 / 34,
  ZP 522 / 866 / 40 (edcon cyclic telegram, about 87 frames/s per drive: fc 3 + fc 16, plus 24 fc 6 and 2 fc 43
  per drive); VAEM 23 / 0 / 16 (all fc 23); PGVA 4 / 0 / 9; CPX-E 0 frames (connect and disconnect only).
- What a live start writes: per drive fault-acknowledge pulses, `activate_software_limit_switch`, POWER STAGE
  ENABLED on all four axes; PNU reads 834, 835, 11212, 11213, 11724, 11725. VAEM: operating mode 0, control word
  clear-error (8 -> 0), error handling activated, 8 valves deselected, status read. PGVA: identification reads
  only. CPX-E: nothing. No motion, no referencing, no valve opening, no gripper output. On close: power stages
  OFF on all four axes (ZP / ZG included), PGVA setpoint 0.
- Unit ids seen by the sim: VAEM 1, PGVA 1.
- 20:41 sim stopped via stop file. `git status` of liquid-handling-standalone: clean.

## VAEM unit id

- Old stack (liquid-handling-application-service/flat-server/main.py:84): VAEM `uuid: 0` -> unit id 0; PGVA 1.
- New stack: `fluid_control/fluid_control.py:436` constructs `VAEMTCPConfig(..., unit_id=1, ...)`, hard-coded; the
  config's `valve.uuid` is ignored. (festo-vaem's own default is also 1.) PGVA uses `pressure_generator.uuid` (1).
- rigsim accepts both 0 and 1, so the sim cannot tell whether the real VAEM at .27 answers unit id 1. Open item:
  a read-only check against the real VAEM (one status read with unit id 1) before any live run. Not done here.

## Blockers and limits

- No blocker to startup against the sim.
- rigsim `extra_devices` does not serve VAEM / PGVA (class names PgvaDevice / VaemDevice do not exist); worked
  around in `serve_duke_sim.py`, rigsim not edited.
- Their `uv.lock` is stale relative to the sibling checkouts (see the venv section).
- `main.py __main__` cannot take a config path or port (CONFIG=duke -> deleted duke-config.json, port 50051); our
  launcher passes `source=` / `port=` to `ApplicationServer` instead.

## Duke behaviours the schema cannot express

- Pickup: stall detection is constants in `fluid_control/capabilities.py` (`_PICKUP_STALL_DELTA_MM = 0.5`,
  `_PICKUP_STALL_CONSECUTIVE = 2`, jog-until-stall), not config. Our precise X/Y landing, torque-based checks,
  depth limits and camera checks have no place in the config.
- Eject: 3 cycles of +449 / -449 mbar with `trigger_actuation_valve(10)` then 1000 / 2000 ms, hard-coded.
- Gripper: fixed pulse (150 ms wait, outputs on for 1 s, then both reset); no timing fields; no "hold".
  The old Festo gripper also pulses, but additionally writes all 8 DO to False at init; the new one does not.
- Valve timing: one linear model per channel and process; no volume range, no n_open other than all 8, no
  pressure-dependent model; one pressure per liquid class and process.
- Axis software limits beyond the drives' own: only optional `min_position` / `max_position`; deck-safe Z heights,
  per-axis velocities and accelerations are not in the schema.
- Shutdown: `close()` turns off the power stage on ZP and ZG as well; whether the Z axes hold their position
  without power (brake) must be checked before a live run.

## 2026-12-01 – `run_referencing: false` on every axis (startup homing)

- applied-motion's `gantry_factory` reads `run_referencing` per axis with default **True**, and `EdconAxis.__init__`
  then calls `home()`. Festo's flat server passes the option explicitly (no homing at our first sim start above), but
  `festo-dev-application-gateway` builds `Gantry(config=cfg, name=...)` without it, so all four axes would home as
  soon as the gateway starts.
- Fix: `make_duke_config.py` writes `"run_referencing": false` on every axis; both config files regenerated.
- Proof (simulator, uv): `rigsim/scripts/check_gantry_startup_homing.py` builds the gantry the gateway's way.
  Without the keys: one `homing_start` on each of X, Y, ZG, ZP. With them: none.

## 2026-12-01 – `axes_disable_for_pickup: []`

- fluid-control turns the power stages of the listed axes off for the pickup push (and during eject), so the head can
  move freely; Festo's original pipettor (2025) did the same with X and Y.
- We tested that on the rig on 2026-11-11 (old server, `PICKUP_XY_FREE_PUSH = True`): the unpowered head skated
  +3.1 mm X / +1.9 mm Y. Since then the old server keeps X/Y powered (`PICKUP_XY_FREE_PUSH = False`,
  `festo-pipettor/src/pipettor/pipettor.py:595-597`). That is a measured change of ours, so the config keeps it: empty list.
