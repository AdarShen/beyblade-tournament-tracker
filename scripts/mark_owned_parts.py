import difflib
import re
import sys
from pathlib import Path

from sqlalchemy import select

sys.path.append(str(Path(__file__).resolve().parent.parent))

from app.database import DATABASE_URL, Base, SessionLocal, engine, run_migrations
from app.models import Part

# (Etiket, izin verilen kategoriler, olasi Wiki adlari / takma adlar)
BLADE_ITEMS = [
    ("WizardArrow", ["blade"], ["WizardArrow", "Wizard Arrow", "Arrow Wizard"]),
    ("PhoenixWing", ["blade"], ["PhoenixWing", "Phoenix Wing", "Soar Phoenix"]),
    ("DranDagger", ["blade"], ["DranDagger", "Dran Dagger", "Dagger Dran"]),
    ("SteelSamurai", ["blade"], ["SteelSamurai", "Steel Samurai", "SamuraiSteel", "Samurai Steel"]),
    ("WizardRod", ["blade"], ["WizardRod", "Wizard Rod", "Wand Wizard"]),
    ("LeonClaw", ["blade"], ["LeonClaw", "Leon Claw", "Claw Leon"]),
    ("SharkEdge", ["blade"], ["SharkEdge", "Shark Edge", "Keel Shark"]),
    ("TuskMammoth", ["blade"], ["TuskMammoth", "Tusk Mammoth", "Mammoth Tusk"]),
    ("ScorpioSpear", ["blade"], ["ScorpioSpear", "Scorpio Spear"]),
    ("MeteorDragoon", ["blade"], ["MeteorDragoon", "Meteor Dragoon"]),
    ("StormDragoon", ["blade"], ["StormDragoon", "Storm Dragoon", "DragoonStorm", "Dragoon Storm"]),
    ("RedHulk", ["blade"], ["RedHulk", "Red Hulk", "Hulk"]),
    ("Silver Wolf", ["blade"], ["SilverWolf", "Silver Wolf", "Sterling Wolf"]),
    ("Hover Wyvern", ["blade"], ["HoverWyvern", "Hover Wyvern"]),
    ("Impact Drake", ["blade"], ["ImpactDrake", "Impact Drake"]),
    ("Helm Knight", ["blade"], ["HelmKnight", "Helm Knight", "KnightShield", "Knight Shield"]),
    ("GloryValkyrie", ["blade", "main_blade", "lock_chip"], ["GloryValkyrie", "Glory Valkyrie", "Glory"]),
    ("KnightLance", ["blade"], ["KnightLance", "Knight Lance", "Lance Knight"]),
    ("CobaltDragoon", ["blade"], ["CobaltDragoon", "Cobalt Dragoon"]),
    ("HackViking", ["blade"], ["HackViking", "Hack Viking", "Viking"]),
]

# CX ust govdeleri: Lock Chip + Main Blade (varsa tek Blade kaydini da isaretler)
CX_TOPS = [
    ("PerseusDark", "Perseus", "Dark"),
    ("RagnaRage", "Ragna", "Rage"),
    ("SolEclipse", "Sol", "Eclipse"),
    ("FoxBrush", "Fox", "Brush"),
    ("KnightFortress", "Knight", "Fortress"),
]

ASSIST_ITEMS = [
    ("Bumper", ["assist_blade", "over_blade"], ["Bumper", "B"]),
    ("Erase", ["assist_blade", "over_blade"], ["Erase", "E"]),
    ("Dual", ["assist_blade", "over_blade"], ["Dual", "D"]),
    ("Jaggy", ["assist_blade", "over_blade"], ["Jaggy", "J"]),
    ("Vertical", ["assist_blade", "over_blade"], ["Vertical", "V"]),
]

RATCHET_ITEMS = [
    (r, ["ratchet"], [r])
    for r in [
        "3-60", "4-60", "5-60", "9-60", "4-55",
        "0-70", "3-70", "5-70", "4-80", "6-80",
        "M-85", "3-80", "3-85", "2-60", "8-70",
    ]
]

BIT_ITEMS = [
    ("Ball", ["bit", "ratchet_bit"], ["Ball", "B"]),
    ("GearFlat", ["bit", "ratchet_bit"], ["GearFlat", "Gear Flat", "GF"]),
    ("Rush", ["bit", "ratchet_bit"], ["Rush", "R"]),
    ("Taper", ["bit", "ratchet_bit"], ["Taper", "T"]),
    ("DiscBall", ["bit", "ratchet_bit"], ["DiscBall", "Disc Ball", "DB"]),
    ("Point", ["bit", "ratchet_bit"], ["Point", "P"]),
    ("LowFlat", ["bit", "ratchet_bit"], ["LowFlat", "Low Flat", "LF"]),
    ("Wedge", ["bit", "ratchet_bit"], ["Wedge", "W"]),
    ("Yielding", ["bit", "ratchet_bit"], ["Yielding", "Y"]),
    ("TransKick", ["bit", "ratchet_bit"], ["TransKick", "Trans Kick", "TK"]),
    ("Zap", ["bit", "ratchet_bit"], ["Zap", "Z"]),
    ("Jolt", ["bit", "ratchet_bit"], ["Jolt", "J"]),
    ("RubberAccel", ["bit", "ratchet_bit"], ["RubberAccel", "Rubber Accel", "RA"]),
    ("Free Ball", ["bit", "ratchet_bit"], ["FreeBall", "Free Ball", "FB"]),
    ("Needle", ["bit", "ratchet_bit"], ["Needle", "N"]),
    ("Low Rush", ["bit", "ratchet_bit"], ["LowRush", "Low Rush", "LR"]),
    ("High Needle", ["bit", "ratchet_bit"], ["HighNeedle", "High Needle", "HN"]),
    ("Unite", ["bit", "ratchet_bit"], ["Unite", "U"]),
    ("Under Needle", ["bit", "ratchet_bit"], ["UnderNeedle", "Under Needle", "UN"]),
    ("Cyclone", ["bit", "ratchet_bit"], ["Cyclone", "C"]),
    ("Low Orb", ["bit", "ratchet_bit"], ["LowOrb", "Low Orb", "LO"]),
    ("Quake", ["bit", "ratchet_bit"], ["Quake", "Q"]),
]


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def word_key(text: str) -> tuple[str, ...]:
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    words = re.findall(r"[a-z0-9]+", spaced.lower())
    return tuple(sorted(words))


def find_match(parts: list[Part], categories: list[str], aliases: list[str]) -> Part | None:
    pool = [p for p in parts if p.category in categories]
    norm_aliases = [norm(a) for a in aliases]
    word_aliases = [word_key(a) for a in aliases]

    # 1) Birebir normalize eslesme
    for p in pool:
        if norm(p.name) in norm_aliases:
            return p

    # 2) Kelime sirasi farki (orn. SteelSamurai <-> SamuraiSteel)
    for p in pool:
        if word_key(p.name) in word_aliases:
            return p

    # 3) Parantez icindeki kisaltma veya ek olmadan eslesme (orn. "Jaggy (J)" -> "Jaggy")
    for p in pool:
        stripped = re.sub(r"\s*\([^)]*\)", "", p.name).strip()
        if norm(stripped) in norm_aliases:
            return p

    return None


def main() -> None:
    Base.metadata.create_all(bind=engine)
    run_migrations()

    db_kind = "PostgreSQL (Neon)" if DATABASE_URL.startswith("postgresql") else f"SQLite ({DATABASE_URL})"
    print(f"Hedef DB: {db_kind}")

    db = SessionLocal()
    try:
        all_parts = db.execute(select(Part)).scalars().all()
        if not all_parts:
            raise SystemExit("HATA: Veritabaninda parca yok. Once scripts/sync_parts.py calistir.")

        # Temiz senkronizasyon: once hepsini False yap
        for p in all_parts:
            p.owned = False

        matched: list[tuple[str, Part]] = []
        unmatched: list[tuple[str, list[str]]] = []

        # Standart listeler
        for label, cats, aliases in BLADE_ITEMS + ASSIST_ITEMS + RATCHET_ITEMS + BIT_ITEMS:
            found = find_match(all_parts, cats, aliases)
            if found:
                found.owned = True
                matched.append((label, found))
            else:
                unmatched.append((label, cats))

        # CX ustleri: Lock Chip + Main Blade (ve varsa Over Blade / Blade)
        for full_label, chip, main_b in CX_TOPS:
            chip_part = find_match(all_parts, ["lock_chip"], [chip])
            main_part = find_match(all_parts, ["main_blade", "blade"], [main_b, full_label])

            if chip_part:
                chip_part.owned = True
                matched.append((f"{full_label} [Lock Chip]", chip_part))
            else:
                unmatched.append((f"{full_label} -> Lock Chip: {chip}", ["lock_chip"]))

            if main_part:
                main_part.owned = True
                matched.append((f"{full_label} [Main Blade]", main_part))
            else:
                unmatched.append((f"{full_label} -> Main Blade: {main_b}", ["main_blade", "blade"]))

        db.commit()

        owned_count = sum(1 for p in all_parts if p.owned)
        print(f"\nToplam 'Elimde' isaretlenen tekil parca: {owned_count}")

        if unmatched:
            print(f"\nEslesmeyen ({len(unmatched)}):")
            for label, cats in unmatched:
                pool_names = [p.name for p in all_parts if p.category in cats]
                guesses = difflib.get_close_matches(label.split(":")[-1].strip(), pool_names, n=3, cutoff=0.4)
                hint = f" | Yakin kayitlar: {', '.join(guesses)}" if guesses else ""
                print(f"  - {label} ({'/'.join(cats)}){hint}")
        else:
            print("\nTum parcalar eksiksiz eslesti.")
    finally:
        db.close()


if __name__ == "__main__":
    main()