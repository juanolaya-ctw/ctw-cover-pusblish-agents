"""Job 2: Notion Programado → infer published in Metricool → Notion Publicado."""

from __future__ import annotations

import logging
from datetime import timedelta

from metricool_sync_posts.config import Settings
from metricool_sync_posts.jobs.brand_runtime import (
    close_brand_runtimes,
    load_brand_posts,
    open_brand_runtimes,
)
from metricool_sync_posts.jobs.common import (
    caption_for_row,
    metricool_fetch_window_for_confirm,
    publication_dt,
)
from metricool_sync_posts.jobs.parrilla_alerts import (
    alert_manual_reels,
    notify_programado_sin_metricool,
)
from metricool_sync_posts.jobs.schedule_guard import ScheduleGuard
from metricool_sync_posts.media.expiry import due_within_24h, media_url_live, post_media_urls
from metricool_sync_posts.metricool.brands import (
    IG_NICO_KEY,
    MIXED_KEY,
    classify_row_brand,
    ig_nico_before_cutoff,
)
from metricool_sync_posts.metricool.client import MetricoolClient
from metricool_sync_posts.metricool.matching import (
    combined_post_state,
    find_best_match,
    find_sync_match,
    post_publication_datetime,
    post_state,
    tiktok_manual_publish,
    youtube_split_companions,
)
from metricool_sync_posts.notion.client import NotionRepository
from metricool_sync_posts.slack.dedupe import DedupeStore
from metricool_sync_posts.slack.digest import SlackDigest
from metricool_sync_posts.slack.notify import notify_slack
from metricool_sync_posts.timeutil import now_in

logger = logging.getLogger(__name__)

# A post that left the scheduler counts as published only after this grace.
_VANISHED_GRACE = timedelta(minutes=30)


def _warn_if_media_expired(
    *,
    settings: Settings,
    dedupe: DedupeStore,
    row,
    post: dict,
    publication,
    now,
    dry: bool,
    stats: dict[str, int],
) -> None:
    """HEAD/GET media on pipeline posts that publish within 24 hours."""
    if not due_within_24h(publication, now):
        return
    urls = post_media_urls(post)
    if not urls:
        return
    dead: list[str] = []
    for url in urls:
        live, status = media_url_live(url)
        if not live:
            dead.append(f"{url} (HTTP {status})")
    if not dead:
        return
    stats["media_expired"] = stats.get("media_expired", 0) + 1
    detail = "; ".join(dead)
    logger.error(
        "media_expired page=%s notion=%s urls=%s",
        row.page_id,
        row.url,
        detail,
    )
    notify_slack(
        webhook_url=settings.slack_webhook_url,
        channel=settings.slack_channel,
        dedupe=dedupe,
        notion_page_id=row.page_id,
        reason="media_expired",
        message=(
            f"{row.url}: el archivo del post ya no está disponible y se publica en menos "
            f"de 24 h. Vuelve a subir el archivo en Metricool. Detalle: {detail}"
        ),
        dry_run=dry,
    )


def _mark_published(notion: NotionRepository, settings: Settings, page_id: str, dry: bool) -> None:
    if dry:
        logger.info("[dry-run] Would mark Publicado %s", page_id)
        return
    notion.set_status(page_id, settings.notion_status_published, dry_run=False)


def run_confirm_published(*, settings: Settings, dry_run: bool | None = None) -> dict[str, int]:
    dry = settings.dry_run if dry_run is None else dry_run
    stats = {
        "queried": 0,
        "published": 0,
        "pending": 0,
        "skipped": 0,
        "errors": 0,
        "blockers": 0,
        "media_expired": 0,
    }

    notion = NotionRepository(settings)
    runtimes = open_brand_runtimes(settings, client_cls=MetricoolClient)
    dedupe = DedupeStore(
        path=settings.slack_dedupe_file,
        ttl_seconds=settings.slack_dedupe_hours * 3600,
    )
    guard = ScheduleGuard(settings.media_work_dir.parent / "schedule-guard.sqlite3")

    now = now_in(settings.timezone)
    digest = SlackDigest(
        webhook_url=settings.slack_webhook_url,
        channel=settings.slack_channel,
        header=(
            f":calendar: *Programación CTW — confirmación {now.strftime('%d/%m %H:%M')}* "
            "(solo avisos nuevos o que cambiaron)"
        ),
    )
    # One window for both reads. Notion Programado is ±publication_window_days;
    # Metricool must cover that same span or a post dated 2+ days ahead looks
    # missing and the alert tells the team to send it back to Aprobado.
    win_start, win_end = metricool_fetch_window_for_confirm(settings, now=now)
    rows = notion.fetch_scheduled_in_window(
        win_start, win_end, limit=settings.confirm_max_per_run
    )
    stats["queried"] = len(rows)

    for runtime in runtimes.values():
        load_brand_posts(runtime, win_start, win_end)

    for row in rows:
        try:
            brand_key = classify_row_brand(row)
            if brand_key == MIXED_KEY:
                stats["skipped"] += 1
                logger.warning(
                    "Skip confirm %s: mixed IG Nico and Colombia Tech channels",
                    row.page_id,
                )
                title = (getattr(row, "title", None) or "").strip() or "Pieza sin nombre"
                page = getattr(row, "url", None) or row.page_id
                label = f"<{page}|{title}>" if getattr(row, "url", None) else title
                notify_slack(
                    webhook_url=settings.slack_webhook_url,
                    channel=settings.slack_channel,
                    dedupe=dedupe,
                    notion_page_id=row.page_id,
                    reason="mixed_brand_channels",
                    message=(
                        f"{label}: Canal mezcla IG Nico con un canal de Colombia Tech. "
                        "No se confirma en ninguna marca; deja IG Nico en su propia fila."
                    ),
                    dry_run=dry,
                    digest=digest,
                    title=getattr(row, "title", None),
                    url=getattr(row, "url", None),
                )
                continue
            if brand_key == IG_NICO_KEY and ig_nico_before_cutoff(row, settings):
                stats["skipped"] += 1
                logger.info(
                    "Skip confirm %s: IG Nico Publicación is before %s",
                    row.page_id,
                    settings.ig_nico_start_date,
                )
                continue
            runtime = runtimes.get(brand_key)
            if runtime is None or not runtime.posts_loaded:
                stats["skipped"] += 1
                logger.warning(
                    "Skip confirm %s: no Metricool posts for brand %s",
                    row.page_id,
                    brand_key,
                )
                continue
            mc_posts = runtime.posts
            guard_blog = runtime.brand.blog_id
            pub = publication_dt(row, settings.timezone)
            if pub is None:
                stats["skipped"] += 1
                continue
            caption = caption_for_row(notion, row)
            match = find_best_match(
                notion_caption=caption,
                notion_channel=row.channel,
                notion_publication=pub,
                candidates=mc_posts,
                tz_name=settings.timezone,
            )
            if match is None:
                # Date drift (Notion 12:00 vs Metricool 15:00) must not look like
                # a vanished post. Match on copy inside the fetched window.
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
                if pub < win_start or pub > win_end:
                    # Absence is not evidence outside the posts we actually
                    # loaded. Reporting it would advise moving a future piece
                    # back to Aprobado, and the next schedule run would
                    # create a second Metricool post.
                    logger.info(
                        "No Metricool match for %s; publication %s is outside "
                        "the fetched window %s–%s; not reporting it as missing",
                        row.page_id,
                        pub,
                        win_start,
                        win_end,
                    )
                    stats["skipped"] += 1
                    continue
                if pub <= now - _VANISHED_GRACE:
                    # No confident match: never mark Publicado blindly. The piece
                    # may never have been published (Oct 2026 audit: SpaceX).
                    logger.warning(
                        "No confident Metricool match for %s and publication %s has "
                        "passed; left as Programado and alerted",
                        row.page_id,
                        pub,
                    )
                    stats["missing"] = stats.get("missing", 0) + 1
                    title = (getattr(row, "title", None) or "").strip() or "Pieza sin nombre"
                    notify_slack(
                        webhook_url=settings.slack_webhook_url,
                        channel=settings.slack_channel,
                        dedupe=dedupe,
                        notion_page_id=row.page_id,
                        reason="missing_in_metricool",
                        message=(
                            f"<{row.url}|{title}>: está en Programado en Notion, pero no "
                            "encontré ningún post en Metricool con ese texto. Revisa si "
                            "salió: si salió, pásala a Publicado; si no, ponle una hora "
                            "futura y pásala a Aprobado - Edición Final."
                        ),
                        dry_run=dry,
                    )
                else:
                    stats["skipped"] += 1
                    notify_programado_sin_metricool(
                        settings=settings,
                        dedupe=dedupe,
                        digest=digest,
                        row=row,
                        dry=dry,
                    )
                continue
            # A reel cover and YouTube are two posts. Both have to be published.
            group = youtube_split_companions(
                match,
                mc_posts,
                notion_channel=row.channel,
                tz_name=settings.timezone,
            )
            alert_manual_reels(
                settings=settings,
                dedupe=dedupe,
                digest=digest,
                guard=guard,
                row=row,
                posts=group,
                dry=dry,
                blog_id=guard_blog,
            )
            state = combined_post_state(group)
            if state == "ERROR":
                stats["blockers"] += 1
                notify_slack(
                    webhook_url=settings.slack_webhook_url,
                    channel=settings.slack_channel,
                    dedupe=dedupe,
                    notion_page_id=row.page_id,
                    reason="metricool_error",
                    message=(
                        f"{row.url}: el post salió con ERROR en Metricool; Notion sigue "
                        "en Programado. Revisa el post en Metricool y vuelve a publicarlo."
                    ),
                    dry_run=dry,
                )
                continue
            if state == "PUBLISHED":
                # Manual TikTok: status Published, but no TikTok post id or link.
                if any(tiktok_manual_publish(item) for item in group):
                    stats["tiktok_manual"] = stats.get("tiktok_manual", 0) + 1
                    stats["pending"] += 1
                    logger.warning(
                        "TikTok manual publish for %s; left as Programado",
                        row.page_id,
                    )
                    title = (getattr(row, "title", None) or "").strip() or "Pieza sin nombre"
                    page = getattr(row, "url", None) or row.page_id
                    label = f"<{page}|{title}>" if getattr(row, "url", None) else title
                    notify_slack(
                        webhook_url=settings.slack_webhook_url,
                        channel=settings.slack_channel,
                        dedupe=dedupe,
                        notion_page_id=row.page_id,
                        reason="tiktok_manual_publish",
                        message=(
                            f"{label}: TikTok quedó en publicación manual / no salió. "
                            "Metricool lo marca como Published, pero no hay id ni enlace "
                            "de TikTok. Notion sigue en Programado."
                        ),
                        dry_run=dry,
                    )
                    continue
                _mark_published(notion, settings, row.page_id, dry)
                stats["published"] += 1
                continue
            # PENDING, SCHEDULED, UNKNOWN: a found post is not confirmation.
            # UNKNOWN used to be treated as published once the date was past.
            # A YouTube thumbnail warning is PUBLISHED, so it does not alert.
            if state == "PENDING":
                for item in group:
                    if post_state(item) != "PENDING":
                        continue
                    mc_pub = post_publication_datetime(item, settings.timezone)
                    _warn_if_media_expired(
                        settings=settings,
                        dedupe=dedupe,
                        row=row,
                        post=item,
                        publication=mc_pub or pub,
                        now=now,
                        dry=dry,
                        stats=stats,
                    )
            stats["pending"] += 1
        except Exception:
            stats["errors"] += 1
            logger.exception("confirm_published failed for %s", row.page_id)

    if not dry:
        digest.flush()
    close_brand_runtimes(runtimes)
    return stats
