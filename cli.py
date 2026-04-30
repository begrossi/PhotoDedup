import argparse
import logging
from datetime import datetime, timezone

import sources  # triggers @register decorators for all source modules
from engine import compare_photos
from models import PhotoMeta
from report import export_csv, print_report

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s %(message)s",
    datefmt="%H:%M:%S",
)


def _demo_data() -> tuple[list[PhotoMeta], list[PhotoMeta]]:
    t = lambda s: datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
    google = [
        PhotoMeta("google", "g1", "vacation_beach.jpg",     t("2024-07-15T10:30:00"), 4032, 3024),
        PhotoMeta("google", "g2", "birthday_cake.heic",     t("2024-03-20T18:00:00"), 3024, 4032),
        PhotoMeta("google", "g3", "mountain_sunset.jpg",    t("2023-09-05T19:45:00"), 6000, 4000),
        PhotoMeta("google", "g4", "dog_playing.jpg",        t("2024-01-10T09:15:00"), 2048, 1536),
        PhotoMeta("google", "g5", "unique_google_only.jpg", t("2024-06-01T12:00:00"), 1920, 1080),
    ]
    onedrive = [
        PhotoMeta("onedrive", "o1", "vacation_beach.jpg",  t("2024-07-15T10:30:00"), 3024, 2268),
        PhotoMeta("onedrive", "o2", "bday_cake.heic",      t("2024-03-20T18:00:01"), 3024, 4032),
        PhotoMeta("onedrive", "o3", "sunset_copy.jpg",     t("2023-09-05T19:45:10"), 6000, 4000),
        PhotoMeta("onedrive", "o4", "dog_playing.jpg",     t("2024-01-10T09:15:00"), 2048, 1536),
        PhotoMeta("onedrive", "o5", "unique_onedrive.jpg", t("2024-05-28T08:00:00"), 5472, 3648),
    ]
    google[2].phash   = "a1b2c3d4e5f60718"
    onedrive[2].phash = "a1b2c3d4e5f60719"  # Hamming distance 1 → match
    return google, onedrive


def _cli():
    registered = sources.available()

    parser = argparse.ArgumentParser(
        description="Find duplicate photos between two photo sources.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"Available sources: {', '.join(registered)}",
    )
    parser.add_argument(
        "--left", default="google", choices=registered, metavar="SOURCE",
        help=f"Left source (default: google). Choices: {registered}",
    )
    parser.add_argument(
        "--left-path", metavar="PATH",
        help="Directory path for left source when --left=filesystem",
    )
    parser.add_argument(
        "--right", default="onedrive", choices=registered, metavar="SOURCE",
        help=f"Right source (default: onedrive). Choices: {registered}",
    )
    parser.add_argument(
        "--right-path", metavar="PATH",
        help="Directory path for right source when --right=filesystem",
    )
    parser.add_argument(
        "--mode", choices=["filename", "datetime", "phash", "all"], default="all",
        help="Comparison strategy (default: all)",
    )
    parser.add_argument("--export", metavar="FILE.csv", help="Export results to CSV")
    parser.add_argument("--demo", action="store_true", help="Run with synthetic data (no auth required)")
    args = parser.parse_args()

    if args.left == "filesystem" and not args.left_path:
        parser.error("--left-path is required when --left=filesystem")
    if args.right == "filesystem" and not args.right_path:
        parser.error("--right-path is required when --right=filesystem")

    if args.demo:
        left_photos, right_photos = _demo_data()
    else:
        left_photos  = sources.get(args.left,  path=args.left_path).list_photos()
        right_photos = sources.get(args.right, path=args.right_path).list_photos()

    duplicates = compare_photos(left_photos, right_photos, mode=args.mode)
    print_report(duplicates)
    if args.export:
        export_csv(duplicates, args.export)
