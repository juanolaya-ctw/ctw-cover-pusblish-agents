"""Brand routing between Notion Canal values and Metricool blogs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from metricool_sync_posts.metricool.channels import (
    canal_labels,
    label_is_colombia_tech_channel,
    label_is_ig_nico,
)
from metricool_sync_posts.metricool.client import FORBIDDEN_BLOG_IDS

COLOMBIA_TECH_KEY = "colombia_tech"
IG_NICO_KEY = "ig_nico"
MIXED_KEY = "mixed"
NONE_KEY = "none"

COLOMBIA_TECH_BLOG_ID = "5822365"
IG_NICO_BLOG_ID_DEFAULT = "7412927"
IG_NICO_START_DATE_DEFAULT = "2026-12-22"

COLOMBIA_TECH_FALLBACK_NETWORKS = frozenset({"instagram", "tiktok", "youtube"})
IG_NICO_FALLBACK_NETWORKS = frozenset({"instagram"})


@dataclass(frozen=True)
class Brand:
    """One Metricool blog this pipeline is allowed to publish to."""

    key: str
    name: str
    blog_id: str
    instagram_only: bool
    fallback_networks: frozenset[str]


def colombia_tech_brand(blog_id: str) -> Brand:
    return Brand(
        key=COLOMBIA_TECH_KEY,
        name="Colombia Tech",
        blog_id=str(blog_id).strip(),
        instagram_only=False,
        fallback_networks=COLOMBIA_TECH_FALLBACK_NETWORKS,
    )


def ig_nico_brand(blog_id: str) -> Brand:
    return Brand(
        key=IG_NICO_KEY,
        name="IG Nico",
        blog_id=str(blog_id).strip(),
        instagram_only=True,
        fallback_networks=IG_NICO_FALLBACK_NETWORKS,
    )


def configured_ig_nico_blog_id(settings) -> str | None:
    """IG Nico blog id, or None when the brand is disabled (blank/unset after strip)."""
    raw = getattr(settings, "metricool_ig_nico_blog_id", None)
    if raw is None:
        return IG_NICO_BLOG_ID_DEFAULT
    value = str(raw).strip()
    return value or None


def ig_nico_enabled(settings) -> bool:
    return configured_ig_nico_blog_id(settings) is not None


def enabled_brands(settings) -> list[Brand]:
    """Colombia Tech always; IG Nico when its blog id is set."""
    brands = [colombia_tech_brand(settings.metricool_blog_id)]
    nico_id = configured_ig_nico_blog_id(settings)
    if nico_id:
        brands.append(ig_nico_brand(nico_id))
    return brands


def brand_by_key(settings, key: str) -> Brand | None:
    for brand in enabled_brands(settings):
        if brand.key == key:
            return brand
    return None


def assert_blog_allowed(blog_id: str, *, label: str) -> str:
    """Refuse María José / Nicolás LinkedIn blogs and empty ids."""
    value = str(blog_id or "").strip()
    if not value:
        raise RuntimeError(f"Refusing empty Metricool blogId for {label}.")
    if value in FORBIDDEN_BLOG_IDS:
        raise RuntimeError(
            f"Refusing Metricool blogId {value} for {label}. "
            "This pipeline only uses Colombia Tech (5822365) and IG Nico (7412927). "
            "Do not use 7255578 or 7272512."
        )
    return value


def validate_brand_settings(settings) -> None:
    """Fail closed when a configured blog is forbidden or the two brands collide."""
    ct = assert_blog_allowed(settings.metricool_blog_id, label="Colombia Tech")
    nico = configured_ig_nico_blog_id(settings)
    if nico is None:
        return
    nico = assert_blog_allowed(nico, label="IG Nico")
    if nico == ct:
        raise RuntimeError(
            f"IG Nico blogId {nico} must not match Colombia Tech blogId {ct}."
        )


def row_has_ig_nico(row) -> bool:
    return any(label_is_ig_nico(label) for label in canal_labels(row))


def row_has_colombia_tech_channel(row) -> bool:
    return any(label_is_colombia_tech_channel(label) for label in canal_labels(row))


def row_is_mixed_brands(row) -> bool:
    """True when one Notion row names both IG Nico and a Colombia Tech channel."""
    return row_has_ig_nico(row) and row_has_colombia_tech_channel(row)


def classify_row_brand(row) -> str:
    """Return colombia_tech, ig_nico, mixed, or none."""
    labels = canal_labels(row)
    if not labels:
        return COLOMBIA_TECH_KEY
    nico = any(label_is_ig_nico(label) for label in labels)
    ct = any(label_is_colombia_tech_channel(label) for label in labels)
    if nico and ct:
        return MIXED_KEY
    if nico:
        return IG_NICO_KEY
    return COLOMBIA_TECH_KEY


def parse_ig_nico_start_date(settings) -> date:
    raw = str(getattr(settings, "ig_nico_start_date", IG_NICO_START_DATE_DEFAULT) or "").strip()
    if not raw:
        raw = IG_NICO_START_DATE_DEFAULT
    return date.fromisoformat(raw)


def publication_local_date(publication, tz_name: str) -> date | None:
    if publication is None:
        return None
    if isinstance(publication, datetime):
        if publication.tzinfo is None:
            local = publication.replace(tzinfo=ZoneInfo(tz_name))
        else:
            local = publication.astimezone(ZoneInfo(tz_name))
        return local.date()
    if isinstance(publication, date):
        return publication
    return None


def ig_nico_before_cutoff(row, settings) -> bool:
    """True when an IG Nico piece is dated before the automation start date.

    Missing Publicación is not treated as before the cutoff: the usual
    missing-date skip still applies.
    """
    local = publication_local_date(getattr(row, "publication", None), settings.timezone)
    if local is None:
        return False
    return local < parse_ig_nico_start_date(settings)


def restrict_networks_for_brand(brand: Brand, networks: frozenset[str]) -> frozenset[str]:
    if brand.instagram_only:
        kept = frozenset(net for net in networks if net == "instagram")
        return kept or brand.fallback_networks
    return networks
