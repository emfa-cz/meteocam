"""
Password hashing and login-session storage.

These cover the security-relevant pieces that are awkward to exercise through
the browser: hashes never store the plaintext, wrong passwords are rejected,
sessions are opaque and revocable, expired sessions stop working, and changing
the password invalidates every existing session.
"""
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


def test_set_password_is_checked_against_stored_hash(isolated_db):
    auth.set_password("s3cret-pass")

    assert auth.password_is_set() is True
    assert auth.check_password("s3cret-pass") is True
    assert auth.check_password("s3cret-pass-typo") is False


def test_session_lifecycle(isolated_db):
    token = auth.create_session(user_agent="pytest")

    assert auth.validate_session(token) is True
    auth.revoke_session(token)
    assert auth.validate_session(token) is False


def test_unknown_and_empty_sessions_are_rejected(isolated_db):
    assert auth.validate_session("") is False
    assert auth.validate_session("made-up-token") is False


def test_expired_session_is_rejected(isolated_db):
    token = auth.create_session(ttl_days=0)

    assert auth.validate_session(token) is False


def test_set_password_revokes_existing_sessions(isolated_db):
    first = auth.create_session()
    second = auth.create_session()

    auth.set_password("new-password")

    assert auth.validate_session(first) is False
    assert auth.validate_session(second) is False


def test_ensure_admin_password_uses_env_value(isolated_db, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "from-the-environment")

    auth.ensure_admin_password()

    assert auth.check_password("from-the-environment") is True


def test_ensure_admin_password_generates_when_unset(isolated_db, monkeypatch, caplog):
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "")

    with caplog.at_level("WARNING"):
        auth.ensure_admin_password()

    assert auth.password_is_set() is True
    # The generated value is only useful if the operator can read it once.
    assert "Generated initial password" in caplog.text


def test_ensure_admin_password_keeps_existing_hash(isolated_db, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "")
    auth.set_password("keep-me")
    stored = auth.get_password_hash()

    auth.ensure_admin_password()

    assert auth.get_password_hash() == stored
