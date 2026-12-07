"""Backup / restore round trip against an isolated database."""
import os
import zipfile

from PIL import Image

from backend import config
from backend.database import get_db
from backend.services import backup


def _set_marker(value):
    with get_db() as conn:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES ('test_marker', ?, '') "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (value,),
        )


def _get_marker():
    with get_db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = 'test_marker'").fetchone()
    return row[0] if row else None


def test_backup_zip_contents_and_restore_roundtrip(isolated_db, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    watermark_dir = tmp_path / "watermarks"
    watermark_dir.mkdir()
    Image.new("RGBA", (4, 4), (255, 0, 0, 255)).save(watermark_dir / "abc.png")

    _set_marker("before-backup")
    zip_path, tmp_dir = backup.build_backup_zip()

    with zipfile.ZipFile(zip_path) as archive:
        names = archive.namelist()
    assert backup.DB_MEMBER in names
    assert backup.MANIFEST_MEMBER in names
    assert f"{backup.WATERMARK_PREFIX}abc.png" in names
    assert os.path.isdir(tmp_dir)

    ok, message = backup.validate_backup_zip(zip_path)
    assert ok, message

    # Change the live database, then restore and confirm the old state is back
    _set_marker("after-backup")
    result = backup.restore_from_zip(zip_path)

    assert result["restored"] is True
    assert os.path.exists(result["previous_database"])
    assert _get_marker() == "before-backup"


def test_validate_rejects_non_backup_zips(tmp_path):
    other_zip = tmp_path / "other.zip"
    with zipfile.ZipFile(other_zip, "w") as archive:
        archive.writestr("hello.txt", "hi")
    ok, message = backup.validate_backup_zip(str(other_zip))
    assert not ok and "meteocam.db" in message

    not_a_zip = tmp_path / "broken.zip"
    not_a_zip.write_bytes(b"definitely not a zip")
    ok, message = backup.validate_backup_zip(str(not_a_zip))
    assert not ok


def test_validate_rejects_a_zip_with_a_wrong_database(tmp_path):
    bad_db = tmp_path / "bad.db"
    import sqlite3
    conn = sqlite3.connect(bad_db)
    conn.execute("CREATE TABLE unrelated (id INTEGER)")
    conn.commit()
    conn.close()

    zip_path = tmp_path / "bad.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.write(bad_db, backup.DB_MEMBER)

    ok, message = backup.validate_backup_zip(str(zip_path))
    assert not ok and "expected tables" in message
