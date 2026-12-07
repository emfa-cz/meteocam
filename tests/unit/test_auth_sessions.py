"""
Password hashing, user accounts and login-session storage.

These cover the security-relevant pieces that are awkward to exercise through
the browser: hashes never store the plaintext, wrong passwords are rejected,
accounts and roles are guarded (last administrator), sessions are opaque and
revocable, expired sessions stop working, and users can be signed out
everywhere at once.
"""
import pytest

from backend import auth, config


def test_password_hash_roundtrip():
    stored = auth.hash_password("correct horse battery staple")

    assert stored.startswith("pbkdf2_sha256$")
    assert "correct horse battery staple" not in stored
    assert auth.verify_password("correct horse battery staple", stored)
    assert not auth.verify_password("wrong password", stored)


def test_verify_password_rejects_malformed_hash():
    assert not auth.verify_password("anything", "")
    assert not auth.verify_password("anything", "not-a-valid-hash")
    assert not auth.verify_password("anything", "md5$1$00$00")


def test_create_user_and_login(isolated_db):
    user = auth.create_user("Alice", "s3cret-pass", "admin")
    assert user["role"] == "admin"
    assert auth.password_is_set() is True

    # Usernames are case-insensitive
    assert auth.check_login("alice", "s3cret-pass")["id"] == user["id"]
    assert auth.check_login("Alice", "wrong-password") is None
    assert auth.check_login("nobody", "s3cret-pass") is None


def test_create_user_validation(isolated_db):
    with pytest.raises(ValueError):
        auth.create_user("bad name!", "password123")
    with pytest.raises(ValueError):
        auth.create_user("ok", "password123", "superuser")

    auth.create_user("dup", "password123")
    with pytest.raises(ValueError):
        auth.create_user("DUP", "password123")  # UNIQUE COLLATE NOCASE


def test_last_admin_is_protected(isolated_db):
    admin = auth.create_user("admin", "password123", "admin")

    with pytest.raises(ValueError):
        auth.update_user_role(admin["id"], "viewer")
    with pytest.raises(ValueError):
        auth.delete_user(admin["id"])

    # With a second admin, demotion is fine; the remaining admin is protected
    second = auth.create_user("admin2", "password123", "admin")
    auth.update_user_role(admin["id"], "viewer")
    with pytest.raises(ValueError):
        auth.delete_user(second["id"])

    promoted = auth.update_user_role(admin["id"], "admin")
    assert promoted["role"] == "admin"
    auth.delete_user(second["id"])
    assert auth.count_admins() == 1


def test_session_lifecycle(isolated_db):
    user = auth.create_user("session-user", "password123", "viewer")
    token = auth.create_session(user_agent="pytest", user_id=user["id"])

    session = auth.validate_session(token)
    assert session is not None
    assert session["username"] == "session-user"
    assert session["role"] == "viewer"

    auth.revoke_session(token)
    assert auth.validate_session(token) is None


def test_unknown_and_empty_sessions_are_rejected(isolated_db):
    assert auth.validate_session("") is None
    assert auth.validate_session("made-up-token") is None


def test_expired_session_is_rejected(isolated_db):
    token = auth.create_session(ttl_days=0)

    assert auth.validate_session(token) is None


def test_legacy_session_without_user_acts_as_admin(isolated_db):
    token = auth.create_session()

    session = auth.validate_session(token)
    assert session is not None
    assert session["role"] == "admin"
    assert session["id"] is None


def test_revoke_user_sessions(isolated_db):
    user = auth.create_user("multi-session", "password123", "admin")
    first = auth.create_session(user_id=user["id"])
    second = auth.create_session(user_id=user["id"])
    other = auth.create_user("other", "password123", "admin")
    other_token = auth.create_session(user_id=other["id"])

    auth.revoke_user_sessions(user["id"])

    assert auth.validate_session(first) is None
    assert auth.validate_session(second) is None
    assert auth.validate_session(other_token) is not None


def test_update_user_password_and_revoke_all(isolated_db):
    user = auth.create_user("rotator", "old-password", "admin")
    token = auth.create_session(user_id=user["id"])

    auth.update_user_password(user["id"], "new-password")
    auth.revoke_all_sessions()

    assert auth.check_login("rotator", "old-password") is None
    assert auth.check_login("rotator", "new-password") is not None
    assert auth.validate_session(token) is None


def test_ensure_admin_user_uses_env_value(isolated_db, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "from-the-environment")

    auth.ensure_admin_user()

    assert auth.check_login("admin", "from-the-environment") is not None


def test_ensure_admin_user_generates_when_unset(isolated_db, monkeypatch, caplog):
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "")

    with caplog.at_level("WARNING"):
        auth.ensure_admin_user()

    assert auth.users_exist() is True
    # The generated value is only useful if the operator can read it once.
    assert "Generated initial password" in caplog.text


def test_ensure_admin_user_migrates_legacy_password(isolated_db, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "")
    # Simulate a database from before user accounts existed
    with auth.get_db() as conn:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES ('password_hash', ?, '')",
            (auth.hash_password("legacy-pass"),),
        )

    auth.ensure_admin_user()

    assert auth.check_login("admin", "legacy-pass") is not None


def test_ensure_admin_user_keeps_existing_account(isolated_db, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "")
    auth.create_user("admin", "keep-me", "admin")
    stored = auth.get_user_by_username("admin")["password_hash"]

    auth.ensure_admin_user()

    assert auth.get_user_by_username("admin")["password_hash"] == stored
