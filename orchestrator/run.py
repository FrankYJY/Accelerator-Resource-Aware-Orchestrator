from __future__ import annotations

import argparse
import logging
import signal
import sys
from pathlib import Path

from .config import load_config
from .monitor.gpu import GpuBackend
from .predictor.history import HistoryPredictor
from .scheduler.dispatcher import Dispatcher
from .sources.optuna_source import OptunaTaskSource
from .types import DeviceInfo


def build_devices(config, gpu: GpuBackend) -> list[DeviceInfo]:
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
    args = parser.parse_args(argv)

    config = load_config(args.config)
    config.prepare_dirs()
    setup_logging(config.logs_root / "core.log")

    gpu = GpuBackend(enable=config.monitor.enable_gpu)
    devices = build_devices(config, gpu)
    logging.getLogger(__name__).info("Devices: %s", [(d.device_id, d.kind, d.total_vram_bytes) for d in devices])

    predictor = HistoryPredictor(config.predictor, config.experiment_root)

    if config.source.kind == "optuna":
        source = OptunaTaskSource(
            study_config=config.study,
            source_config=config.source,
            experiment_root=config.experiment_root,
        )
    else:
        raise SystemExit(f"unsupported source.kind={config.source.kind!r} (supported: optuna)")

    dispatcher = Dispatcher(
        config=config,
        source=source,
        predictor=predictor,
        devices=devices,
        gpu=gpu,
    )

    def _stop(signum, frame):  # noqa: ARG001
        logging.getLogger(__name__).info("Signal %s received; requesting stop", signum)
        dispatcher.request_stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):
            pass

    try:
        dispatcher.run()
    finally:
        gpu.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
