from __future__ import annotations

import argparse
import getpass
import json
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path

from .capsule import decode_capsule_to_path, inspect_capsules, manifest_summary
from .constants import (
    APP_VERSION,
    DEFAULT_CHUNK_TEXT_BYTES,
    PRIVATE_PROFILE,
    STANDARD_PROFILE,
)
from .errors import TwistedMirrorError
from .models import BuildOptions, CapsuleInspection
from .operations import (
    embed_images,
    extract_image,
    original_host_filename,
    remove_capsules,
    remove_selected_capsules,
    sanitize_target_filename,
    suggested_clean_output,
    suggested_embed_output,
    verify_capsule,
    write_decoded_file,
)
from .host_formats import scan_host


def _select_capsule(
    inspections: list[CapsuleInspection], selector: str | None
) -> CapsuleInspection:
    if not inspections:
        raise TwistedMirrorError("No Twisted Mirror capsule was found.")
    if selector is None:
        if len(inspections) > 1:
            raise TwistedMirrorError(
                "This host contains multiple capsules; use --capsule INDEX_OR_UUID."
            )
        return inspections[0]
    try:
        index = int(selector)
    except ValueError:
        index = 0
    if 1 <= index <= len(inspections):
        return inspections[index - 1]
    for inspection in inspections:
        if inspection.capsule_id == selector:
            return inspection
    raise TwistedMirrorError(f"Capsule selector did not match: {selector}")


def _password(inspection: CapsuleInspection) -> str | None:
    return getpass.getpass("Capsule password: ") if inspection.encrypted else None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="twisted-mirror-cli",
        description="Embed, inspect, restore, and remove Twisted Mirror capsules.",
    )
    parser.add_argument("--version", action="version", version=APP_VERSION)
    subcommands = parser.add_subparsers(dest="command", required=True)

    embed = subcommands.add_parser("embed", help="Embed targets in PNG/APNG, WebP, JPEG, GIF89a, FLAC, MP4, MKV, or PDF.")
    embed.add_argument("host", type=Path)
    embed.add_argument("target", type=Path, nargs="+")
    embed.add_argument("-o", "--output", type=Path)
    embed.add_argument("--append", action="store_true", help="Keep existing capsules.")
    embed.add_argument("--generic", action="store_true", help="Explicitly allow unrecognized types as extract-only targets.")
    embed.add_argument(
        "--profile", choices=(STANDARD_PROFILE, PRIVATE_PROFILE), default=STANDARD_PROFILE
    )
    embed.add_argument("--chunk-kib", type=int, default=DEFAULT_CHUNK_TEXT_BYTES // 1024)
    embed.add_argument("--compression", choices=("auto", "always", "never"), default="auto")
    embed.add_argument("--encrypt", action="store_true")
    embed.add_argument("--show-details", action="store_true")
    embed.add_argument("--max-target-mib", type=int, default=512)
    embed.add_argument("--overwrite", action="store_true")
    embed.add_argument("--skip-post-verify", action="store_true")

    inspect = subcommands.add_parser("inspect", help="Inspect host and capsule structure.")
    inspect.add_argument("host", type=Path)
    inspect.add_argument("--json", action="store_true")
    inspect.add_argument("--max-target-mib", type=int, default=512)

    extract = subcommands.add_parser("extract", help="Restore an embedded target.")
    extract.add_argument("host", type=Path)
    extract.add_argument("-o", "--output", type=Path)
    extract.add_argument("--capsule", help="One-based index or capsule UUID.")
    extract.add_argument("--max-target-mib", type=int, default=512)
    extract.add_argument("--overwrite", action="store_true")

    verify = subcommands.add_parser("verify", help="Fully verify and decode a capsule.")
    verify.add_argument("host", type=Path)
    verify.add_argument("--capsule", help="One-based index or capsule UUID.")
    verify.add_argument("--max-target-mib", type=int, default=512)

    remove = subcommands.add_parser("remove", help="Remove one or all capsules.")
    remove.add_argument("host", type=Path)
    remove.add_argument("-o", "--output", type=Path)
    remove.add_argument("--capsule", help="One-based index or capsule UUID; omit for all.")
    remove.add_argument("--max-target-mib", type=int, default=512)
    remove.add_argument("--overwrite", action="store_true")
    return parser


def _run(args: argparse.Namespace) -> int:
    if args.command == "embed":
        max_bytes = args.max_target_mib * 1024 * 1024
        password = None
        if args.encrypt:
            password = getpass.getpass("New capsule password: ")
            confirmation = getpass.getpass("Confirm password: ")
            if not password:
                raise TwistedMirrorError("Password cannot be empty.")
            if password != confirmation:
                raise TwistedMirrorError("Passwords do not match.")
        existing = inspect_capsules(args.host, max_payload_bytes=max_bytes)
        retained = len(existing) if args.append else 0
        original = original_host_filename(args.host, existing)
        output = args.output or suggested_embed_output(
            args.host,
            count=retained + len(args.target),
            original_name=original,
        )
        options = BuildOptions(
            profile=args.profile,
            chunk_text_bytes=args.chunk_kib * 1024,
            compression=args.compression,
            password=password,
            hide_encrypted_details=not args.show_details,
            max_target_bytes=max_bytes,
            allow_generic=args.generic,
        )
        result = embed_images(
            args.host,
            args.target,
            output,
            options,
            append_existing=args.append,
            overwrite=args.overwrite,
            verify_after_write=not args.skip_post_verify,
        )
        print(result.message)
        print(f"Output: {result.output_path}")
        return 0

    if args.command == "inspect":
        max_bytes = args.max_target_mib * 1024 * 1024
        png = scan_host(args.host)
        inspections = inspect_capsules(args.host, max_payload_bytes=max_bytes)
        if args.json:
            payload = {
                ("png" if png.format == "png" else "host"): {
                    "path": str(png.path),
                    "size": png.size,
                    "width": png.width,
                    "height": png.height,
                    "bit_depth": png.bit_depth,
                    "color_type": png.color_type,
                    "animated": png.animated,
                    "chunk_count": len(png.chunks),
                    "format": png.format,
                    "record_count": len(png.records),
                    "read_only_reason": png.read_only_reason,
                },
                "capsules": [asdict(item) for item in inspections],
            }
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            print(
                f"{png.label}: {png.size:,} bytes, {len(png.records)} records"
                + (f", {png.width}x{png.height}" if png.width else "")
            )
            if png.read_only_reason:
                print(f"Read-only: {png.read_only_reason}")
            if not inspections:
                print("No Twisted Mirror capsule found.")
            for index, inspection in enumerate(inspections, start=1):
                print(f"\nCapsule {index}\n{manifest_summary(inspection)}")
                if inspection.errors:
                    print("Errors: " + "; ".join(inspection.errors))
        return 0

    if args.command in {"extract", "verify"}:
        max_bytes = args.max_target_mib * 1024 * 1024
        inspections = inspect_capsules(args.host, max_payload_bytes=max_bytes)
        selected = _select_capsule(inspections, args.capsule)
        password = _password(selected)
        if args.command == "verify":
            result = verify_capsule(
                args.host,
                password=password,
                capsule_id=selected.capsule_id,
                max_target_bytes=max_bytes,
            )
            print(result.message)
            return 0
        output = args.output
        if output is None:
            with tempfile.TemporaryDirectory(prefix="twisted-mirror-cli-") as directory:
                decoded = decode_capsule_to_path(
                    args.host,
                    Path(directory) / "decoded-target.bin",
                    password=password,
                    capsule_id=selected.capsule_id,
                    max_target_bytes=max_bytes,
                )
                output = args.host.with_name(
                    sanitize_target_filename(decoded.target.name)
                )
                result = write_decoded_file(
                    decoded, output, overwrite=args.overwrite
                )
        else:
            result = extract_image(
                args.host,
                output,
                password=password,
                capsule_id=selected.capsule_id,
                max_target_bytes=max_bytes,
                overwrite=args.overwrite,
            )
        print(result.message)
        print(f"Output: {result.output_path}")
        return 0

    if args.command == "remove":
        max_bytes = args.max_target_mib * 1024 * 1024
        inspections = inspect_capsules(args.host, max_payload_bytes=max_bytes)
        if args.capsule:
            selected = _select_capsule(inspections, args.capsule)
            remaining = len(inspections) - 1
            original = original_host_filename(args.host, inspections)
            output = args.output or (
                suggested_clean_output(args.host, max_target_bytes=max_bytes)
                if remaining == 0
                else suggested_embed_output(
                    args.host, count=remaining, original_name=original
                )
            )
            result = remove_selected_capsules(
                args.host,
                output,
                [selected.capsule_id],
                max_target_bytes=max_bytes,
                overwrite=args.overwrite,
            )
        else:
            output = args.output or suggested_clean_output(
                args.host, max_target_bytes=max_bytes
            )
            result = remove_capsules(
                args.host,
                output,
                max_target_bytes=max_bytes,
                overwrite=args.overwrite,
            )
        print(result.message)
        print(f"Output: {result.output_path}")
        return 0

    return 2


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        return _run(args)
    except (TwistedMirrorError, OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
