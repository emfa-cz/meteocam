"""
Unit coverage for the job-slug helpers behind the dashboard's public
snapshot URL (/<slug>).

Slug generation has several invariants that are easy to break and awkward to
exercise through HTTP: it must never produce a path the app itself serves, two
jobs must never end up with the same slug, and names with no usable ASCII still
need a working URL. Those are asserted directly here; the HTTP behaviour is
covered by the `dashboard` E2E scenario.
"""
import pytest

from backend.database import get_db, ensure_column
from backend.helpers.slug_helpers import (
    RESERVED_SLUGS,
    make_job_slug,
    slugify,
)


@pytest.fixture
def jobs_db(isolated_db):
    """An initialized jobs table whose rows already have API-assigned slugs.

    Mirrors what the jobs router does on create/import so the uniqueness and
    reserved-path logic is exercised against a realistic table.
    """
    with get_db() as conn:
        for name in ("Alpha", "Alpha", "storage", "Storage"):
            inserted = conn.execute(
                """
                INSERT INTO jobs (
                    name, url, stream_type, start_datetime, interval_seconds,
                    framerate, capture_path, naming_pattern, created_at, updated_at
                ) VALUES (?, 'http://example.invalid/s.jpg', 'http',
                          '2026-01-01T00:00:00+00:00', 60, 1, '', '{count}', ?, ?)
                """,
                (name, "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
            )
            conn.execute(
                "UPDATE jobs SET slug = ? WHERE id = ?",
                (make_job_slug(conn.cursor(), name, inserted.lastrowid), inserted.lastrowid),
            )
    return isolated_db


class TestSlugify:
    def test_lowercases_and_hyphenates(self):
        assert slugify("Front Yard") == "front-yard"

    def test_collapses_runs_of_separators(self):
        assert slugify("front   yard  cam") == "front-yard-cam"
        assert slugify("front---yard") == "front-yard"

    def test_strips_leading_and_trailing_separators(self):
        assert slugify("  ...Front Yard!  ") == "front-yard"

    def test_folds_accents_to_ascii(self):
        assert slugify("Café Münster") == "cafe-munster"
        assert slugify("Ångström") == "angstrom"

    def test_drops_symbols(self):
        assert slugify("Cam #3 (north)") == "cam-3-north"

    def test_returns_empty_when_nothing_usable_survives(self):
        assert slugify("!!!") == ""
        assert slugify("") == ""
        assert slugify(None) == ""

    def test_non_latin_script_has_no_ascii_fallback(self):
        # Handled by make_job_slug's job-<id> fallback, not by slugify.
        assert slugify("カメラ") == ""


class TestMakeJobSlug:
    def test_derives_slug_from_name(self, jobs_db):
        with get_db() as conn:
            assert make_job_slug(conn.cursor(), "Front Yard Cam", None) == "front-yard-cam"

    def test_disambiguates_colliding_names(self, jobs_db):
        with get_db() as conn:
            first = make_job_slug(conn.cursor(), "Front Yard", None)
            conn.execute(
                "INSERT INTO jobs (id, name, url, stream_type, start_datetime, interval_seconds,"
                " framerate, capture_path, naming_pattern, slug, created_at, updated_at)"
                " VALUES (99, 'Front Yard', 'http://e.invalid/s.jpg', 'http',"
                " '2026-01-01T00:00:00+00:00', 60, 1, '', '{count}', ?, ?, ?)",
                (first, "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
            )
            assert make_job_slug(conn.cursor(), "Front Yard", None) == "front-yard-2"

    def test_ignores_the_jobs_own_existing_slug(self, jobs_db):
        # Re-assigning a job's own slug must return the same value, not "-2".
        with get_db() as conn:
            row = conn.execute("SELECT id, slug FROM jobs WHERE slug = 'alpha'").fetchone()
            assert make_job_slug(conn.cursor(), "Alpha", row["id"]) == "alpha"

    def test_never_returns_a_reserved_app_path(self, jobs_db):
        with get_db() as conn:
            for reserved in sorted(RESERVED_SLUGS):
                slug = make_job_slug(conn.cursor(), reserved, None)
                assert slug not in RESERVED_SLUGS, f"{reserved!r} produced reserved slug {slug!r}"

    def test_falls_back_to_job_id_for_unusable_names(self, jobs_db):
        with get_db() as conn:
            assert make_job_slug(conn.cursor(), "カメラ", 7) == "job-7"

    def test_fallback_still_avoids_collisions(self, jobs_db):
        with get_db() as conn:
            # Two different jobs whose names slugify to nothing still get
            # distinct, deterministic slugs.
            assert make_job_slug(conn.cursor(), "カメラ", 7) == "job-7"
            assert make_job_slug(conn.cursor(), "!!!", 8) == "job-8"

            # Before a job row exists there is no id to key the fallback off, so
            # it has to dedupe against whatever slug is already taken.
            assert make_job_slug(conn.cursor(), "!!!", None) == "job"
            conn.execute(
                "INSERT INTO jobs (id, name, url, stream_type, start_datetime,"
                " interval_seconds, framerate, capture_path, naming_pattern, slug,"
                " created_at, updated_at)"
                " VALUES (99, 'symbols', 'http://e.invalid/s.jpg', 'http',"
                " '2026-01-01T00:00:00+00:00', 60, 1, '', '{count}', 'job', ?, ?)",
                ("2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
            )
            assert make_job_slug(conn.cursor(), "!!!", None) == "job-2"


class TestReservedSlugsCoverTheAppsOwnRoutes:
    """RESERVED_SLUGS is hand-maintained, so it can silently fall behind.

    `GET /{slug}` is registered ahead of the SPA catch-all, which means any
    single-segment path the app serves itself would be shadowed by a job with
    a matching slug. This walks the real route table so a future root route
    can't be added without also reserving its name.
    """

    def test_every_single_segment_get_route_is_reserved(self):
        from backend.app import app
        from backend.helpers.slug_helpers import RESERVED_SLUGS as reserved

        missing = set()
        for route in app.routes:
            path = getattr(route, "path", None)
            if path == "/{slug}":
                # Routes registered after this one are shadowed BY it; only
                # the ones before it need a reserved name.
                break
            if path is None:
                continue
            methods = getattr(route, "methods", None) or set()
            if "GET" not in methods:
                continue  # e.g. the StaticFiles mount, which has no methods
            segment = path.lstrip("/")
            if not segment or "/" in segment:
                continue  # "/" itself, or a nested/parametrised path
            if segment not in reserved:
                missing.add(segment)

        assert not missing, (
            "these root paths are served by the app but aren't reserved, so a job "
            f"slugged with one of those names would shadow them: {sorted(missing)}"
        )


class TestSnapshotPublic:
    def test_ensure_column_adds_snapshot_public(self, jobs_db):
        with get_db() as conn:
            assert ensure_column(conn, "jobs", "snapshot_public", "INTEGER DEFAULT 0") is False
            columns = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
            assert "snapshot_public" in columns

    def test_defaults_to_private(self, jobs_db):
        with get_db() as conn:
            values = {r["id"]: r["snapshot_public"] for r in conn.execute("SELECT id, snapshot_public FROM jobs")}
            assert set(values.values()) == {0}, f"jobs should default to private: {values}"

    def test_toggle_persists(self, jobs_db):
        with get_db() as conn:
            job_id = conn.execute("SELECT id FROM jobs ORDER BY id").fetchone()["id"]

            conn.execute("UPDATE jobs SET snapshot_public = 1 WHERE id = ?", (job_id,))
            conn.commit()
            assert conn.execute(
                "SELECT snapshot_public FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()["snapshot_public"] == 1

            conn.execute("UPDATE jobs SET snapshot_public = 0 WHERE id = ?", (job_id,))
            conn.commit()
            assert conn.execute(
                "SELECT snapshot_public FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()["snapshot_public"] == 0


class TestSlugStability:
    def test_rename_keeps_the_published_slug(self, isolated_db, captures_base):
        """The slug is a published, embeddable URL.

        Regenerating it on rename would silently break every <img> tag that
        already points at it, so a job's slug must survive a rename.
        """
        import asyncio

        from backend.models import JobCreate, JobUpdate, StreamType
        from backend.routers.jobs import create_job, update_job

        created = asyncio.run(create_job(JobCreate(
            name="Front Yard",
            url="http://example.invalid/stream.jpg",
            stream_type=StreamType.HTTP,
            start_datetime="2026-01-01T00:00:00+00:00",
            interval_seconds=60,
            framerate=1,
        )))
        assert created["slug"] == "front-yard"

        renamed = asyncio.run(update_job(created["id"], JobUpdate(name="Back Yard")))
        assert renamed["name"] == "Back Yard"
        assert renamed["slug"] == "front-yard", "renaming invalidated the published snapshot URL"


class TestSlugMigration:
    def test_ensure_column_adds_slug_to_legacy_jobs(self, jobs_db):
        with get_db() as conn:
            assert ensure_column(conn, "jobs", "slug", "TEXT") is False  # already present
            columns = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
            assert {"slug", "dashboard_enabled", "dashboard_order"} <= columns

    def test_backfill_leaves_existing_slugs_untouched(self, jobs_db):
        with get_db() as conn:
            before = dict(conn.execute("SELECT id, slug FROM jobs").fetchall())
            from backend.database import _backfill_job_slugs

            _backfill_job_slugs(conn)
            after = dict(conn.execute("SELECT id, slug FROM jobs").fetchall())
            assert before == after

    def test_backfill_fills_rows_with_no_slug(self, jobs_db):
        with get_db() as conn:
            conn.execute("UPDATE jobs SET slug = '' WHERE name = 'Storage'")
            from backend.database import _backfill_job_slugs

            _backfill_job_slugs(conn)
            rows = dict(conn.execute("SELECT id, slug FROM jobs").fetchall())
            assert all(slug for slug in rows.values()), f"a job was left without a slug: {rows}"
            assert len(set(rows.values())) == len(rows), f"backfill produced duplicates: {rows}"


class TestDashboardCap:
    def test_rejects_a_fourth_pin(self, jobs_db):
        from backend.routers.jobs import MAX_DASHBOARD_JOBS, _set_dashboard_enabled
        from fastapi import HTTPException

        with get_db() as conn:
            ids = [r["id"] for r in conn.execute("SELECT id FROM jobs ORDER BY id")]
            for job_id in ids[:MAX_DASHBOARD_JOBS]:
                _set_dashboard_enabled(conn.cursor(), job_id, True)

            with pytest.raises(HTTPException) as excinfo:
                _set_dashboard_enabled(conn.cursor(), ids[MAX_DASHBOARD_JOBS], True)
            assert excinfo.value.status_code == 409

            pinned = conn.execute(
                "SELECT COUNT(*) AS cnt FROM jobs WHERE dashboard_enabled = 1"
            ).fetchone()["cnt"]
            assert pinned == MAX_DASHBOARD_JOBS, "the rejected pin changed the pinned count"

    def test_unpin_renumbers_the_remaining_pins(self, jobs_db):
        from backend.routers.jobs import _set_dashboard_enabled

        with get_db() as conn:
            ids = [r["id"] for r in conn.execute("SELECT id FROM jobs ORDER BY id")][:3]
            for job_id in ids:
                _set_dashboard_enabled(conn.cursor(), job_id, True)

            _set_dashboard_enabled(conn.cursor(), ids[1], False)

            orders = dict(
                conn.execute(
                    "SELECT id, dashboard_order FROM jobs WHERE dashboard_enabled = 1"
                ).fetchall()
            )
            assert orders[ids[0]] == 0
            assert orders[ids[2]] == 1, f"orders were not compacted: {orders}"

            # The freed slot is reusable and lands at the end.
            _set_dashboard_enabled(conn.cursor(), ids[1], True)
            assert dict(
                conn.execute(
                    "SELECT id, dashboard_order FROM jobs WHERE dashboard_enabled = 1"
                ).fetchall()
            )[ids[1]] == 2

    def test_repinning_an_already_pinned_job_is_a_noop(self, jobs_db):
        from backend.routers.jobs import _set_dashboard_enabled

        with get_db() as conn:
            job_id = conn.execute("SELECT id FROM jobs ORDER BY id").fetchone()["id"]
            _set_dashboard_enabled(conn.cursor(), job_id, True)
            _set_dashboard_enabled(conn.cursor(), job_id, True)
            orders = [
                r["dashboard_order"]
                for r in conn.execute(
                    "SELECT dashboard_order FROM jobs WHERE dashboard_enabled = 1"
                )
            ]
            assert orders == [0], f"re-pinning moved the job: {orders}"

    def test_redundant_unpin_is_a_noop(self, jobs_db):
        """A redundant unpin must not bump updated_at or renumber the others."""
        from backend.routers.jobs import _set_dashboard_enabled

        with get_db() as conn:
            ids = [r["id"] for r in conn.execute("SELECT id FROM jobs ORDER BY id")]
            _set_dashboard_enabled(conn.cursor(), ids[0], True)
            _set_dashboard_enabled(conn.cursor(), ids[1], True)

            before = dict(
                conn.execute("SELECT id, updated_at FROM jobs").fetchall()
            )
            orders_before = dict(
                conn.execute(
                    "SELECT id, dashboard_order FROM jobs WHERE dashboard_enabled = 1"
                ).fetchall()
            )

            # ids[2] was never pinned — unpinning it changes nothing.
            _set_dashboard_enabled(conn.cursor(), ids[2], False)

            assert dict(conn.execute("SELECT id, updated_at FROM jobs").fetchall()) == before, (
                "a redundant unpin rewrote updated_at"
            )
            assert dict(
                conn.execute(
                    "SELECT id, dashboard_order FROM jobs WHERE dashboard_enabled = 1"
                ).fetchall()
            ) == orders_before, "a redundant unpin renumbered the other pins"