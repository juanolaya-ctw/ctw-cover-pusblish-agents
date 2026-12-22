"""Open one Metricool client per enabled brand and load that blog's posts."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

from metricool_sync_posts.config import Settings
from metricool_sync_posts.metricool.brands import (
    Brand,
    enabled_brands,
    restrict_networks_for_brand,
    validate_brand_settings,
)
from metricool_sync_posts.metricool.client import MetricoolClient
from metricool_sync_posts.metricool.profiles import load_connected_networks

logger = logging.getLogger(__name__)


@dataclass
class BrandRuntime:
    brand: Brand
    client: MetricoolClient
    connected: frozenset[str]
    posts: list[dict] = field(default_factory=list)
    posts_loaded: bool = False
    claimed: dict[str, str] = field(default_factory=dict)
    taken_slots: list[dict] = field(default_factory=list)


def open_brand_runtimes(
    settings: Settings,
    *,
    client_cls=MetricoolClient,
) -> dict[str, BrandRuntime]:
    """One runtime per enabled brand. Caller must close_brand_runtimes."""
    validate_brand_settings(settings)
    runtimes: dict[str, BrandRuntime] = {}
    try:
        for brand in enabled_brands(settings):
            client = client_cls(settings, blog_id=brand.blog_id)
            connected = restrict_networks_for_brand(
                brand,
                load_connected_networks(
                    client,
                    brand.blog_id,
                    fallback=brand.fallback_networks,
                ),
            )
            runtimes[brand.key] = BrandRuntime(
                brand=brand,
                client=client,
                connected=connected,
            )
            logger.info(
                "Brand %s blog %s networks %s",
                brand.name,
                brand.blog_id,
                sorted(connected),
            )
    except Exception:
        close_brand_runtimes(runtimes)
        raise
    return runtimes


def load_brand_posts(
    runtime: BrandRuntime,
    start: datetime,
    end: datetime,
) -> bool:
    """Fill ``runtime.posts``. False when Metricool could not be read."""
    try:
        raw = runtime.client.get_scheduled_posts(start, end, extended_range=True)
    except Exception:
        logger.exception(
            "Metricool lookup failed for %s blog %s",
            runtime.brand.name,
            runtime.brand.blog_id,
        )
        runtime.posts = []
        runtime.posts_loaded = False
        return False
    if isinstance(raw, list):
        runtime.posts = [item for item in raw if isinstance(item, dict)]
    else:
        runtime.posts = []
    runtime.posts_loaded = True
    logger.info(
        "Loaded %s Metricool posts for %s blog %s",
        len(runtime.posts),
        runtime.brand.name,
        runtime.brand.blog_id,
    )
    return True


def close_brand_runtimes(runtimes: dict[str, BrandRuntime]) -> None:
    for runtime in runtimes.values():
        closer = getattr(runtime.client, "close", None)
        if callable(closer):
            closer()
