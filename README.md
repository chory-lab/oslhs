# oslhs

Demo scripts and rig tooling for an 8-channel Festo pipetting robot (gantry X / Y, pipettor Z "ZP", gripper Z "ZG").
The demos drive the robot through Festo's application gateway (`festo-dev-application-gateway`) and its device
libraries (`festo-dev-applied-motion`, `-fluid-control`, `-gripper`, `-configurator`). Everything is declared in uv,
and every machine-specific value lives in one configuration folder per machine.

# Quick start — mobile app robot control

**Requirements:** Git, uv, access to the Festo dependency repositories, and a configured Festo robot (or use the simulator below).

No shakers, plate reader, enclosure-cover accessory, pumps, scale or camera are required.

### 1. Install

In PowerShell:

```powershell
git clone https://github.com/chory-lab/oslhs
cd oslhs
$env:GIT_LFS_SKIP_SMUDGE = "1"
uv sync --extra gateway --extra webserver
```

The `GIT_LFS_SKIP_SMUDGE` setting prevents installation failures caused by missing documentation assets in the Festo PGVA repository.

### 2. Configure your robot

Create a copy of the example robot configuration:

```powershell
Copy-Item -Path examples/duke -Destination my-rig -Recurse
```

Open the hardware configuration:

```powershell
notepad my-rig/festo-config.json
```

Configure your robot's device IP addresses and axis limits. Save and close the file.

Open the rig configuration:

```powershell
notepad my-rig/rig.toml
```

Configure the gateway address and set `lock_shakers = false` under the existing `[autocal]` section if your machine has no shakers. Save and close the file.

Do not use the Duke machine's measured tool offsets or deck waypoints for physical moves. Configure these values for your own robot.

### 3. Start the robot gateway

In the same PowerShell terminal, from the `oslhs` directory:

```powershell
$env:GIT_LFS_SKIP_SMUDGE = "1"
uv run --extra gateway --extra webserver application-server --config my-rig/festo-config.json --gantry-name gantry --pipettor-name pipettor --gripper-name gripper --port 50051
```

Leave this terminal running.

### 4. Start the mobile app

Open a second PowerShell terminal and navigate to the cloned `oslhs` directory.

```powershell
$env:GIT_LFS_SKIP_SMUDGE = "1"
uv run --extra gateway --extra webserver oslhs-jog --rig my-rig/rig.toml
```

Open the URL printed in the terminal on your phone. Your phone and computer must be on the same network.

Alternatively, to find your computer's IP address, run:

```powershell
ipconfig
```

Locate the IPv4 address of your active network adapter and navigate to `http://<computer-ip-address>:8420` on your phone.

If the interface is inaccessible, check that your computer's firewall allows inbound connections on TCP port `8420`.

Ensure the robot is referenced, its diagnostics report that the axes are ready, all applicable safety interlocks are functional, and the deck is clear before jogging. Use a trusted laboratory network: the app has no authentication.

### Try without a robot

After completing step 1, skip steps 2–4 and launch the same interface against a simulated robot:

```powershell
$env:GIT_LFS_SKIP_SMUDGE = "1"
uv run --extra gateway --extra webserver oslhs-demo-sim jog
```

Open the URL printed in the terminal, or navigate to `http://localhost:8420` on your computer.

The simulator automatically starts the simulated gateway and mobile browser interface. No physical hardware or robot-specific configuration is required.

## Other demo scripts
| Command | What it does |
|---|---|
| `oslhs-demo-sim lid-tips` | the lid + tips demo end to end on a simulated robot: no hardware needed |
| `oslhs-demo-sim jog` | the phone jog app on the simulated robot |
| `oslhs-demo-lid-tips` | lid + tips demo: move a plate lid onto another plate and back, pick up a column of tips, eject them |
| `oslhs-jog` | phone jog / waypoint app: drive the robot from a phone on the local network and record deck positions |
| `oslhs-move-check` | small live moves for a person watching (status, X / Y / diagonal +-20 mm, 0.3 mm nudge, profile, enable) |
| `oslhs-autocal` | tip-rack autocalibration: shallow torque probes find each rack corner's true centre |
| `oslhs-demo-sim autocal` | the same against the simulated robot, with the racks moved by a known offset |

> **Calibrate before any live run.** The example configuration (`examples/duke/`) is one machine's: the Duke rig's.
> Tool offsets on the head, deck positions and device addresses are different on every machine. A live run refuses to
> start until your configuration says `calibrated = true` (see "Calibration" below).

## Install

Requirements: [uv](https://docs.astral.sh/uv/), Windows or Linux, network access to the robot for live runs.

```
git clone https://github.com/chory-lab/oslhs
cd oslhs
uv sync --extra gateway --extra webserver
```

Every dependency is pinned to a commit in `pyproject.toml` (`[tool.uv.sources]`) and `uv.lock`, so every install
runs the same code. Until our fixes are merged into Festo's repositories, the Festo stack comes from our
`oslhs/integration` branches (every fix merged):

| Package | Repository | Branch |
|---|---|---|
| `festo-dev-application-gateway` | `Festo-se/festo-dev-application-gateway` | `oslhs/integration` |
| `festo-dev-applied-motion` | `Festo-se/festo-dev-applied-motion` | `oslhs/integration` |
| `festo-dev-fluid-control` | `chory-lab/festo-dev-fluid-control` (fork) | `oslhs/integration` |
| `festo-dev-gripper` | `Festo-se/festo-dev-gripper` | `feature/standalone-config` |
| `festo-dev-configurator` | `Festo-se/festo-dev-configurator` | `main` |

`festo-dev-application-gateway` and `festo-dev-configurator` are internal to the Festo-se GitHub organisation: the
`gateway` extra needs a GitHub account with access to them (`git` must be able to clone them, e.g. after
`gh auth login`). To work on a dependency locally, swap its source line for a path source (the comment in
`pyproject.toml` shows how).

The `gateway` and `plr` extras cannot be installed together (both Festo stacks ship a module named `configurator`):
`plr` is the older PLR-fork tooling below, and its old client comes from a private repository.

## Try it without hardware

```
uv run oslhs-demo-sim lid-tips
```

This starts a simulated robot (`rigsim/`: Modbus stand-ins for the four drives, valve terminal, pressure generator
and I/O, every packet traced to SQLite), starts Festo's gateway against it with the example configuration, runs the
demo, and stops both. Everything lands in `runs/<stamp>_sim_lid-tips/`: `blackbox.md` (every step), `manifest.md`
(plan + one line per step), `demo.sqlite`, the gateway log and the simulator trace. The simulator only ever talks
to loopback addresses; a configuration that names a real device address is refused.

`uv run oslhs-demo-sim jog` does the same for the phone app; open the printed address in a browser (Ctrl+C stops).

## Configure your machine

Copy `examples/duke/` to a folder of your own (keep it next to your data, outside this repository) and point the
commands at it with `--rig <folder>/rig.toml` or the environment variable `OSLHS_RIG=<folder>/rig.toml`. The folder
holds:

| File | What | Edit |
|---|---|---|
| `rig.toml` | gateway address, the head's frame and tool offsets, where the waypoints are, demo and jog settings | yes: every value marked `MEASURE` |
| `festo-config.json` | Festo gateway hardware configuration: device IP addresses, axes and limits, valves, liquid-class timing | yes: device addresses, limits, liquid classes |
| `festo-config.sim.json` | the same with every device at its simulated address (for `oslhs-demo-sim`) | regenerate when the above changes |
| `waypoints.json` | deck positions: machine X / Y / ZP / ZG (mm) per named point, e.g. `tips0.col0.seat` | yes: jog every point on your machine |

The Duke configurations are generated by `gateway/festo_configs/make_duke_config.py` (value sources in
`gateway/festo_configs/SETUP_NOTES.md`). It shows which settings we changed from Festo's defaults and why: no
homing at startup, a 0.05 mm X / Y target window, X / Y kept powered during the tip pickup, one eject actuation.

## Calibration (required before any live run)

Do these in order, with the robot homed and the deck empty unless a step says otherwise. Steps 3-6 use the phone jog
app (`oslhs-jog --rig <folder>/rig.toml`), which shows the machine position and saves named points to its session
log (`jog_sessions/`, also `jog.sqlite`). It never changes `waypoints.json` itself: copy the values you accept.

1. **Devices** (`festo-config.json`): set every device's IP address (four CMMT-ST drives, VAEM valve terminal, PGVA
   pressure generator, CPX-E), each axis's software limits, and `target_window_m` for X / Y. Start Festo's gateway
   (see "Run live") and check in the jog app's diagnostics that every axis is referenced and ready.
2. **Liquid classes** (`festo-config.json`, `calibration`): valve opening times per volume depend on your valves,
   tips and pressure. Measure them gravimetrically (`oslhs.scale_cal`, below) before pipetting liquid.
3. **Tool offsets** (`rig.toml`, `[frame.tools.*]`): the spacing between the pipettor (channel 1) and the gripper on
   the head, and their offset from the gantry reference, **are not the same on every Festo machine**: they depend on
   how the head was assembled and mounted. Jog channel 1's tip to a fixed reference point and record X / Y / ZP, then
   jog the gripper centre to the same point and record X / Y / ZG; the differences give the gripper's offset from
   the pipettor. Never reuse another machine's values.
4. **Frame** (`rig.toml`, `y_flip`, `z_flip`): where machine Y = 0 and Z = 0 sit in the deck frame (machine Y grows
   towards the front, Z downwards). Needed for deck-frame (PLR) placement; the demos themselves use machine
   coordinates.
5. **Deck positions** (`waypoints.json`): put each piece of labware in place and jog every point the demos use (named
   `<site>.<feature>.<action>`). For the lid + tips demo: `deep0.cover.grip`, `deep0.cover.release`,
   `deep1.cover.grip_stacked`, `deep1.cover.release` and `tips0.col0.seat`. For plates and racks used column by
   column, also `<site>.col0.*` and `<site>.col11.*` (row A of the first and last column; the columns between are
   interpolated, and the jog app checks each line's pitch and squareness once both ends are saved).
6. **Demo heights** (`rig.toml`, `[demo.lid_tips]`, values marked `MEASURE`): the approach height above the tip rack,
   the depth that counts as seated, the eject position.
7. Set `calibrated = true` in `rig.toml`.

Then do the first live run with someone at the emergency stop and with `--confirm` (it asks before the lid grip and
before the tip pickup).

## Run live

1. Start Festo's gateway with your machine's configuration. Run one gateway at a time: the valve terminal and the
   pressure generator accept a single Modbus client.

   ```
   uv run application-server --config <folder>/festo-config.json --gantry-name gantry --pipettor-name pipettor --gripper-name gripper --port 50051
   ```

   It does not home the axes at startup (`run_referencing: false`): home them once on purpose. After an emergency
   stop the drives keep their reference, and the jog app's Home button only re-enables them.

2. Run the demo, saying why (recorded with the run):

   ```
   $env:RIG_WHY = "first lid + tips run after calibration"      # PowerShell; on Linux: export RIG_WHY="..."
   uv run oslhs-demo-lid-tips --rig <folder>/rig.toml --live --confirm
   ```

   Every move's encoder read-back is checked against its target, and the first failed check stops the demo with
   nothing else moved. Results go to `runs/<stamp>_lid_tips/` (`blackbox.md`, `manifest.md`, `demo.sqlite`).

3. Phone app: `uv run oslhs-jog --rig <folder>/rig.toml` (`--port` to change 8420), then open the address it prints on
   a phone on the same network. It listens on every network interface and has no login: use it only on a trusted lab
   network.

4. First live session on a new machine: check the motion step by step while watching the robot, then calibrate the
   tip racks:

   ```
   uv run oslhs-move-check --rig <folder>/rig.toml --run-dir runs/move_check status raise x y xy nudge profile enable
   uv run oslhs-autocal --rig <folder>/rig.toml --live tips0.col0                  # report only
   uv run oslhs-autocal --rig <folder>/rig.toml --live tips0.col0 --apply tips0.col0   # write it to waypoints.json
   ```

   `oslhs-move-check` moves X / Y at most 50 mm per move, towards the middle of the travel, and only raises Z.
   `oslhs-autocal` needs an empty head (no tips) and never lowers ZP past `probe_zp` (hard limit 92). It writes the
   waypoints file only with `--apply` (JSON waypoints, after a backup) and always writes
   `runs/<stamp>_autocal/waypoints_suggested.json`. `probe_zp` is one height for every corner: check that every
   rack's rims sit at the same height before calibrating more than one corner.

## Rig tooling

The packages below are the rig tooling the demos grew out of. They still drive the robot through the older stack
(the PLR fork and our own flat gRPC server) and read the Duke rig's data locations from `src/oslhs/config.py`; they
move to the gateway one by one (tip autocalibration is done: `oslhs-autocal`).

They also use local checkouts that are not packages yet: `application_services` (the flat-server client),
`pylabrobot` (the fork), `~/digital_scale` (the scale driver), `agrow_pumps` and `enclosure_cover` (turbidostat only)
and `~/xiao-obj` (camera tip check only).

### Layout

| package | what | entry points (`py -3.11 -m ...`) |
|---|---|---|
| `oslhs.autocal` | tip-rack autocalibration: shallow torque probes (ZP stops at 91.5, above the rims) find each corner's clear window; corners are booked into log.db, other columns are interpolated. Guide: `docs/tip_autocal.md` | `oslhs.autocal.tip_autocal [--book]`, `.grid_probe`, `.book_gridprobe_corners`, `.plot_autocal_force_maps` |
| `oslhs.scale_cal` | gravimetric calibration: `rig.py` (Rig, ScaleLogger, safety caps), sweeps, fits, `scale_stream` | `.sweep_pressure [--dry] [--resume RUN B R]`, `.fit_sweep_pressure RUN`, `.sweep_1v8`, `.fit_sweep_1v8`, `.gradient`, `.scale_stream` |
| `oslhs.pipettor` | raw pipettor commands (all 8 valves in one `raw_command`) and the deck-state guards | `.aspirate_bath_100 --all8 --ul V [--mbar P] [--at X,Y,ZP] [--dry-run]`, `.dispense_bath_100 [--ul V]`, `.pickup_tips1_newrack pickup\|eject COL [--push-s S --push-zp Z]` |
| `oslhs.motion` | gantry helpers (`pickup_tip_rack1`: pos / ensure_drives / move), the pickup and eject sequence (`pipette_locations_test`), short push, shaker clamps, campaign records (calibration.sqlite), camera tip check | `oslhs.motion.pipette_locations_test ...` |
| `oslhs.deck` | log.db waypoints (`deck_db.DeckLayout`, layout TB), tip-rack column interpolation, re-home offset | |
| `oslhs.records` | log.db schema and helpers (`logdb`: manifest, blackbox, drive_log), motion-recorder import, run action log (`bbox`), ntfy, `deck_state` (tips on the head, used columns) | `oslhs.records.deck_state`, `oslhs.records.logdb_import_motion` |
| `oslhs.webserver` | jog/calibration web server (FastAPI :8420, phone UI) and the booking of jogged waypoints | `scripts\start_jog_server.ps1`, `oslhs.webserver.book_jog_waypoints NAMES [--write]` |
| `oslhs.turbidostat` | PLR turbidostat protocol, Byonoy reader, washer, enclosure, simulation model | `tests/hardware/*.py` |
| `scripts/` | `gantry_enable.py` (acknowledge faults and enable without homing), `gantry_status.py`, `start_jog_server.ps1` | |
| `tools/` | `dashboard/` (read-only live monitor :8090), `deck_viewer/` (3-D deck model check) | |
| `tests/hardware/` | turbidostat and device scripts kept as-is (hardware or simulation `main()`s; not pytest) | |
| `docs/` | `tip_autocal.md` (the autocalibration method) | |

### Data and configuration

All paths, ports and devices are set in `src/oslhs/config.py`. Every value can be overridden with an environment
variable of the same name.

Data stays outside the package. Until the new repo is verified on the rig, the defaults point at the **legacy**
locations, so the old scripts and this package share the same files:
- `log.db`
- `calibration.sqlite`
- `deck_state.json`
- run folders

To move the data:
1. Stop the rig.
2. Move the files into one folder: `log.db`, `calibration.sqlite`, `deck_state.json`, `runs/`, `backups/`,
   `jog_sessions/`, `plots/`.
3. Set `OSLHS_DATA` to that folder.

The flat-server motion recorder (`~/liquid-handling-application-service/flat-server/data/motion/<date>.sqlite`) stays
in that repo.

### Rig rules (from operation)

- **Flat server:**
  - Run a single instance only (the VAEM and PGVA accept one Modbus client).
  - The operator starts and stops it.
  - Never poll drive parameters while moving.
- **No heavy CPU work while a run is going:** under load, the server's drive I/O stalls and `MoveTo` never returns.
  Launch long runs detached.
- **All 8 channels in one command:** aspirate and dispense this way; single-channel shots only when asked.
- **Lock the shaker clamps first:** `oslhs.motion.shakers.lock_shakers()` raises if they are not locked.
- **Set `RIG_WHY`** before autocal and sweeps (it is recorded in log.db).

### What was not carried over

- Experiments, one-off scripts and run logs. They stay in `oslhs-protocol-testing`:
  - camera object detection, liquid level, resazurin/photometric
  - pickup campaigns, X/Y Q-learning, Byonoy lid tests
- Bulk data, moved to `C:\Users\ChoryLab\oslhs-archive`.
- The old log.db backups, which were deleted. The newest is kept in `sandbox/local/backups`.


## Status and history

- Live on the Duke rig through Festo's gateway (2026-12-01): the movement checks (`oslhs-move-check`: every step
  passed), tip-rack autocalibration on one corner (`tips0.col0`: centre found 0.16 mm from the stored waypoint, 34
  probes) and the phone jog app.
- Tested in the simulator: the lid + tips demo (every step) and the phone jog app. The lid + tips demo has not yet
  been run on the robot through the gateway.
- Our changes to Festo's libraries are on the `oslhs/integration` branches listed under "Install"; each fix is also
  on its own branch in the same repository, for review by Festo.
