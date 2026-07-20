"""Bulk eligibility upload CLI — load a file into eligibility_input and rebuild cascades.

Mirrors partner-recommender's migration / papq ingest, but writes to the cascade's
``eligibility_input`` and (by default) rebuilds each eligible mobile through the real build
path — the same read model as ``POST /admin/recommend``. Use this to onboard a partner from
an existing partner_recommendations_v2 dump, or to load a batch of pre-approved offers.

Run against a running DB (uses .env / config for the connection):

    # migration: a tab-delimited v2-format TXT
    python -m scripts.upload_eligibility migration --partner CREDITSEA \\
        --local scripts/sample_migration_v2.txt

    # papq: a pre-approved-offer CSV (partner taken per-row unless --partner given)
    python -m scripts.upload_eligibility papq --local scripts/sample_papq.csv

    # from GCS instead of a local file:
    python -m scripts.upload_eligibility migration --partner CREDITSEA \\
        --gcs my-bucket/migrations/creditsea.txt

    # ingest only, skip the cascade rebuild:
    python -m scripts.upload_eligibility papq --local scripts/sample_papq.csv --no-build
"""

from __future__ import annotations

import argparse
import asyncio

from app.clients.database import close_pool, init_pool
from app.services import eligibility_upload


async def _main(args: argparse.Namespace) -> None:
    await init_pool()
    try:
        result = await eligibility_upload.upload(
            mode=args.mode,
            partner=args.partner,
            source=args.source or args.mode,
            local_path=args.local,
            gcs_path=args.gcs,
            sep=args.sep,
            build=not args.no_build,
        )
    finally:
        await close_pool()

    print(
        f"[{result.mode}] partner={result.partner} source={result.source} "
        f"eligibility_rows={result.eligibility_rows} eligible_mobiles={result.mobiles} "
        f"cascades_built={result.built}"
    )


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Bulk eligibility upload → eligibility_input")
    p.add_argument("mode", choices=sorted(eligibility_upload.VALID_MODES),
                   help="migration (v2-format TXT) or papq (pre-approved CSV/TXT)")
    p.add_argument("--partner", help="Partner name (required for migration)")
    p.add_argument("--source", help="eligibility_input.source tag (default: the mode)")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--local", help="Absolute/relative path to a local CSV or TXT")
    src.add_argument("--gcs", help="GCS path 'bucket/folder/file.txt' (or gs://...)")
    p.add_argument("--sep", help="Delimiter override (default: \\t migration, , papq)")
    p.add_argument("--no-build", action="store_true",
                   help="Skip the cascade rebuild; only write eligibility_input rows")
    args = p.parse_args()
    if args.mode == "migration" and not args.partner:
        p.error("migration mode requires --partner")
    return args


if __name__ == "__main__":
    asyncio.run(_main(_parse_args()))
