"""v1.0.0 release hardening tests: R12 markup, cyclic/deep blocks, atomic save, ODA write, corrupt errors."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest import mock

import ezdxf

from dxf_doctor import (
    DwgBackend,
    __version__,
    diagnose,
    diagnose_directory,
    export_marked_cad,
    fix_file,
)
from dxf_doctor.cli import main as cli_main
from dxf_doctor.dwg import convert_dxf_to_dwg


def test_version_is_1_0_0() -> None:
    assert __version__ == "1.0.0"


def test_legacy_r12_markup_falls_back_cleanly_without_dxf_version_error(tmp_path: Path) -> None:
    doc = ezdxf.new("R12")
    msp = doc.modelspace()
    # 4000x3000 box with a 14.1mm open corner gap -> triggers DXF004
    msp.add_line((0, 0), (4000, 0), dxfattribs={"layer": "WALL"})
    msp.add_line((4000, 0), (4000, 2990), dxfattribs={"layer": "WALL"})
    msp.add_line((3990, 3000), (0, 3000), dxfattribs={"layer": "WALL"})
    msp.add_line((0, 3000), (0, 0), dxfattribs={"layer": "WALL"})
    src = tmp_path / "legacy_r12.dxf"
    doc.saveas(str(src))

    rep = diagnose(src)
    assert any(i.rule == "DXF004" for i in rep.issues)

    review_p = tmp_path / "legacy_r12_review.dxf"
    mrep = export_marked_cad(src, review_p, report=rep)
    assert review_p.is_file()
    assert mrep.markup_count >= 1

    # Saved R12 file must reload cleanly with TEXT + LINE + CIRCLE markup entities
    reloaded = ezdxf.readfile(str(review_p))
    assert reloaded.dxfversion == "AC1009"
    markup_types = {
        e.dxftype()
        for e in reloaded.modelspace()
        if str(e.dxf.get("layer", "")).startswith("_DXF_DOCTOR_")
    }
    assert "CIRCLE" in markup_types
    assert "TEXT" in markup_types


def test_deep_and_cyclic_blocks_expand_safely(tmp_path: Path) -> None:
    doc = ezdxf.new("R2018")
    # 6-level nested block containing text, inserted with negative xscale -> DXF020 must catch it!
    leaf = doc.blocks.new("LEAF_TXT")
    leaf.add_line((0, 0), (100, 0))
    leaf.add_text("LABEL", dxfattribs={"height": 30, "insert": (10, 10)})
    prev = "LEAF_TXT"
    for depth in range(1, 7):
        blk = doc.blocks.new(f"LVL_{depth}")
        blk.add_blockref(prev, (depth * 10, 0))
        prev = f"LVL_{depth}"

    # Cyclic self-referencing pair A -> B -> A must terminate cleanly
    ca = doc.blocks.new("CYC_A")
    cb = doc.blocks.new("CYC_B")
    ca.add_line((0, 0), (50, 0))
    ca.add_blockref("CYC_B", (5, 0))
    cb.add_blockref("CYC_A", (5, 0))

    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (3000, 0), (3000, 2000), (0, 2000)], close=True, dxfattribs={"layer": "A-WALL"})
    msp.add_blockref(prev, (500, 500), dxfattribs={"xscale": -1.0, "yscale": 1.0, "layer": "A-ANNO"})
    msp.add_blockref("CYC_A", (1500, 500), dxfattribs={"layer": "A-ANNO"})

    src = tmp_path / "deep_and_cyclic.dxf"
    doc.saveas(str(src))
    rep = diagnose(src)
    assert any(i.rule == "DXF020" for i in rep.issues)


def test_corrupt_truncated_dxf_emits_nonempty_error_message(tmp_path: Path, capsys) -> None:
    bad = tmp_path / "truncated.dxf"
    bad.write_text("0\nSECTION\n2\nHEADER\n", encoding="utf-8")

    rc = cli_main(["check", str(bad)])
    assert rc == 2
    err = capsys.readouterr().err
    assert "Error:" in err
    assert len(err.split("Error:", 1)[1].strip()) > 0

    batch = diagnose_directory(tmp_path)
    assert batch.error_files == 1
    assert batch.files[0].error is not None and len(batch.files[0].error.strip()) > 0


def test_atomic_inplace_fix_leaves_no_temp_files(tmp_path: Path) -> None:
    doc = ezdxf.new("R2018")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (3000, 0), (3000, 2000), (0, 2000)], close=True, dxfattribs={"layer": "A-WALL"})
    msp.add_line((500, 500), (500, 500), dxfattribs={"layer": "A-WALL"})
    src = tmp_path / "inplace.dxf"
    doc.saveas(str(src))

    frep = fix_file(src, src)
    assert frep.after.score == 100
    assert len(frep.actions) == 1
    leftovers = list(tmp_path.glob("*.tmp.dxf"))
    assert leftovers == []


def test_oda_dxf_to_dwg_conversion_invokes_expected_cli(tmp_path: Path) -> None:
    src = tmp_path / "sample.dxf"
    ezdxf.new("R2018").saveas(str(src))
    dst = tmp_path / "sample.dwg"
    fake_backend = DwgBackend("oda", tmp_path / "ODAFileConverter.exe")

    def _fake_run(cmd, **_kwargs):
        out_dir = Path(cmd[2])
        assert cmd[3] == "ACAD2018"
        assert cmd[4] == "DWG"
        (out_dir / "input.dwg").write_bytes(b"AC1032MOCK")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    with (
        mock.patch("dxf_doctor.dwg.detect_dwg_backend", return_value=fake_backend),
        mock.patch("dxf_doctor.dwg.subprocess.run", side_effect=_fake_run),
    ):
        saved = convert_dxf_to_dwg(src, dst)
    assert saved == dst
    assert dst.read_bytes() == b"AC1032MOCK"
