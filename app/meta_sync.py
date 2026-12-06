from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.core as core
from app.models import MetaCombo, MetaSyncInfo, utcnow_naive

BEYWATCH_BASE = "https://beywatch.gg"
BEYWATCH_COMBOS_URL = f"{BEYWATCH_BASE}/combos/__data.json"
HEADERS = {"User-Agent": "BeybladeTournamentTracker/1.0 (personal meta sync)"}


def decode_sveltekit_devalue(arr: list[Any], idx: int = 0, _depth: int = 0) -> Any:
    """SvelteKit __data.json devalue dizisini standart Python nesnelerine cozer."""
    if _depth > 32 or not (0 <= idx < len(arr)):
        return None
    val = arr[idx]
    if isinstance(val, dict):
        return {
            k: decode_sveltekit_devalue(arr, v, _depth + 1) if isinstance(v, int) and 0 <= v < len(arr) else None
            for k, v in val.items()
        }
    if isinstance(val, list):
        return [
            decode_sveltekit_devalue(arr, v, _depth + 1) if isinstance(v, int) and 0 <= v < len(arr) else None
            for v in val
        ]
    return val


def parse_beywatch_payload(raw_json: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    nodes = raw_json.get("nodes") or []
    target_node = None
    for node in nodes:
        if isinstance(node, dict) and isinstance(node.get("data"), list) and node["data"]:
            decoded = decode_sveltekit_devalue(node["data"], 0)
            if isinstance(decoded, dict) and "combos" in decoded:
                target_node = decoded
                break

    if not target_node:
        raise ValueError("Beywatch veri formatı okunamadı.")

    scope = target_node.get("scope") or {}
    parsed_combos: list[dict[str, Any]] = []

    for row in target_node.get("combos") or []:
        if not isinstance(row, dict):
            continue
        combo = row.get("combo") or {}
        ext_id = (combo.get("id") or "").strip()
        display_name = (combo.get("displayName") or "").strip()
        if not ext_id or not display_name:
            continue

        blade = combo.get("blade") or {}
        lockchip = combo.get("lockchip") or {}
        overblade = combo.get("overblade") or {}
        assist = combo.get("assist") or {}
        ratchet = combo.get("ratchet") or {}
        bit = combo.get("bit") or {}

        is_cx = bool(lockchip.get("name") or assist.get("name") or overblade.get("name") or blade.get("line") == "CX")
        line_type = "CX" if is_cx else "BX_UX"

        raw_img = blade.get("image") or lockchip.get("image") or ""
        image_url = f"{BEYWATCH_BASE}{raw_img}" if isinstance(raw_img, str) and raw_img.startswith("/") else (raw_img or None)
        if image_url and not core.is_safe_http_url(image_url):
            image_url = None

        games = int(row.get("games") or 0)
        wins = int(row.get("wins") or 0)
        conversion = round(float(row.get("conversion") or 0.0) * 100, 1)
        pick_rate = round(float(row.get("pickRate") or 0.0) * 100, 2)
        rank = int(row.get("rank") or 9999)
        tier = (row.get("tier") or "").strip() or None

        parsed_combos.append(
            {
                "external_id": ext_id,
                "display_name": display_name,
                "line_type": line_type,
                "blade_type": (blade.get("type") or "").strip() or None,
                "blade_name": (blade.get("name") or "").strip() or None,
                "blade_alt_name": (blade.get("nameHasbro") or "").strip() or None,
                "lock_chip_name": (lockchip.get("name") or "").strip() or None,
                "over_blade_name": (overblade.get("name") or "").strip() or None,
                "assist_blade_name": (assist.get("name") or "").strip() or None,
                "ratchet_name": (ratchet.get("name") or "").strip() or None,
                "bit_name": (bit.get("name") or "").strip() or None,
                "image_url": image_url,
                "games": games,
                "wins": wins,
                "conversion": conversion,
                "pick_rate": pick_rate,
                "tier": tier,
                "rank": rank,
            }
        )

    return scope, parsed_combos


def sync_meta_from_beywatch(db: Session) -> dict[str, int | str]:
    with httpx.Client(headers=HEADERS, follow_redirects=True) as client:
        resp = client.get(BEYWATCH_COMBOS_URL, timeout=25.0)
        resp.raise_for_status()
        raw_json = resp.json()

    scope, parsed_combos = parse_beywatch_payload(raw_json)
    now = utcnow_naive()

    existing_map = {
        mc.external_id: mc
        for mc in db.execute(select(MetaCombo)).scalars().all()
    }
    seen_ids: set[str] = set()
    inserted = 0
    updated = 0

    for item in parsed_combos:
        ext_id = item["external_id"]
        seen_ids.add(ext_id)
        obj = existing_map.get(ext_id)
        if obj is None:
            db.add(MetaCombo(**item, source="beywatch_wbo", synced_at=now))
            inserted += 1
        else:
            for k, v in item.items():
                setattr(obj, k, v)
            obj.synced_at = now
            updated += 1

    # Eski listede olup guncel listede kalmayanlari temizle
    for ext_id, obj in existing_map.items():
        if ext_id not in seen_ids:
            db.delete(obj)

    info = db.get(MetaSyncInfo, 1)
    if info is None:
        info = MetaSyncInfo(id=1)
        db.add(info)
    info.source_name = "Beywatch / WBO"
    info.tournaments_count = int(scope.get("tournaments") or 0)
    info.entries_count = int(scope.get("entries") or 0)
    info.combo_slots_count = int(scope.get("comboSlots") or 0)
    info.last_event_date = scope.get("lastDate")
    info.synced_at = now

    db.commit()

    return {
        "total": len(parsed_combos),
        "inserted": inserted,
        "updated": updated,
        "tournaments": info.tournaments_count,
    }
