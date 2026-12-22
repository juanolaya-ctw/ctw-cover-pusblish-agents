"""IG Nico brand routing, isolation, cutoff, mixed-channel skip, and covers."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from metricool_sync_posts.cli import validate_env
from metricool_sync_posts.config import Settings
from metricool_sync_posts.jobs.confirm_published import run_confirm_published
from metricool_sync_posts.jobs.schedule import run_schedule
from metricool_sync_posts.jobs.sync_dates import run_sync_dates
from metricool_sync_posts.metricool.brands import (
    classify_row_brand,
    configured_ig_nico_blog_id,
    ig_nico_before_cutoff,
)
from metricool_sync_posts.metricool.channels import plan_canals
from metricool_sync_posts.metricool.client import FORBIDDEN_BLOG_IDS, MetricoolClient

TZ = "America/Bogota"
BOG = ZoneInfo(TZ)
NOW = datetime(2026, 12, 22, 10, 0, tzinfo=BOG)
CT_BLOG = "5822365"
NICO_BLOG = "7412927"
COVER = "https://static.metricool.com/video/1/202612/cover.jpg"
JPEG = b"\xff\xd8\xffcover"


def _settings(tmp_path, **extra):
    data = dict(
        NOTION_TOKEN="x",
        NOTION_DATABASE_ID="y",
        METRICOOL_USER_TOKEN="z",
        METRICOOL_USER_ID="1",
        METRICOOL_BLOG_ID=CT_BLOG,
        METRICOOL_IG_NICO_BLOG_ID=NICO_BLOG,
        IG_NICO_START_DATE="2026-12-22",
        ENABLE_SCHEDULE=True,
        TIMEZONE=TZ,
        MEDIA_WORK_DIR=tmp_path / "media",
        SLACK_DEDUPE_FILE=tmp_path / "slack.json",
        REQUIRE_COVER_FOR_SCHEDULE=False,
        SCHEDULE_MAX_PER_RUN=10,
    )
    data.update(extra)
    return Settings(**data)


def _row(**overrides):
    base = dict(
        page_id="3f299829-d217-81cf-83ee-e66e8ef5139b",
        url="https://notion.so/row",
        channel="Instagram",
        channels=["Instagram"],
        title="Pieza CT",
        cover_text="Hook publico",
        caption="caption de colombia tech para esta semana de diciembre",
        final_file_url="https://cdn.example/video.mp4",
        content_type="Piezas estática",
        publication=datetime(2026, 12, 23, 15, 0, tzinfo=BOG),
        miniatura_url=None,
        status="Aprobado - Edición Final",
        metricool_id=None,
        metricool_uuid=None,
        protagonistas="",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _nico_row(**overrides):
    data = dict(
        page_id="3f399829-d217-81cf-83ee-e66e8ef5139c",
        url="https://notion.so/nico",
        channel="IG Nico",
        channels=["IG Nico"],
        title="Pieza Nico",
        caption="caption de nicolas cruz para instagram de diciembre",
        content_type="Reels",
    )
    data.update(overrides)
    return _row(**data)


def _post(post_id, text, when, *, network="instagram", status="PENDING", uuid=None):
    return {
        "id": post_id,
        "uuid": uuid or f"uuid-{post_id}",
        "text": text,
        "publicationDate": {"dateTime": when, "timezone": TZ},
        "providers": [{"network": network, "status": status}],
        "instagramData": {"type": "REEL", "autoPublish": True},
    }


def _brand_clients(*, ct_posts=None, nico_posts=None):
    ct = MagicMock()
    nico = MagicMock()
    ct.get_scheduled_posts.return_value = list(ct_posts or [])
    nico.get_scheduled_posts.return_value = list(nico_posts or [])
    ct.create_scheduled_post.return_value = {"id": 101, "uuid": "ct-uuid"}
    nico.create_scheduled_post.return_value = {"id": 202, "uuid": "nico-uuid"}
    ct.get_simple_profiles.return_value = [
        {
            "id": 5822365,
            "instagram": "colombiatechoficial",
            "tiktok": "colombiatechweek",
            "youtube": "ColombiaTech",
        }
    ]
    nico.get_simple_profiles.return_value = [
        {"id": 7412927, "instagram": "nicolascruzf"},
    ]
    created_blogs: list[str] = []

    def factory(settings, blog_id=None):
        blog = str(blog_id or settings.metricool_blog_id)
        created_blogs.append(blog)
        if blog == NICO_BLOG:
            return nico
        if blog == CT_BLOG:
            return ct
        raise AssertionError(f"unexpected blog {blog}")

    return factory, ct, nico, created_blogs


def _run_schedule(tmp_path, rows, *, ct_posts=None, nico_posts=None, dry=False, **settings_kw):
    settings = _settings(tmp_path, **settings_kw)
    notion = MagicMock()
    notion.fetch_approved_current_week.return_value = rows
    notion.fetch_linked_in_window.return_value = []
    factory, ct, nico, blogs = _brand_clients(ct_posts=ct_posts, nico_posts=nico_posts)
    with (
        patch("metricool_sync_posts.jobs.schedule.NotionRepository", return_value=notion),
        patch("metricool_sync_posts.jobs.schedule.MetricoolClient", side_effect=factory),
        patch("metricool_sync_posts.jobs.schedule.now_in", return_value=NOW),
        patch(
            "metricool_sync_posts.jobs.schedule.prepare_media_urls_for_metricool",
            return_value=["https://cdn.example/video.mp4"],
        ) as media,
        patch("metricool_sync_posts.jobs.schedule.notify_slack") as slack,
        patch(
            "metricool_sync_posts.cover.reel.resolve_instagram_reel_cover",
            return_value=SimpleNamespace(cover_url=None, skip_reason=None, skip_message=None),
        ),
    ):
        stats = run_schedule(settings=settings, dry_run=dry)
    return stats, notion, ct, nico, media, slack, blogs


def test_classify_ig_nico_and_mixed_rows():
    assert classify_row_brand(_nico_row()) == "ig_nico"
    assert classify_row_brand(_row()) == "colombia_tech"
    mixed = _row(channel="IG Nico, Instagram", channels=["IG Nico", "Instagram"])
    assert classify_row_brand(mixed) == "mixed"
    joined = _row(channel="IG Nico, Canal Ig", channels=None)
    assert classify_row_brand(joined) == "mixed"
    assert plan_canals(["IG Nico"]).networks == ("instagram",)
    assert plan_canals(["IG Nico", "TikTok"]).mixed_brands is True


def test_ig_nico_blog_id_defaults_and_blank_disables(tmp_path):
    settings = _settings(tmp_path)
    assert configured_ig_nico_blog_id(settings) == NICO_BLOG
    disabled = _settings(tmp_path, METRICOOL_IG_NICO_BLOG_ID="")
    assert configured_ig_nico_blog_id(disabled) is None


def test_schedule_routes_each_brand_to_its_blog(tmp_path):
    ct = _row()
    nico = _nico_row()
    stats, notion, ct_client, nico_client, _media, _slack, blogs = _run_schedule(
        tmp_path, [ct, nico], dry=False
    )
    assert stats["scheduled"] == 2
    assert stats["errors"] == 0
    assert CT_BLOG in blogs and NICO_BLOG in blogs
    ct_client.create_scheduled_post.assert_called_once()
    nico_client.create_scheduled_post.assert_called_once()
    nico_body = nico_client.create_scheduled_post.call_args.args[0]
    assert nico_body["providers"] == [{"network": "instagram"}]
    assert "tiktokData" not in nico_body
    assert "youtubeData" not in nico_body
    marked = {call.args[0] for call in notion.set_status.call_args_list}
    assert marked == {ct.page_id, nico.page_id}


def test_slot_conflict_does_not_cross_brands(tmp_path):
    when = datetime(2026, 12, 23, 15, 0, tzinfo=BOG)
    ct = _row(publication=when, content_type="Reels")
    nico = _nico_row(publication=when)
    ct_occupant = _post(
        11,
        "otra pieza de colombia tech en el mismo horario de instagram",
        "2026-12-23T15:00:00",
    )
    stats, _notion, ct_client, nico_client, _media, slack, _blogs = _run_schedule(
        tmp_path,
        [ct, nico],
        ct_posts=[ct_occupant],
        nico_posts=[],
        dry=False,
    )
    # CT clashes with its own occupant. IG Nico's empty planner is free.
    assert stats["scheduled"] == 1
    ct_client.create_scheduled_post.assert_not_called()
    nico_client.create_scheduled_post.assert_called_once()
    reasons = [call.kwargs["reason"] for call in slack.call_args_list]
    assert "slot_conflict" in reasons


def test_same_caption_on_the_other_brand_is_not_a_duplicate(tmp_path):
    caption = "el mismo texto no debe cruzar de colombia tech a ig nico"
    ct = _row(caption=caption, content_type="Reels")
    nico_post = _post(77, caption, "2026-12-23T15:00:00")
    stats, notion, ct_client, nico_client, _media, _slack, _blogs = _run_schedule(
        tmp_path,
        [ct],
        ct_posts=[],
        nico_posts=[nico_post],
        dry=False,
    )
    assert stats["scheduled"] == 1
    assert stats["reconciled"] == 0
    ct_client.create_scheduled_post.assert_called_once()
    nico_client.create_scheduled_post.assert_not_called()
    notion.set_status.assert_called_once()


def test_mixed_channel_row_is_skipped_with_slack(tmp_path):
    mixed = _row(
        page_id="3f499829-d217-81cf-83ee-e66e8ef5139d",
        channel="IG Nico, Instagram",
        channels=["IG Nico", "Instagram"],
    )
    stats, notion, ct_client, nico_client, media, slack, _blogs = _run_schedule(
        tmp_path, [mixed], dry=False
    )
    assert stats["scheduled"] == 0
    assert stats["queried"] == 0
    media.assert_not_called()
    ct_client.create_scheduled_post.assert_not_called()
    nico_client.create_scheduled_post.assert_not_called()
    notion.set_status.assert_not_called()
    assert slack.call_args.kwargs["reason"] == "mixed_brand_channels"
    assert "mezcla IG Nico" in slack.call_args.kwargs["message"]


def test_ig_nico_before_cutoff_skips_without_past_due_alert(tmp_path):
    old = _nico_row(publication=datetime(2026, 12, 21, 15, 0, tzinfo=BOG))
    stats, notion, _ct, nico_client, media, slack, _blogs = _run_schedule(
        tmp_path, [old], dry=False
    )
    assert ig_nico_before_cutoff(old, _settings(tmp_path)) is True
    assert stats["scheduled"] == 0
    assert stats["queried"] == 0
    media.assert_not_called()
    nico_client.create_scheduled_post.assert_not_called()
    notion.set_status.assert_not_called()
    reasons = [call.kwargs.get("reason") for call in slack.call_args_list]
    assert "past_publication_date" not in reasons
    assert slack.call_args_list == []


def test_ig_nico_on_cutoff_date_is_scheduled(tmp_path):
    row = _nico_row(publication=datetime(2026, 12, 22, 18, 0, tzinfo=BOG))
    stats, _notion, _ct, nico_client, _media, _slack, _blogs = _run_schedule(
        tmp_path, [row], dry=False
    )
    assert stats["scheduled"] == 1
    nico_client.create_scheduled_post.assert_called_once()


def test_blank_ig_nico_blog_disables_the_brand(tmp_path):
    row = _nico_row()
    stats, _notion, ct_client, nico_client, media, _slack, blogs = _run_schedule(
        tmp_path,
        [row],
        dry=False,
        METRICOOL_IG_NICO_BLOG_ID="",
    )
    assert NICO_BLOG not in blogs
    assert stats["scheduled"] == 0
    media.assert_not_called()
    ct_client.create_scheduled_post.assert_not_called()
    nico_client.create_scheduled_post.assert_not_called()


def test_cli_exclude_channel_ig_nico_still_skips(tmp_path):
    settings = _settings(tmp_path)
    notion = MagicMock()
    notion.fetch_approved_current_week.return_value = [_nico_row()]
    notion.fetch_linked_in_window.return_value = []
    factory, _ct, nico_client, _blogs = _brand_clients()
    with (
        patch("metricool_sync_posts.jobs.schedule.NotionRepository", return_value=notion),
        patch("metricool_sync_posts.jobs.schedule.MetricoolClient", side_effect=factory),
        patch("metricool_sync_posts.jobs.schedule.now_in", return_value=NOW),
        patch(
            "metricool_sync_posts.jobs.schedule.prepare_media_urls_for_metricool",
            return_value=["https://cdn.example/video.mp4"],
        ) as media,
        patch("metricool_sync_posts.jobs.schedule.notify_slack"),
    ):
        stats = run_schedule(
            settings=settings,
            dry_run=False,
            exclude_channels=frozenset({"IG Nico"}),
        )
    assert stats["scheduled"] == 0
    media.assert_not_called()
    nico_client.create_scheduled_post.assert_not_called()


def test_ig_nico_reel_uses_the_same_cover_flow(tmp_path):
    settings = _settings(
        tmp_path,
        REQUIRE_COVER_FOR_SCHEDULE=True,
        CTW_COVER_AGENT_PATH=str(tmp_path / "cover-agent"),
    )
    row = _nico_row()
    notion = MagicMock()
    notion.fetch_approved_current_week.return_value = [row]
    notion.fetch_linked_in_window.return_value = []
    factory, _ct, nico_client, _blogs = _brand_clients()

    def prepare(_settings, task_row, dry_run=False):
        assert task_row.page_id == row.page_id
        assert dry_run is False
        return {
            "ready": True,
            "cover_bytes": b"\x89PNG-cover",
            "source": "drive",
            "message": "ok",
        }

    with (
        patch("metricool_sync_posts.jobs.schedule.NotionRepository", return_value=notion),
        patch("metricool_sync_posts.jobs.schedule.MetricoolClient", side_effect=factory),
        patch("metricool_sync_posts.jobs.schedule.now_in", return_value=NOW),
        patch(
            "metricool_sync_posts.jobs.schedule.prepare_media_urls_for_metricool",
            return_value=["https://cdn.example/video.mp4"],
        ),
        patch("metricool_sync_posts.jobs.schedule.notify_slack"),
        patch(
            "metricool_sync_posts.cover.reel.prepare_cover_for_publish_task",
            side_effect=prepare,
        ) as prepare_mock,
        patch("metricool_sync_posts.cover.attach.cover_png_to_jpeg", return_value=JPEG),
        patch("metricool_sync_posts.cover.attach.host_cover_jpeg", return_value=COVER),
    ):
        stats = run_schedule(settings=settings, dry_run=False)
    assert stats["scheduled"] == 1
    prepare_mock.assert_called_once()
    body = nico_client.create_scheduled_post.call_args.args[0]
    assert body["videoThumbnailUrl"] == COVER
    assert body["instagramData"]["type"] == "REEL"


def _programado(row):
    row.status = "Programado"
    return row


def test_confirm_published_matches_only_the_row_brand(tmp_path):
    caption = "caption compartido que no debe confirmar la otra marca"
    ct = _programado(_row(caption=caption, content_type="Reels"))
    nico = _programado(_nico_row(caption=caption))
    ct_post = _post(1, caption, "2026-12-23T15:00:00", status="PUBLISHED")
    nico_post = _post(2, caption, "2026-12-23T15:00:00", status="PUBLISHED")
    settings = _settings(tmp_path)
    notion = MagicMock()
    notion.fetch_scheduled_in_window.return_value = [ct, nico]
    factory, ct_client, nico_client, _blogs = _brand_clients(
        ct_posts=[ct_post], nico_posts=[nico_post]
    )
    with (
        patch(
            "metricool_sync_posts.jobs.confirm_published.NotionRepository",
            return_value=notion,
        ),
        patch(
            "metricool_sync_posts.jobs.confirm_published.MetricoolClient",
            side_effect=factory,
        ),
        patch("metricool_sync_posts.jobs.confirm_published.now_in", return_value=NOW),
        patch("metricool_sync_posts.slack.notify.httpx.post"),
    ):
        stats = run_confirm_published(settings=settings, dry_run=False)
    assert stats["published"] == 2
    marked = {call.args[0] for call in notion.set_status.call_args_list}
    assert marked == {ct.page_id, nico.page_id}
    ct_client.get_scheduled_posts.assert_called()
    nico_client.get_scheduled_posts.assert_called()


def test_confirm_does_not_use_the_other_brand_post(tmp_path):
    caption = "solo existe en el blog de ig nico y colombia tech no debe marcarlo"
    ct = _programado(_row(caption=caption, content_type="Reels"))
    nico_post = _post(9, caption, "2026-12-23T15:00:00", status="PUBLISHED")
    settings = _settings(tmp_path, SLACK_WEBHOOK_URL="https://hooks.slack.test/x")
    notion = MagicMock()
    notion.fetch_scheduled_in_window.return_value = [ct]
    factory, _ct_client, _nico_client, _blogs = _brand_clients(
        ct_posts=[], nico_posts=[nico_post]
    )
    with (
        patch(
            "metricool_sync_posts.jobs.confirm_published.NotionRepository",
            return_value=notion,
        ),
        patch(
            "metricool_sync_posts.jobs.confirm_published.MetricoolClient",
            side_effect=factory,
        ),
        patch("metricool_sync_posts.jobs.confirm_published.now_in", return_value=NOW),
        patch("metricool_sync_posts.slack.notify.httpx.post") as slack_post,
    ):
        slack_post.return_value.status_code = 200
        stats = run_confirm_published(settings=settings, dry_run=False)
    assert stats["published"] == 0
    notion.set_status.assert_not_called()


def test_confirm_skips_old_ig_nico_without_missing_alert(tmp_path):
    old = _programado(
        _nico_row(publication=datetime(2026, 12, 20, 12, 0, tzinfo=BOG))
    )
    settings = _settings(tmp_path, SLACK_WEBHOOK_URL="https://hooks.slack.test/x")
    notion = MagicMock()
    notion.fetch_scheduled_in_window.return_value = [old]
    factory, _ct, _nico, _blogs = _brand_clients()
    with (
        patch(
            "metricool_sync_posts.jobs.confirm_published.NotionRepository",
            return_value=notion,
        ),
        patch(
            "metricool_sync_posts.jobs.confirm_published.MetricoolClient",
            side_effect=factory,
        ),
        patch("metricool_sync_posts.jobs.confirm_published.now_in", return_value=NOW),
        patch("metricool_sync_posts.slack.notify.httpx.post") as slack_post,
    ):
        stats = run_confirm_published(settings=settings, dry_run=False)
    assert stats["skipped"] == 1
    assert stats.get("missing", 0) == 0
    notion.set_status.assert_not_called()
    slack_post.assert_not_called()


def test_sync_dates_updates_only_the_row_brand(tmp_path):
    caption = "pieza de nico cuya hora en notion ya no coincide con metricool"
    nico = _programado(
        _nico_row(
            caption=caption,
            publication=datetime(2026, 12, 23, 12, 0, tzinfo=BOG),
        )
    )
    nico_post = _post(610, caption, "2026-12-23T15:00:00", uuid="nico-sync")
    ct_post = _post(611, caption, "2026-12-23T15:00:00", uuid="ct-sync")
    settings = _settings(tmp_path)
    notion = MagicMock()
    notion.fetch_scheduled_in_window.return_value = [nico]
    factory, ct_client, nico_client, _blogs = _brand_clients(
        ct_posts=[ct_post], nico_posts=[nico_post]
    )
    with (
        patch("metricool_sync_posts.jobs.sync_dates.NotionRepository", return_value=notion),
        patch("metricool_sync_posts.jobs.sync_dates.MetricoolClient", side_effect=factory),
        patch("metricool_sync_posts.jobs.sync_dates.now_in", return_value=NOW),
    ):
        stats = run_sync_dates(settings=settings, dry_run=False)
    assert stats["updated"] == 1
    nico_client.update_scheduled_post.assert_called_once()
    ct_client.update_scheduled_post.assert_not_called()
    assert nico_client.update_scheduled_post.call_args.args[0] == "610"


def test_sync_dates_does_not_move_the_other_brand(tmp_path):
    caption = "colombia tech no debe mover el post de ig nico aunque el texto coincida"
    ct = _programado(
        _row(
            caption=caption,
            content_type="Reels",
            publication=datetime(2026, 12, 23, 12, 0, tzinfo=BOG),
        )
    )
    nico_post = _post(700, caption, "2026-12-23T15:00:00")
    settings = _settings(tmp_path)
    notion = MagicMock()
    notion.fetch_scheduled_in_window.return_value = [ct]
    factory, ct_client, nico_client, _blogs = _brand_clients(
        ct_posts=[], nico_posts=[nico_post]
    )
    with (
        patch("metricool_sync_posts.jobs.sync_dates.NotionRepository", return_value=notion),
        patch("metricool_sync_posts.jobs.sync_dates.MetricoolClient", side_effect=factory),
        patch("metricool_sync_posts.jobs.sync_dates.now_in", return_value=NOW),
    ):
        stats = run_sync_dates(settings=settings, dry_run=False)
    assert stats["updated"] == 0
    ct_client.update_scheduled_post.assert_not_called()
    nico_client.update_scheduled_post.assert_not_called()


@pytest.mark.parametrize("blog_id", sorted(FORBIDDEN_BLOG_IDS))
def test_forbidden_blogs_stay_blocked(tmp_path, blog_id):
    with pytest.raises(RuntimeError, match="5822365"):
        MetricoolClient(_settings(tmp_path), blog_id=blog_id)
    with pytest.raises(RuntimeError, match="5822365"):
        MetricoolClient(_settings(tmp_path, METRICOOL_BLOG_ID=blog_id))
    settings = _settings(tmp_path, METRICOOL_IG_NICO_BLOG_ID=blog_id)
    assert validate_env._check_placeholders(settings) is False


def test_nico_client_uses_7412927(tmp_path):
    client = MetricoolClient(_settings(tmp_path), blog_id=NICO_BLOG)
    try:
        assert client.blog_id == NICO_BLOG
        assert client._params()["blogId"] == NICO_BLOG
    finally:
        client.close()


def test_validate_env_rejects_forbidden_ct_blog(tmp_path):
    settings = _settings(Path("/tmp/ctw-ig-nico-validate"), METRICOOL_BLOG_ID="7255578")
    assert validate_env._check_placeholders(settings) is False
