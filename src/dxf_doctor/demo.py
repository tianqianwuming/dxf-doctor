"""Synthetic CAD drawing generators seeded with realistic LLM drafting defects."""

from __future__ import annotations

from pathlib import Path

import ezdxf
from ezdxf.document import Drawing
from ezdxf.enums import TextEntityAlignment


def _ensure_layers(doc: Drawing, specs: list[tuple[str, int, str]]) -> None:
    for name, color, linetype in specs:
        if linetype != "CONTINUOUS" and linetype not in doc.linetypes:
            if linetype == "DASHED":
                doc.linetypes.add("DASHED", pattern=[0.6, 0.4, -0.2])
            elif linetype == "CENTER":
                doc.linetypes.add("CENTER", pattern=[1.2, 0.8, -0.15, 0.1, -0.15])
        if name not in doc.layers:
            doc.layers.add(name, color=color, linetype=linetype)


def build_floorplan_demo() -> Drawing:
    """Create a synthetic 8400x5600 mm architectural studio plan seeded with 8 classic AI bugs.

    Seeded defects:
      - DXF001: Zero-length stray LINE artifact inside the living room
      - DXF002: Duplicate interior partition wall LINE stacked on A-WALL
      - DXF003: Collinear overlapping bottom exterior wall segment
      - DXF004: Open top-right exterior wall corner micro-gap (18 mm)
      - DXF004: T-junction undershoot where bedroom wall stops 16 mm short of top wall
      - DXF005: Corner overshoot stub where bath wall extends 52 mm past corridor wall
      - DXF006: Room label 'LIVING ROOM' straddling an interior partition wall
      - DXF007: Overlapping labels 'BEDROOM' and '16.8 m2'
    """
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # millimeters
    _ensure_layers(
        doc,
        [
            ("A-WALL", 7, "CONTINUOUS"),
            ("A-DOOR", 3, "CONTINUOUS"),
            ("A-FURN", 8, "CONTINUOUS"),
            ("A-TEXT", 2, "CONTINUOUS"),
            ("A-GRID", 9, "DASHED"),
        ],
    )
    msp = doc.modelspace()

    # Outer walls: 8400 x 5600 mm (with intentional entrance doorway opening on bottom wall)
    # Left wall
    msp.add_line((0, 0), (0, 5600), dxfattribs={"layer": "A-WALL"})
    # Bottom wall split by 900 mm entrance door (x=3600..4500)
    msp.add_line((0, 0), (3600, 0), dxfattribs={"layer": "A-WALL"})
    msp.add_line((4500, 0), (8400, 0), dxfattribs={"layer": "A-WALL"})
    # Top wall stops 14 mm short of right wall -> [BUG DXF004 corner gap]
    msp.add_line((0, 5600), (8386, 5600), dxfattribs={"layer": "A-WALL"})
    # Right wall stops 12 mm short of top wall -> [BUG DXF004 corner gap]
    msp.add_line((8400, 0), (8400, 5588), dxfattribs={"layer": "A-WALL"})

    # [BUG DXF003] Collinear overlapping wall segment on bottom-left exterior wall
    msp.add_line((0, 0), (2400, 0), dxfattribs={"layer": "A-WALL"})

    # Interior partition: separates Living Room (left, x=0..4800) from Bedroom/Bath (right, x=4800..8400)
    # Stops 16 mm short of top wall -> [BUG DXF004 T-junction undershoot]
    msp.add_line((4800, 2200), (4800, 5584), dxfattribs={"layer": "A-WALL"})
    # Lower partition segment (below bedroom doorway y=1300..2200)
    msp.add_line((4800, 0), (4800, 1300), dxfattribs={"layer": "A-WALL"})
    # [BUG DXF002] Duplicate partition wall line stacked directly on top
    msp.add_line((4800, 1300), (4800, 0), dxfattribs={"layer": "A-WALL"})

    # Horizontal divider between Bathroom (bottom-right) and Bedroom (top-right)
    # Overshoots 52 mm to the left past x=4800 -> [BUG DXF005 corner overshoot]
    msp.add_line((4748, 2400), (8400, 2400), dxfattribs={"layer": "A-WALL"})

    # Kitchen nook stub wall on top-left
    msp.add_line((0, 3600), (2200, 3600), dxfattribs={"layer": "A-WALL"})
    msp.add_line((2200, 3600), (2200, 4600), dxfattribs={"layer": "A-WALL"})

    # [BUG DXF001] Zero-length degenerate LINE artifact in living room
    msp.add_line((1900, 1800), (1900, 1800), dxfattribs={"layer": "A-WALL"})

    # Clean architectural doors (leaf + 90 deg swing arc) — should NOT trigger false positives
    # Entrance door (x=3600..4500, y=0)
    msp.add_line((3600, 0), (3600, 900), dxfattribs={"layer": "A-DOOR"})
    msp.add_arc((3600, 0), radius=900, start_angle=0, end_angle=90, dxfattribs={"layer": "A-DOOR"})
    # Bedroom corridor door (x=4800, y=1300..2200)
    msp.add_line((4800, 1300), (5700, 1300), dxfattribs={"layer": "A-DOOR"})
    msp.add_arc((4800, 1300), radius=900, start_angle=0, end_angle=90, dxfattribs={"layer": "A-DOOR"})

    # Clean furniture outlines (closed LWPOLYLINEs)
    # Sofa in living room
    msp.add_lwpolyline(
        [(500, 700), (2300, 700), (2300, 1450), (500, 1450)],
        close=True,
        dxfattribs={"layer": "A-FURN"},
    )
    # Bed in bedroom
    msp.add_lwpolyline(
        [(6200, 3400), (8050, 3400), (8050, 5200), (6200, 5200)],
        close=True,
        dxfattribs={"layer": "A-FURN"},
    )
    # Kitchen counter
    msp.add_lwpolyline(
        [(200, 4900), (2000, 4900), (2000, 5450), (200, 5450)],
        close=True,
        dxfattribs={"layer": "A-FURN"},
    )

    # Labels
    # Clean kitchen label
    msp.add_text(
        "KITCHEN",
        height=220,
        dxfattribs={"layer": "A-TEXT"},
    ).set_placement((1100, 4250), align=TextEntityAlignment.MIDDLE_CENTER)

    # Clean bath label
    msp.add_text(
        "BATH",
        height=220,
        dxfattribs={"layer": "A-TEXT"},
    ).set_placement((6800, 1200), align=TextEntityAlignment.MIDDLE_CENTER)

    # [BUG DXF006] Label colliding directly with interior partition wall at x=4800
    msp.add_text(
        "LIVING ROOM",
        height=240,
        dxfattribs={"layer": "A-TEXT"},
    ).set_placement((4450, 3550), align=TextEntityAlignment.MIDDLE_CENTER)

    # [BUG DXF007] Two room labels overlapping each other in bedroom
    msp.add_text(
        "BEDROOM",
        height=240,
        dxfattribs={"layer": "A-TEXT"},
    ).set_placement((5500, 4350), align=TextEntityAlignment.MIDDLE_CENTER)
    msp.add_text(
        "16.8 m2",
        height=210,
        dxfattribs={"layer": "A-TEXT"},
    ).set_placement((5560, 4290), align=TextEntityAlignment.MIDDLE_CENTER)

    return doc


def build_bracket_demo() -> Drawing:
    """Create a synthetic 140x90 mm CNC mounting bracket seeded with 6 classic CAD defects.

    Proves scale-adaptive rules work out-of-the-box at small mechanical dimensions too:
      - DXF001: Zero-radius degenerate CIRCLE
      - DXF002: Duplicate M6 mounting hole CIRCLE
      - DXF003: Overlapping collinear slot edge LINE
      - DXF004: Open outer LWPOLYLINE with a 0.35 mm closing micro-gap
      - DXF005: Isolated tiny stray burr LINE fragment
      - DXF006: Callout text colliding with outer plate edge
    """
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # millimeters
    _ensure_layers(
        doc,
        [
            ("OUTLINE", 7, "CONTINUOUS"),
            ("HOLES", 4, "CONTINUOUS"),
            ("CENTER", 1, "CENTER"),
            ("ANNOTATIONS", 2, "CONTINUOUS"),
        ],
    )
    msp = doc.modelspace()

    # [BUG DXF004] Chamfered outer plate outline as an OPEN polyline with a 0.35 mm gap at start/end
    outer_pts = [
        (10.0, 0.0),
        (130.0, 0.0),
        (140.0, 10.0),
        (140.0, 80.0),
        (130.0, 90.0),
        (10.0, 90.0),
        (0.0, 80.0),
        (0.0, 10.0),
        (9.72, 0.22),  # ~0.35 mm short of (10.0, 0.0)
    ]
    msp.add_lwpolyline(outer_pts, close=False, dxfattribs={"layer": "OUTLINE"})

    # Center bore hole (R=18 mm)
    msp.add_circle((70.0, 45.0), radius=18.0, dxfattribs={"layer": "HOLES"})

    # Four corner M6 mounting holes (R=3.3 mm)
    bolt_centers = [(16.0, 16.0), (124.0, 16.0), (124.0, 74.0), (16.0, 74.0)]
    for cx, cy in bolt_centers:
        msp.add_circle((cx, cy), radius=3.3, dxfattribs={"layer": "HOLES"})
    # [BUG DXF002] Duplicate bolt hole at top-right
    msp.add_circle((124.0, 74.0), radius=3.3, dxfattribs={"layer": "HOLES"})

    # [BUG DXF001] Zero-radius degenerate circle
    msp.add_circle((42.0, 45.0), radius=0.0, dxfattribs={"layer": "HOLES"})

    # Horizontal lightening slot on bottom-middle (lines)
    msp.add_line((45.0, 14.0), (95.0, 14.0), dxfattribs={"layer": "OUTLINE"})
    msp.add_line((45.0, 22.0), (95.0, 22.0), dxfattribs={"layer": "OUTLINE"})
    msp.add_line((45.0, 14.0), (45.0, 22.0), dxfattribs={"layer": "OUTLINE"})
    msp.add_line((95.0, 14.0), (95.0, 22.0), dxfattribs={"layer": "OUTLINE"})
    # [BUG DXF003] Overlapping collinear segment along top edge of slot
    msp.add_line((55.0, 22.0), (88.0, 22.0), dxfattribs={"layer": "OUTLINE"})

    # [BUG DXF005] Isolated tiny stray burr fragment inside plate
    msp.add_line((104.0, 45.0), (104.8, 45.2), dxfattribs={"layer": "OUTLINE"})

    # Center crosshairs on CENTER layer (annotation layer -> no false positives)
    msp.add_line((46.0, 45.0), (94.0, 45.0), dxfattribs={"layer": "CENTER"})
    msp.add_line((70.0, 21.0), (70.0, 69.0), dxfattribs={"layer": "CENTER"})

    # Clean bore callout
    msp.add_text(
        "BORE DIA 36",
        height=3.5,
        dxfattribs={"layer": "ANNOTATIONS"},
    ).set_placement((70.0, 76.0), align=TextEntityAlignment.MIDDLE_CENTER)

    # [BUG DXF006] Callout colliding directly with left outer plate edge
    msp.add_text(
        "4x M6 THRU",
        height=3.6,
        dxfattribs={"layer": "ANNOTATIONS"},
    ).set_placement((4.0, 45.0), align=TextEntityAlignment.MIDDLE_CENTER)

    return doc


def build_interior_demo() -> Drawing:
    """Create a synthetic furniture-packed residential interior plan using INSERT blocks & curves.

    Demonstrates v0.2 block expansion, Chinese layer recognition, duplicate block removal,
    furniture-wall clipping (DXF010), and door-swing clash detection (DXF011).
    """
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    _ensure_layers(
        doc,
        [
            ("墙体", 7, "CONTINUOUS"),
            ("门窗", 3, "CONTINUOUS"),
            ("家具", 8, "CONTINUOUS"),
            ("洁具", 4, "CONTINUOUS"),
            ("标注文字", 2, "CONTINUOUS"),
        ],
    )

    # Reusable furniture blocks on layer '0' (inherit parent INSERT layer!)
    bed_blk = doc.blocks.new("BED_1800x2000")
    bed_blk.add_lwpolyline([(0, 0), (1800, 0), (1800, 2000), (0, 2000)], close=True)
    bed_blk.add_lwpolyline([(120, 1550), (820, 1550), (820, 1920), (120, 1920)], close=True)
    bed_blk.add_lwpolyline([(980, 1550), (1680, 1550), (1680, 1920), (980, 1920)], close=True)

    wardrobe_blk = doc.blocks.new("WARDROBE_600")
    wardrobe_blk.add_lwpolyline([(0, 0), (600, 0), (600, 2200), (0, 2200)], close=True)
    wardrobe_blk.add_line((0, 0), (600, 2200))

    chair_blk = doc.blocks.new("DINING_CHAIR")
    chair_blk.add_lwpolyline([(-220, -220), (220, -220), (220, 220), (-220, 220)], close=True)
    chair_blk.add_arc((0, 0), radius=160, start_angle=0, end_angle=180)

    table_blk = doc.blocks.new("OVAL_TABLE")
    table_blk.add_ellipse((0, 0), major_axis=(750, 0), ratio=0.6)

    msp = doc.modelspace()
    # Exterior 9000 x 6200 mm shell + interior bedroom partition at x=4600
    msp.add_line((0, 0), (9000, 0), dxfattribs={"layer": "墙体"})
    msp.add_line((9000, 0), (9000, 6200), dxfattribs={"layer": "墙体"})
    msp.add_line((9000, 6200), (0, 6200), dxfattribs={"layer": "墙体"})
    msp.add_line((0, 6200), (0, 0), dxfattribs={"layer": "墙体"})
    msp.add_line((4600, 0), (4600, 2400), dxfattribs={"layer": "墙体"})
    msp.add_line((4600, 3300), (4600, 6200), dxfattribs={"layer": "墙体"})

    # Clean dining table + 4 chairs in living/dining room (left)
    msp.add_blockref("OVAL_TABLE", (2200, 3200), dxfattribs={"layer": "家具"})
    for cx, cy, rot in [(2200, 3880, 0), (2200, 2520, 180), (1180, 3200, 90), (3220, 3200, 270)]:
        msp.add_blockref("DINING_CHAIR", (cx, cy), dxfattribs={"layer": "家具", "rotation": rot})
    # [BUG DXF002] Duplicate dining chair block stacked at exact same spot!
    msp.add_blockref("DINING_CHAIR", (2200, 3880), dxfattribs={"layer": "家具", "rotation": 0})

    # Clean bedroom bed flush against top wall y=6200 (0 penetration -> must NOT false positive!)
    msp.add_blockref("BED_1800x2000", (6600, 4200), dxfattribs={"layer": "家具"})

    # [BUG DXF010] Wardrobe pushed 120 mm through right wall x=9000!
    msp.add_blockref("WARDROBE_600", (8520, 1200), dxfattribs={"layer": "家具"})

    # Bedroom door swinging into bedroom (hinge at (4600, 2400), R=900, 0..90 deg)
    msp.add_line((4600, 2400), (5500, 2400), dxfattribs={"layer": "门窗"})
    msp.add_arc((4600, 2400), radius=900, start_angle=0, end_angle=90, dxfattribs={"layer": "门窗"})
    # [BUG DXF011] Extra chair placed right inside the bedroom door swing zone!
    msp.add_blockref("DINING_CHAIR", (5150, 2850), dxfattribs={"layer": "家具", "rotation": 45})

    # Room labels
    msp.add_text("餐厅 28㎡", height=240, dxfattribs={"layer": "标注文字"}).set_placement(
        (2200, 5200), align=TextEntityAlignment.MIDDLE_CENTER
    )
    msp.add_text("主卧 27㎡", height=240, dxfattribs={"layer": "标注文字"}).set_placement(
        (6600, 1200), align=TextEntityAlignment.MIDDLE_CENTER
    )
    return doc


def write_demo_dxf(output_path: str | Path, scenario: str = "floorplan") -> Path:
    """Write a synthetic broken DXF fixture to disk."""
    p = Path(output_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if scenario == "floorplan":
        doc = build_floorplan_demo()
    elif scenario == "bracket":
        doc = build_bracket_demo()
    elif scenario == "interior":
        doc = build_interior_demo()
    else:
        raise ValueError(f"Unknown demo scenario '{scenario}'. Choose 'floorplan', 'bracket', or 'interior'.")
    doc.saveas(str(p))
    return p
