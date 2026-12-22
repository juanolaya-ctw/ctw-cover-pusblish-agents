"""Job 3: sync Notion Publicación date to Metricool when still schedulable."""

from __future__ import annotations

import logging

from metricool_sync_posts.config import Settings
from metricool_sync_posts.jobs.brand_runtime import (
    close_brand_runtimes,
    load_brand_posts,
    open_brand_runtimes,
)
from metricool_sync_posts.jobs.common import (
    caption_for_row,
    metricool_fetch_window_for_sync,
    publication_dt,
)
from metricool_sync_posts.jobs.content_types import merge_publication_date
from metricool_sync_posts.metricool.brands import (
    IG_NICO_KEY,
    MIXED_KEY,
    classify_row_brand,
    ig_nico_before_cutoff,
)
from metricool_sync_posts.metricool.client import MetricoolClient
from metricool_sync_posts.metricool.matching import (
    find_sync_match,
    post_publication_datetime,
    post_state,
)
from metricool_sync_posts.notion.client import NotionRepository
from metricool_sync_posts.timeutil import dates_equal_within_minutes, now_in, publication_window

logger = logging.getLogger(__name__)


def _log_reassigned_id(requested_id: str, requested_uuid: object, updated: object) -> None:
    """update_scheduled_post keeps uuid and often returns a new numeric id."""
    if not isinstance(updated, dict):
        return
    new_id = str(updated.get("id") or updated.get("postId") or "").strip()
    new_uuid = str(updated.get("uuid") or requested_uuid or "").strip()
    if new_id and new_id != str(requested_id):
        logger.info(
            "Metricool update kept uuid %s and assigned a new post id %s (was %s). "
            "Match later runs on the uuid, not the old id.",
            new_uuid or "-",
            new_id,
            requested_id,
        )


def run_sync_dates(*, settings: Settings, dry_run: bool | None = None) -> dict[str, int]:
    dry = settings.dry_run if dry_run is None else dry_run
    stats = {"queried": 0, "updated": 0, "skipped": 0, "errors": 0}

    notion = NotionRepository(settings)
    runtimes = open_brand_runtimes(settings, client_cls=MetricoolClient)

    now = now_in(settings.timezone)
    win_start, win_end = publication_window(
        now.date(), settings.timezone, settings.publication_window_days
    )
    rows = notion.fetch_scheduled_in_window(
        win_start, win_end, limit=settings.sync_dates_max_per_run
    )
    stats["queried"] = len(rows)

    mc_start, mc_end = metricool_fetch_window_for_sync(settings)
    for runtime in runtimes.values():
        load_brand_posts(runtime, mc_start, mc_end)

    for row in rows:
        try:
            brand_key = classify_row_brand(row)
            if brand_key == MIXED_KEY:
                stats["skipped"] += 1
                logger.warning(
                    "Skip date sync %s: mixed IG Nico and Colombia Tech channels",
                    row.page_id,
                )
                continue
            if brand_key == IG_NICO_KEY and ig_nico_before_cutoff(row, settings):
                stats["skipped"] += 1
                logger.info(
                    "Skip date sync %s: IG Nico Publicación is before %s",
                    row.page_id,
                    settings.ig_nico_start_date,
                )
                continue
            runtime = runtimes.get(brand_key)
            if runtime is None or not runtime.posts_loaded:
                stats["skipped"] += 1
                logger.warning(
                    "Skip date sync %s: no Metricool posts for brand %s",
                    row.page_id,
                    brand_key,
                )
                continue
            mc_posts = runtime.posts
            metricool = runtime.client
            pub = publication_dt(row, settings.timezone)
            if pub is None:
                stats["skipped"] += 1
                continue
            caption = caption_for_row(notion, row)
            match = find_sync_match(
                notion_caption=caption,
                notion_title=row.title,
                notion_channel=row.channel,
                notion_publication=pub,
                candidates=mc_posts,
                tz_name=settings.timezone,
                metricool_id=getattr(row, "metricool_id", None),
                metricool_uuid=getattr(row, "metricool_uuid", None),
                window_days=settings.publication_window_days,
            )
            if not match:
                stats["skipped"] += 1
                continue
            if post_state(match) == "PUBLISHED":
                stats["skipped"] += 1
                logger.info("Skip date sync: already published %s", row.page_id)
                continue
            if post_state(match) == "ERROR":
                stats["skipped"] += 1
                logger.error(
                    "BLOCKER: skip date sync for %s; Metricool provider ERROR",
                    row.page_id,
                )
                continue
            mc_pub = post_publication_datetime(match, settings.timezone)
            if mc_pub and dates_equal_within_minutes(pub, mc_pub, minutes=1):
                stats["skipped"] += 1
                continue
            post_id = str(match.get("id") or match.get("postId") or "")
            uuid = match.get("uuid")
            if not post_id:
                stats["skipped"] += 1
                continue
            full_body = merge_publication_date(match, pub, settings.timezone)
            if dry:
                logger.info(
                    "[dry-run] Would update Metricool post %s publication to %s (Notion source)",
                    post_id,
                    pub,
                )
            else:
                updated = metricool.update_scheduled_post(
                    post_id,
                    full_body,
                    uuid=str(uuid) if uuid else None,
                )
                _log_reassigned_id(post_id, uuid, updated)
            stats["updated"] += 1
        except Exception as exc:
            stats["errors"] += 1
            logger.exception("sync_dates failed for %s: %s", row.page_id, exc)

    close_brand_runtimes(runtimes)
    return stats
