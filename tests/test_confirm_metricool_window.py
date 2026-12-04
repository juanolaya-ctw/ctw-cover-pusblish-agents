"""Confirm must load the same dates from Metricool that it reads from Notion.

On 2026-12-04 at 14:16 Bogotá the sync scheduled pieces for Dec 7–10. Confirm
then asked Metricool only through the next day, so those posts looked missing
and the alert said to send them back to Aprobado.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from metricool_sync_posts.config import Settings
from metricool_sync_posts.jobs.common import metricool_fetch_window_for_confirm
from metricool_sync_posts.jobs.confirm_published import run_confirm_published
from metricool_sync_posts.metricool.matching import post_publication_datetime
from metricool_sync_posts.timeutil import publication_window

TZ = "America/Bogota"
BOG = ZoneInfo(TZ)
# The incident clock: 4 Dec 2026, 2:16 PM Bogotá.
NOW = datetime(2026, 12, 4, 14, 16, tzinfo=BOG)
FUTURE_AT = datetime(2026, 12, 7, 15, 0, tzinfo=BOG)
PAST_MISSING_AT = datetime(2026, 12, 2, 10, 0, tzinfo=BOG)
PAST_PUBLISHED_AT = datetime(2026, 12, 3, 12, 0, tzinfo=BOG)
OUTSIDE_AT = datetime(2026, 12, 20, 11, 0, tzinfo=BOG)

FUTURE_TITLE = "Pieza del 7 de diciembre"
PAST_TITLE = "Pieza pasada sin post"
PUBLISHED_TITLE = "Pieza ya publicada"
OUTSIDE_TITLE = "Pieza fuera de la ventana"

FUTURE_CAPTION = (
    "pieza programada para el siete de diciembre que ya esta en metricool con este texto"
)
PAST_CAPTION = (
    "pieza de hace dos dias que nunca llego a metricool y debe seguir avisando falta"
)
PUBLISHED_CAPTION = (
    "pieza de ayer que metricool ya marco como publicada y notion debe pasar a publicado"
)
OUTSIDE_CAPTION = (
    "pieza muy adelante cuya fecha no entra en la ventana que confirm le pide a metricool"
)


def _settings(tmp_path) -> Settings:
    return Settings(
        NOTION_TOKEN="x",
        NOTION_DATABASE_ID="y",
        METRICOOL_USER_TOKEN="z",
        METRICOOL_USER_ID="1",
        METRICOOL_BLOG_ID="5822365",
        TIMEZONE=TZ,
        MEDIA_WORK_DIR=tmp_path / "media",
        SLACK_DEDUPE_FILE=tmp_path / "slack.json",
        SLACK_WEBHOOK_URL="https://hooks.slack.test/confirm-window",
        REQUIRE_COVER_FOR_SCHEDULE=False,
    )


def _row(page_id: str, title: str, caption: str, when: datetime):
    return SimpleNamespace(
        page_id=page_id,
        url=f"https://www.notion.so/{page_id}",
        channel="Instagram",
        title=title,
        caption=caption,
        publication=when,
        status="Programado",
        metricool_id=None,
        metricool_uuid=None,
    )


def _post(post_id: int, text: str, when: datetime, status: str) -> dict:
    return {
        "id": post_id,
        "uuid": f"uuid-{post_id}",
        "text": text,
        "publicationDate": {
            "dateTime": when.strftime("%Y-%m-%dT%H:%M:%S"),
            "timezone": TZ,
        },
        "providers": [{"network": "instagram", "status": status}],
    }


def _posts_inside_window(catalog: list[dict]):
    """Stand in for Metricool: return only posts whose date was requested."""

    def _fetch(start, end, extended_range=True):
        assert extended_range is True
        kept = []
        for post in catalog:
            when = post_publication_datetime(post, TZ)
            if when is not None and start <= when <= end:
                kept.append(post)
        return kept

    return _fetch


def _run(tmp_path, rows, posts):
    settings = _settings(tmp_path)
    notion, metricool = MagicMock(), MagicMock()
    notion.fetch_scheduled_in_window.return_value = rows
    metricool.get_scheduled_posts.side_effect = _posts_inside_window(posts)
    with (
        patch(
            "metricool_sync_posts.jobs.confirm_published.NotionRepository",
            return_value=notion,
        ),
        patch(
            "metricool_sync_posts.jobs.confirm_published.MetricoolClient",
            return_value=metricool,
        ),
        patch("metricool_sync_posts.jobs.confirm_published.now_in", return_value=NOW),
        patch("metricool_sync_posts.slack.notify.httpx.post") as slack,
    ):
        slack.return_value.status_code = 200
        stats = run_confirm_published(settings=settings, dry_run=False)
    return stats, notion, metricool, slack


def _slack_text(slack) -> str:
    return "\n".join(call.kwargs["json"]["text"] for call in slack.call_args_list)


def test_confirm_fetch_window_matches_the_notion_query(tmp_path):
    settings = _settings(tmp_path)
    start, end = metricool_fetch_window_for_confirm(settings, now=NOW)
    assert (start, end) == publication_window(
        NOW.date(), TZ, settings.publication_window_days
    )
    # The old confirm window ended tomorrow afternoon, so Dec 7–10 were invisible.
    old_end = NOW + timedelta(days=1)
    assert FUTURE_AT > old_end
    assert datetime(2026, 12, 10, 18, 0, tzinfo=BOG) > old_end
    assert start <= FUTURE_AT <= end
    assert start <= datetime(2026, 12, 10, 18, 0, tzinfo=BOG) <= end
    assert start <= PAST_MISSING_AT <= end


def test_future_piece_in_metricool_is_not_flagged_and_past_gap_still_is(tmp_path):
    future = _row("page-future-dec7", FUTURE_TITLE, FUTURE_CAPTION, FUTURE_AT)
    missing = _row("page-past-missing", PAST_TITLE, PAST_CAPTION, PAST_MISSING_AT)
    published = _row(
        "page-past-published", PUBLISHED_TITLE, PUBLISHED_CAPTION, PAST_PUBLISHED_AT
    )
    posts = [
        _post(701, FUTURE_CAPTION, FUTURE_AT, "PENDING"),
        _post(702, PUBLISHED_CAPTION, PAST_PUBLISHED_AT, "PUBLISHED"),
    ]
    stats, notion, metricool, slack = _run(tmp_path, [future, missing, published], posts)

    fetched = metricool.get_scheduled_posts.call_args.args
    notion_window = notion.fetch_scheduled_in_window.call_args.args[:2]
    assert fetched[:2] == notion_window
    assert fetched[0] <= FUTURE_AT <= fetched[1]
    assert fetched[0] <= PAST_MISSING_AT <= fetched[1]
    # The +3 day post was inside the request, so the stand-in returned it.
    returned = metricool.get_scheduled_posts.side_effect(*fetched)
    assert any(post["id"] == 701 for post in returned)

    assert stats["pending"] == 1
    assert stats["missing"] == 1
    assert stats["published"] == 1
    notion.set_status.assert_called_once_with(
        "page-past-published", "Publicado", dry_run=False
    )

    text = _slack_text(slack)
    assert FUTURE_TITLE not in text
    assert "page-future-dec7" not in text
    assert "pasar la pieza a Aprobado con hora futura" not in text
    assert PAST_TITLE in text
    assert "no encontré ningún post en Metricool" in text
    assert "Aprobado - Edición Final" in text
    assert "hooks.slack" not in text


def test_piece_outside_the_fetched_window_is_not_reported_missing(tmp_path):
    outside = _row("page-outside", OUTSIDE_TITLE, OUTSIDE_CAPTION, OUTSIDE_AT)
    missing = _row("page-past-missing", PAST_TITLE, PAST_CAPTION, PAST_MISSING_AT)
    stats, notion, metricool, slack = _run(tmp_path, [outside, missing], [])

    start, end = metricool.get_scheduled_posts.call_args.args[:2]
    assert notion.fetch_scheduled_in_window.call_args.args[:2] == (start, end)
    assert start <= PAST_MISSING_AT <= end
    assert OUTSIDE_AT > end

    assert stats["missing"] == 1
    assert stats["published"] == 0
    notion.set_status.assert_not_called()
    text = _slack_text(slack)
    assert OUTSIDE_TITLE not in text
    assert "page-outside" not in text
    assert PAST_TITLE in text
    assert "no encontré ningún post en Metricool" in text
    assert "hooks.slack" not in text
