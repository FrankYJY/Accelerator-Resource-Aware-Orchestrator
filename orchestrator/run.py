from __future__ import annotations

import argparse
import logging
import signal
import sys
from pathlib import Path

from .active_run import ActiveRunError, ActiveRunLease, HeartbeatThread
from .config import load_config
from .monitor.gpu import GpuBackend
from .monitor.pid_probe import run_pid_probe
from .predictor.history import HistoryPredictor
from .scheduler.dispatcher import Dispatcher
from .sources.grid_source import GridTaskSource
from .sources.optuna_source import OptunaTaskSource
from .types import DeviceInfo


def build_devices(config, gpu: GpuBackend) -> list[DeviceInfo]:
    if config.device_indices is not None:
        try:
            return gpu.devices_by_indices(config.device_indices)
        except Exception as exc:
            raise SystemExit(
                f"could not resolve device_indices={config.device_indices}: {exc}"
            ) from exc
    if config.devices:
        devices: list[DeviceInfo] = []
        for item in config.devices:
            kind = str(item.get("kind", "cuda"))
            env_var = str(
                item.get(
                    "env_var",
                    "CUDA_VISIBLE_DEVICES" if kind == "cuda" else
                    "ASCEND_RT_VISIBLE_DEVICES" if kind == "npu" else "",
                )
            )
            devices.append(
                DeviceInfo(
                    device_id=str(item.get("device_id", item.get("index", len(devices)))),
                    index=int(item.get("index", len(devices))),
                    name=str(item.get("name", f"{kind}-{len(devices)}")),
                    total_vram_bytes=int(item.get("total_vram_bytes", 0) or 0),
                    used_vram_bytes=int(item.get("used_vram_bytes", 0) or 0),
                    kind=kind,
                    env_var=env_var,
                )
            )
        return devices

    detected = gpu.list_devices() if gpu.available else []
    if detected:
        return detected
    return [DeviceInfo(device_id="cpu", index=0, name="cpu", kind="cpu", env_var="")]


def setup_logging(log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    # Avoid duplicate handlers if run.main() is called twice in one process.
    if not any(getattr(h, "_orch_handler", False) for h in root.handlers):
        fh = logging.FileHandler(log_path, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        fh._orch_handler = True  # type: ignore[attr-defined]
        root.addHandler(fh)
        # When launched by the launcher, stderr is redirected to the same log
        # file; adding a console handler would duplicate every record.
        if sys.stderr.isatty():
            sh = logging.StreamHandler()
            sh.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
            sh._orch_handler = True  # type: ignore[attr-defined]
            root.addHandler(sh)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the orchestrator core (dispatcher + monitor + runners)")
    parser.add_argument("--config", required=True, help="JSON/YAML experiment config")
    parser.add_argument(
        "--force",
        action="store_true",
        help="take over a stale active-run marker even if its PID is still alive",
    )
    args = parser.parse_args(argv)

    config = load_config(args.config)
    config.prepare_dirs()
    setup_logging(config.logs_root / "core.log")

    lease = ActiveRunLease(config.experiment_root, force=args.force)
    try:
        lease.acquire()
    except ActiveRunError as exc:
        logging.getLogger(__name__).error("%s", exc)
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    heartbeat = HeartbeatThread(lease)
    heartbeat.start()
    gpu: GpuBackend | None = None
    try:
        gpu = GpuBackend(enable=config.monitor.enable_gpu)
        devices = build_devices(config, gpu)
        logging.getLogger(__name__).info(
            "Devices: %s", [(d.device_id, d.kind, d.total_vram_bytes) for d in devices]
        )

        vram_attribution = run_pid_probe(
            gpu=gpu,
            devices=devices,
            config=config.monitor.pid_probe,
        )
        logging.getLogger(__name__).info(
            "VRAM attribution: %s", vram_attribution.snapshot()
        )

        predictor = HistoryPredictor(config.predictor, config.experiment_root)

        if config.source.kind == "optuna":
            source = OptunaTaskSource(
                study_config=config.study,
                source_config=config.source,
                experiment_root=config.experiment_root,
                base_dir=config.base_dir or config.experiment_root,
            )
        elif config.source.kind == "grid":
            source = GridTaskSource(
                study_config=config.study,
                source_config=config.source,
                experiment_root=config.experiment_root,
                base_dir=config.base_dir or config.experiment_root,
            )
        else:
            raise SystemExit(
                f"unsupported source.kind={config.source.kind!r} (supported: optuna, grid)"
            )

        fail_running = getattr(source, "fail_running_trials", None)
        if fail_running is not None:
            failed = fail_running()
            if failed:
                logging.getLogger(__name__).warning("Marked %s stale RUNNING trial(s) as FAIL", failed)

        dispatcher = Dispatcher(
            config=config,
            source=source,
            predictor=predictor,
            devices=devices,
            gpu=gpu,
            vram_attribution=vram_attribution,
        )

        def _stop(signum, frame):  # noqa: ARG001
            logging.getLogger(__name__).info("Signal %s received; requesting stop", signum)
            dispatcher.request_stop()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _stop)
            except (ValueError, OSError):
                pass

        dispatcher.run()
    finally:
        heartbeat.stop()
        lease.release()
        if gpu is not None:
            gpu.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
