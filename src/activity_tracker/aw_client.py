"""REST client for the local ActivityWatch server API (/api/0)."""

from __future__ import annotations

from datetime import datetime, timezone

import httpx
from pydantic import BaseModel, Field

from activity_tracker.models import BucketInfo, RawEvent, ensure_utc


class ActivityWatchError(RuntimeError):
    """Raised when the local ActivityWatch API is unreachable or returns invalid data."""


class DiscoveredBuckets(BaseModel):
    """Buckets grouped by ActivityWatch watcher type."""

    window_buckets: list[BucketInfo] = Field(default_factory=list)
    afk_buckets: list[BucketInfo] = Field(default_factory=list)
    web_buckets: list[BucketInfo] = Field(default_factory=list)
    other_buckets: list[BucketInfo] = Field(default_factory=list)


def _format_aw_iso(dt: datetime) -> str:
    return ensure_utc(dt).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _sort_buckets_recency(buckets: list[BucketInfo]) -> list[BucketInfo]:
    min_dt = datetime.min.replace(tzinfo=timezone.utc)
    return sorted(
        buckets,
        key=lambda b: (b.last_updated or b.created or min_dt, b.id),
        reverse=True,
    )


class ActivityWatchClient:
    """Thin synchronous client for querying local ActivityWatch buckets and events."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:5600",
        timeout_sec: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.strip().rstrip("/")
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout_sec,
            transport=transport,
        )

    def __enter__(self) -> ActivityWatchClient:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def list_buckets(self) -> dict[str, BucketInfo]:
        """Fetch all buckets from GET /api/0/buckets/."""
        try:
            response = self._client.get("/api/0/buckets/")
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPError as exc:
            raise ActivityWatchError(
                f"ActivityWatch unter {self.base_url} nicht erreichbar: {exc}"
            ) from exc
        except ValueError as exc:
            raise ActivityWatchError(
                f"Ungültige JSON-Antwort von {self.base_url}/api/0/buckets/: {exc}"
            ) from exc

        if not isinstance(payload, dict):
            raise ActivityWatchError("Unerwartetes Bucket-Antwortformat (kein JSON-Objekt).")

        buckets: dict[str, BucketInfo] = {}
        for bucket_id, raw_meta in payload.items():
            if not isinstance(raw_meta, dict):
                continue
            merged = dict(raw_meta)
            merged.setdefault("id", bucket_id)
            buckets[bucket_id] = BucketInfo.model_validate(merged)
        return buckets

    def discover_buckets(self) -> DiscoveredBuckets:
        """Group available buckets by type ('currentwindow', 'afkstatus', 'web.tab.current')."""
        all_buckets = self.list_buckets()
        window: list[BucketInfo] = []
        afk: list[BucketInfo] = []
        web: list[BucketInfo] = []
        other: list[BucketInfo] = []

        for bucket in all_buckets.values():
            if bucket.type == "currentwindow":
                window.append(bucket)
            elif bucket.type == "afkstatus":
                afk.append(bucket)
            elif bucket.type == "web.tab.current":
                web.append(bucket)
            else:
                other.append(bucket)

        return DiscoveredBuckets(
            window_buckets=_sort_buckets_recency(window),
            afk_buckets=_sort_buckets_recency(afk),
            web_buckets=_sort_buckets_recency(web),
            other_buckets=_sort_buckets_recency(other),
        )

    def get_events(
        self,
        bucket_id: str,
        start: datetime,
        end: datetime,
        limit: int = -1,
    ) -> list[RawEvent]:
        """Fetch events for a bucket in [start, end] from ActivityWatch."""
        params: dict[str, str | int] = {
            "start": _format_aw_iso(start),
            "end": _format_aw_iso(end),
            "limit": limit,
        }
        try:
            response = self._client.get(f"/api/0/buckets/{bucket_id}/events", params=params)
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPError as exc:
            raise ActivityWatchError(
                f"Fehler beim Abrufen der Events für Bucket {bucket_id!r}: {exc}"
            ) from exc
        except ValueError as exc:
            raise ActivityWatchError(
                f"Ungültige Event-JSON-Antwort für Bucket {bucket_id!r}: {exc}"
            ) from exc

        if not isinstance(payload, list):
            raise ActivityWatchError(
                f"Unerwartetes Event-Format für Bucket {bucket_id!r} (keine Liste)."
            )

        return [RawEvent.model_validate(item) for item in payload]

    def fetch_window_and_afk_and_web(
        self,
        start: datetime,
        end: datetime,
    ) -> tuple[DiscoveredBuckets, list[RawEvent], list[RawEvent], dict[str, list[RawEvent]]]:
        """Discover buckets and load window, AFK, and all web watcher events."""
        discovered = self.discover_buckets()

        window_events: list[RawEvent] = []
        for bucket in discovered.window_buckets:
            evs = self.get_events(bucket.id, start=start, end=end)
            if evs:
                window_events = evs
                break

        afk_events: list[RawEvent] = []
        for bucket in discovered.afk_buckets:
            evs = self.get_events(bucket.id, start=start, end=end)
            if evs:
                afk_events = evs
                break

        web_events: dict[str, list[RawEvent]] = {}
        for bucket in discovered.web_buckets:
            web_events[bucket.id] = self.get_events(bucket.id, start=start, end=end)

        return discovered, window_events, afk_events, web_events
