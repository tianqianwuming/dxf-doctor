"""Optional transparent .dwg <-> .dxf adapter using AutoCAD Core Console or ODA File Converter."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import ezdxf
from ezdxf.document import Drawing


@dataclass(frozen=True)
class DwgBackend:
    kind: str  # "autocad" or "oda"
    executable: Path


def detect_dwg_backend() -> DwgBackend | None:
    """Locate an available local DWG converter (AutoCAD Core Console or ODA File Converter)."""
    # 1. Explicit environment variable overrides
    env_acad = os.environ.get("DXF_DOCTOR_AUTOCAD_EXE")
    if env_acad and Path(env_acad).is_file():
        return DwgBackend("autocad", Path(env_acad))

    env_oda = os.environ.get("DXF_DOCTOR_ODA_EXE")
    if env_oda and Path(env_oda).is_file():
        return DwgBackend("oda", Path(env_oda))

    # 2. PATH lookup
    which_acad = shutil.which("accoreconsole") or shutil.which("accoreconsole.exe")
    if which_acad:
        return DwgBackend("autocad", Path(which_acad))

    which_oda = shutil.which("ODAFileConverter") or shutil.which("ODAFileConverter.exe")
    if which_oda:
        return DwgBackend("oda", Path(which_oda))

    # 3. Standard Windows installation directories (newest AutoCAD version first)
    autodesk_root = Path(r"C:\Program Files\Autodesk")
    if autodesk_root.is_dir():
        candidates = sorted(autodesk_root.glob("AutoCAD */accoreconsole.exe"), reverse=True)
        if candidates:
            return DwgBackend("autocad", candidates[0])

    oda_root = Path(r"C:\Program Files\ODA")
    if oda_root.is_dir():
        oda_cands = sorted(oda_root.glob("ODAFileConverter*/ODAFileConverter.exe"), reverse=True)
        if oda_cands:
            return DwgBackend("oda", oda_cands[0])

    return None


def _convert_dwg_to_dxf_autocad(backend: DwgBackend, src_dwg: Path, dst_dxf: Path, work_dir: Path) -> Path:
    # Copy input to a pure-ASCII temp path so localized AutoCAD consoles never choke on CJK paths
    tmp_in = work_dir / "input.dwg"
    shutil.copy2(src_dwg, tmp_in)
    tmp_out = work_dir / "converted.dxf"
    out_posix = str(tmp_out.resolve()).replace("\\", "/")

    scr = work_dir / "to_dxf.scr"
    scr.write_text(
        '(setvar "FILEDIA" 0)\n'
        '(setvar "CMDECHO" 0)\n'
        "_.DXFOUT\n"
        f"{out_posix}\n"
        "16\n"
        "_.QUIT\n"
        "_Y\n",
        encoding="ascii",
    )
    proc = subprocess.run(
        [str(backend.executable), "/i", str(tmp_in), "/s", str(scr)],
        cwd=str(work_dir),
        capture_output=True,
        timeout=90,
        check=False,
    )
    if not tmp_out.is_file() or tmp_out.stat().st_size == 0:
        raise RuntimeError(
            f"AutoCAD Core Console failed to convert '{src_dwg.name}' to DXF (exit={proc.returncode})."
        )
    dst_dxf.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(tmp_out, dst_dxf)
    return dst_dxf


def _convert_dxf_to_dwg_autocad(backend: DwgBackend, src_dxf: Path, dst_dwg: Path, work_dir: Path) -> Path:
    tmp_in = work_dir / "fixed.dxf"
    shutil.copy2(src_dxf, tmp_in)
    tmp_out = work_dir / "output.dwg"
    out_posix = str(tmp_out.resolve()).replace("\\", "/")

    scr = work_dir / "to_dwg.scr"
    scr.write_text(
        '(setvar "FILEDIA" 0)\n'
        '(setvar "CMDECHO" 0)\n'
        "_.SAVEAS\n"
        "2018\n"
        f"{out_posix}\n"
        "_.QUIT\n"
        "_Y\n",
        encoding="ascii",
    )
    proc = subprocess.run(
        [str(backend.executable), "/i", str(tmp_in), "/s", str(scr)],
        cwd=str(work_dir),
        capture_output=True,
        timeout=90,
        check=False,
    )
    if not tmp_out.is_file() or tmp_out.stat().st_size == 0:
        raise RuntimeError(
            f"AutoCAD Core Console failed to save '{dst_dwg.name}' as DWG (exit={proc.returncode})."
        )
    dst_dwg.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(tmp_out, dst_dwg)
    return dst_dwg


def _convert_dwg_to_dxf_oda(backend: DwgBackend, src_dwg: Path, dst_dxf: Path, work_dir: Path) -> Path:
    in_dir = work_dir / "in"
    out_dir = work_dir / "out"
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_dwg, in_dir / "input.dwg")

    proc = subprocess.run(
        [str(backend.executable), str(in_dir), str(out_dir), "ACAD2018", "DXF", "0", "1", "input.dwg"],
        capture_output=True,
        timeout=90,
        check=False,
    )
    converted = out_dir / "input.dxf"
    if not converted.is_file() or converted.stat().st_size == 0:
        raise RuntimeError(
            f"ODA File Converter failed to convert '{src_dwg.name}' to DXF (exit={proc.returncode})."
        )
    dst_dxf.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(converted, dst_dxf)
    return dst_dxf


def _convert_dxf_to_dwg_oda(backend: DwgBackend, src_dxf: Path, dst_dwg: Path, work_dir: Path) -> Path:
    in_dir = work_dir / "in"
    out_dir = work_dir / "out"
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_dxf, in_dir / "input.dxf")

    proc = subprocess.run(
        [str(backend.executable), str(in_dir), str(out_dir), "ACAD2018", "DWG", "0", "1", "input.dxf"],
        capture_output=True,
        timeout=90,
        check=False,
    )
    converted = out_dir / "input.dwg"
    if not converted.is_file() or converted.stat().st_size == 0:
        raise RuntimeError(
            f"ODA File Converter failed to convert '{src_dxf.name}' to DWG (exit={proc.returncode})."
        )
    dst_dwg.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(converted, dst_dwg)
    return dst_dwg


def convert_dwg_to_dxf(src_dwg: str | Path, dst_dxf: str | Path) -> Path:
    """Convert a .dwg file to .dxf using AutoCAD Core Console or ODA File Converter."""
    src = Path(src_dwg)
    dst = Path(dst_dxf)
    if not src.is_file():
        raise FileNotFoundError(str(src))
    backend = detect_dwg_backend()
    if backend is None:
        raise RuntimeError(
            f"Cannot read native DWG file '{src.name}': no local DWG converter found. "
            "Install AutoCAD (accoreconsole.exe) or the free ODA File Converter, "
            "or export the drawing as .dxf first."
        )
    with tempfile.TemporaryDirectory(prefix="dxfdoc_dwg_", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        if backend.kind == "autocad":
            return _convert_dwg_to_dxf_autocad(backend, src, dst, work)
        return _convert_dwg_to_dxf_oda(backend, src, dst, work)


def convert_dxf_to_dwg(src_dxf: str | Path, dst_dwg: str | Path) -> Path:
    """Convert a .dxf back to .dwg using AutoCAD Core Console or ODA File Converter."""
    src = Path(src_dxf)
    dst = Path(dst_dwg)
    backend = detect_dwg_backend()
    if backend is None:
        raise RuntimeError(
            f"Writing .dwg output '{dst.name}' requires AutoCAD Core Console or ODA File Converter. "
            "Use a .dxf output path instead."
        )
    with tempfile.TemporaryDirectory(prefix="dxfdoc_save_", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        if backend.kind == "autocad":
            return _convert_dxf_to_dwg_autocad(backend, src, dst, work)
        return _convert_dxf_to_dwg_oda(backend, src, dst, work)


def is_dwg_path(path: str | Path) -> bool:
    return Path(path).suffix.lower() == ".dwg"


@contextmanager
def open_cad_as_dxf(path: str | Path) -> Iterator[Path]:
    """Yield a readable .dxf path for either a .dxf or .dwg input (cleaning up temp files)."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(str(p))
    if not is_dwg_path(p):
        yield p
        return
    with tempfile.TemporaryDirectory(prefix="dxfdoc_read_", ignore_cleanup_errors=True) as tmp:
        converted = Path(tmp) / f"{p.stem}.dxf"
        convert_dwg_to_dxf(p, converted)
        yield converted


def load_cad_document(path: str | Path) -> Drawing:
    """Load either a .dxf or .dwg file into an ezdxf Drawing."""
    with open_cad_as_dxf(path) as dxf_path:
        return ezdxf.readfile(str(dxf_path))


def save_cad_document(doc: Drawing, output_path: str | Path) -> Path:
    """Atomically save an ezdxf Drawing to .dxf directly, or to .dwg via AutoCAD/ODA."""
    dst = Path(output_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not is_dwg_path(dst):
        fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.stem}_", suffix=".tmp.dxf", dir=str(dst.parent))
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            doc.saveas(str(tmp_path))
            os.replace(tmp_path, dst)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
        return dst
    with tempfile.TemporaryDirectory(prefix="dxfdoc_out_", ignore_cleanup_errors=True) as tmp:
        tmp_dxf = Path(tmp) / "fixed.dxf"
        doc.saveas(str(tmp_dxf))
        return convert_dxf_to_dwg(tmp_dxf, dst)
