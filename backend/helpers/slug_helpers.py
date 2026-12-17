"""Reusable helpers for deriving URL-safe path segments from job names.

A job's slug is what its dashboard snapshot is published under
(`GET /<slug>` serves the latest snapshot as a plain JPEG). Slugs are
derived from the job name, kept lowercase and ASCII, and are guaranteed
unique across jobs so a published URL always resolves to exactly one job.
"""

import re
import unicodedata

# Every single-segment path the app serves from the root. A job slug that
# collided with one of these would shadow it, because the snapshot route is
# registered ahead of the SPA catch-all. Kept exhaustive on purpose — the
# unit suite walks the real route table to prove nothing is missing, so adding
# a root route here is a matter of course rather than a silent breakage.
RESERVED_SLUGS = frozenset({
    "api",            # /api/*
    "captures",       # SPA view
    "docs",           # Swagger UI
    "favicon.ico",
    "health",         # GET /health
    "jobs",           # SPA view
    "manifest.json",
    "openapi.json",   # OpenAPI schema
    "settings",       # SPA view
    "static",         # /static mount
    "storage",        # SPA view
    "sw.js",
    "timelapses",     # SPA view
    "wall",           # SPA view (camera wall)
})

_NON_SLUG_CHARS = re.compile(r"[^a-z0-9]+")


def slugify(name: str) -> str:
    """Lowercase ASCII slug of `name`.

    Accented characters are folded to their base letter ("Café" -> "cafe"),
    every other run of non-alphanumeric characters collapses to a single
    hyphen, and leading/trailing hyphens are stripped. Returns "" when
    nothing usable survives (e.g. a name made only of punctuation or a
    non-Latin script) — callers decide on the fallback.
    """
    folded = unicodedata.normalize("NFKD", name or "")
    ascii_only = folded.encode("ascii", "ignore").decode("ascii")
    return _NON_SLUG_CHARS.sub("-", ascii_only.lower()).strip("-")


def _slug_is_available(cursor, slug: str, job_id: int | None) -> bool:
    """True when no reserved path and no other job owns `slug`."""
    if slug in RESERVED_SLUGS:
        return False
    if job_id is None:
        row = cursor.execute("SELECT id FROM jobs WHERE slug = ?", (slug,)).fetchone()
    else:
        row = cursor.execute(
            "SELECT id FROM jobs WHERE slug = ? AND id != ?", (slug, job_id)
        ).fetchone()
    return row is None


def make_job_slug(cursor, name: str, job_id: int | None) -> str:
    """Build a slug for a job from its name that nothing else is using.

    `job_id` is the id of the job the slug is for, or None when there is no
    job row yet. On a collision the slug gets a numeric suffix:
    "front-yard", "front-yard-2", "front-yard-3", ...

    A slug is assigned once, when the job is created, and is never
    regenerated afterwards — it is a published URL that may already be
    embedded on other pages.
    """
    base = slugify(name) or (f"job-{job_id}" if job_id is not None else "job")
    candidate = base
    suffix = 2
    while not _slug_is_available(cursor, candidate, job_id):
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate