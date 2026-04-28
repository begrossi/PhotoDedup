import csv
import logging

from models import DuplicatePair

log = logging.getLogger("photo_dedup")


def print_report(duplicates: list[DuplicatePair]):
    if not duplicates:
        print("\n✅  No duplicates found.")
        return

    print(f"\n{'─'*72}")
    print(f"  📸  Found {len(duplicates)} duplicate pair(s)")
    print(f"{'─'*72}\n")

    by_reason: dict[str, list[DuplicatePair]] = {}
    for d in duplicates:
        by_reason.setdefault(d.match_reason, []).append(d)

    for reason, pairs in by_reason.items():
        print(f"  ── Matched by {reason.upper()} ({len(pairs)}) ──")
        for p in pairs:
            keep_icon = "≈" if p.recommended_keep == "tie" else f"{p.recommended_keep[0].upper()}✓"
            print(f"  [{keep_icon}] {p.left.filename}")
            print(f"       {p.left.source.capitalize():<10}: {p.left.megapixels:.1f} MP  taken {p.left.taken_at}")
            print(f"       {p.right.source.capitalize():<10}: {p.right.megapixels:.1f} MP  taken {p.right.taken_at}")
            print(f"       → {p.quality_note}")
            print()


def export_csv(duplicates: list[DuplicatePair], path: str):
    if not duplicates:
        return
    fieldnames = list(duplicates[0].to_row().keys())
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(d.to_row() for d in duplicates)
    log.info("Report saved → %s", path)
