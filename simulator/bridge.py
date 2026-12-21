"""ctypes bridge to the compiled C controller (firmware/include/motor_controller.h).

The structure layouts below mirror the canonical header field by field. On
load, the library's own mc_get_abi_info() is compared with ctypes.sizeof() of
every mirrored struct, so a header change without a matching bridge change
fails loudly instead of corrupting memory.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from .paths import BUILD_DIR

ABI_VERSION = 1

MC_OK = 0
MC_ERR_NULL = -1
MC_ERR_CONFIG = -2
MC_ERR_NOT_INIT = -3

STATE_IDLE, STATE_RUNNING, STATE_FAULT = 0, 1, 2
STATE_NAMES = {STATE_IDLE: "IDLE", STATE_RUNNING: "RUNNING", STATE_FAULT: "FAULT"}

FAULT_BITS = {
    "sensor_invalid": 1 << 0,
    "sensor_range": 1 << 1,
    "overcurrent": 1 << 2,
    "overspeed": 1 << 3,
    "command_invalid": 1 << 4,
    "stall": 1 << 5,
}
STATUS_BITS = {
    "cmd_clamped": 1 << 0,
    "duty_saturated": 1 << 1,
    "integrator_hold": 1 << 2,
    "current_limit": 1 << 3,
    "reset_accepted": 1 << 4,
    "reset_rejected": 1 << 5,
    "cmd_below_min": 1 << 6,
}


class MotorConfig(ctypes.Structure):
    _fields_ = [
        ("kp", ctypes.c_float),
        ("ki", ctypes.c_float),
        ("min_rpm", ctypes.c_float),
        ("max_rpm", ctypes.c_float),
        ("max_duty", ctypes.c_float),
        ("current_limit_a", ctypes.c_float),
        ("trip_current_a", ctypes.c_float),
        ("overspeed_rpm", ctypes.c_float),
        ("dt_s", ctypes.c_float),
        ("stall_speed_rpm", ctypes.c_float),
        ("stall_time_s", ctypes.c_float),
        ("reset_max_rpm", ctypes.c_float),
        ("reset_max_current_a", ctypes.c_float),
        ("current_limit_release_per_s", ctypes.c_float),
    ]


class MotorController(ctypes.Structure):
    _fields_ = [
        ("cfg", MotorConfig),
        ("integrator", ctypes.c_float),
        ("duty", ctypes.c_float),
        ("duty_ceiling", ctypes.c_float),
        ("fault_flags", ctypes.c_uint32),
        ("state", ctypes.c_uint32),
        ("stall_count", ctypes.c_uint32),
        ("stall_limit", ctypes.c_uint32),
        ("initialized", ctypes.c_uint32),
    ]


class MotorInput(ctypes.Structure):
    _fields_ = [
        ("target_rpm", ctypes.c_float),
        ("measured_rpm", ctypes.c_float),
        ("measured_current_a", ctypes.c_float),
        ("enabled", ctypes.c_uint32),
        ("sensor_valid", ctypes.c_uint32),
        ("reset_requested", ctypes.c_uint32),
    ]


class MotorOutput(ctypes.Structure):
    _fields_ = [
        ("duty", ctypes.c_float),
        ("target_rpm", ctypes.c_float),
        ("integrator", ctypes.c_float),
        ("duty_ceiling", ctypes.c_float),
        ("state", ctypes.c_uint32),
        ("fault_flags", ctypes.c_uint32),
        ("status_flags", ctypes.c_uint32),
    ]


class MotorAbiInfo(ctypes.Structure):
    _fields_ = [
        ("abi_version", ctypes.c_uint32),
        ("sizeof_config", ctypes.c_uint32),
        ("sizeof_controller", ctypes.c_uint32),
        ("sizeof_input", ctypes.c_uint32),
        ("sizeof_output", ctypes.c_uint32),
    ]


CONFIG_FIELDS = [name for name, _ in MotorConfig._fields_]


class BridgeError(RuntimeError):
    """Library missing, ABI mismatch or controller API error."""


def read_build_manifest(build_dir: Path = BUILD_DIR) -> dict:
    manifest = build_dir / "motorpilot_build.json"
    if not manifest.is_file():
        raise BridgeError(f"build manifest not found: {manifest} (run the CMake build first)")
    return json.loads(manifest.read_text(encoding="utf-8"))


def library_path(build_dir: Path = BUILD_DIR) -> Path:
    path = Path(read_build_manifest(build_dir)["shared_library"])
    if not path.is_file():
        raise BridgeError(f"shared library listed in manifest is missing: {path}")
    return path


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass(frozen=True)
class StepResult:
    duty: float
    target_rpm: float
    integrator: float
    duty_ceiling: float
    state: int
    fault_flags: int
    status_flags: int


class FirmwareLibrary:
    """A loaded, ABI-checked controller shared library."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else library_path()
        if not self.path.is_file():
            raise BridgeError(f"shared library not found: {self.path}")
        # dlopen() caches by path, so a long-lived process (e.g. the MCP server)
        # would keep executing a stale library after a rebuild. Load from a
        # content-addressed snapshot instead: the reported SHA-256 is exactly
        # the code that runs.
        self.sha256 = file_sha256(self.path)
        snap_dir = self.path.parent / "snapshots"
        snap_dir.mkdir(exist_ok=True)
        self.loaded_path = snap_dir / f"{self.path.stem}-{self.sha256[:16]}{self.path.suffix}"
        if not self.loaded_path.is_file():
            tmp = self.loaded_path.with_suffix(self.loaded_path.suffix + ".tmp")
            shutil.copy2(self.path, tmp)
            os.replace(tmp, self.loaded_path)
        try:
            self._lib = ctypes.CDLL(str(self.loaded_path))
        except OSError as exc:
            raise BridgeError(f"cannot load {self.loaded_path}: {exc}") from exc
        lib = self._lib
        lib.mc_default_config.argtypes = [ctypes.POINTER(MotorConfig)]
        lib.mc_default_config.restype = ctypes.c_int32
        lib.mc_validate_config.argtypes = [ctypes.POINTER(MotorConfig)]
        lib.mc_validate_config.restype = ctypes.c_int32
        lib.mc_init.argtypes = [ctypes.POINTER(MotorController), ctypes.POINTER(MotorConfig)]
        lib.mc_init.restype = ctypes.c_int32
        lib.mc_step.argtypes = [ctypes.POINTER(MotorController), ctypes.POINTER(MotorInput),
                                ctypes.POINTER(MotorOutput)]
        lib.mc_step.restype = ctypes.c_int32
        lib.mc_get_abi_info.argtypes = [ctypes.POINTER(MotorAbiInfo)]
        lib.mc_get_abi_info.restype = ctypes.c_int32
        self.abi = self._check_abi()

    @property
    def lib(self) -> ctypes.CDLL:
        return self._lib

    def _check_abi(self) -> dict:
        info = MotorAbiInfo()
        if self._lib.mc_get_abi_info(ctypes.byref(info)) != MC_OK:
            raise BridgeError("mc_get_abi_info failed")
        expected = {
            "abi_version": ABI_VERSION,
            "sizeof_config": ctypes.sizeof(MotorConfig),
            "sizeof_controller": ctypes.sizeof(MotorController),
            "sizeof_input": ctypes.sizeof(MotorInput),
            "sizeof_output": ctypes.sizeof(MotorOutput),
        }
        actual = {name: int(getattr(info, name)) for name, _ in MotorAbiInfo._fields_}
        if actual != expected:
            raise BridgeError(f"ABI mismatch: library={actual} bridge={expected}")
        return actual

    def default_config(self) -> dict:
        cfg = MotorConfig()
        if self._lib.mc_default_config(ctypes.byref(cfg)) != MC_OK:
            raise BridgeError("mc_default_config failed")
        return {name: float(getattr(cfg, name)) for name in CONFIG_FIELDS}

    def validate_config(self, config: dict) -> int:
        cfg = self._to_struct(config)
        return int(self._lib.mc_validate_config(ctypes.byref(cfg)))

    def _to_struct(self, config: dict) -> MotorConfig:
        unknown = set(config) - set(CONFIG_FIELDS)
        if unknown:
            raise BridgeError(f"unknown config fields: {sorted(unknown)}")
        cfg = MotorConfig()
        self._lib.mc_default_config(ctypes.byref(cfg))
        for name, value in config.items():
            setattr(cfg, name, float(value))
        return cfg


class FirmwareController:
    """One controller instance (fresh state) backed by the compiled library."""

    def __init__(self, firmware: FirmwareLibrary, overrides: dict | None = None) -> None:
        self._fw = firmware
        self._cfg = firmware._to_struct(overrides or {})
        self._ctl = MotorController()
        status = firmware.lib.mc_init(ctypes.byref(self._ctl), ctypes.byref(self._cfg))
        if status != MC_OK:
            raise BridgeError(f"mc_init rejected configuration (status {status})")
        self._in = MotorInput()
        self._out = MotorOutput()
        self._step = firmware.lib.mc_step
        self._ctl_ref = ctypes.byref(self._ctl)
        self._in_ref = ctypes.byref(self._in)
        self._out_ref = ctypes.byref(self._out)

    @property
    def config(self) -> dict:
        return {name: float(getattr(self._ctl.cfg, name)) for name in CONFIG_FIELDS}

    def step(self, target_rpm: float, measured_rpm: float, measured_current_a: float,
             enabled: bool, sensor_valid: bool = True, reset_requested: bool = False) -> StepResult:
        inp = self._in
        inp.target_rpm = target_rpm
        inp.measured_rpm = measured_rpm
        inp.measured_current_a = measured_current_a
        inp.enabled = 1 if enabled else 0
        inp.sensor_valid = 1 if sensor_valid else 0
        inp.reset_requested = 1 if reset_requested else 0
        status = self._step(self._ctl_ref, self._in_ref, self._out_ref)
        if status != MC_OK:
            raise BridgeError(f"mc_step returned {status}")
        out = self._out
        return StepResult(out.duty, out.target_rpm, out.integrator, out.duty_ceiling, out.state,
                          out.fault_flags, out.status_flags)


def decode_faults(flags: int) -> list[str]:
    return [name for name, bit in FAULT_BITS.items() if flags & bit]


def decode_status(flags: int) -> list[str]:
    return [name for name, bit in STATUS_BITS.items() if flags & bit]
