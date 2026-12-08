"""Tests for the persistent service registry."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import registry  # noqa: E402

PASS = ("admin", "http://127.0.0.1:8400")


@pytest.fixture()
def reg(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "SERVICE_REGISTRY_FILE", str(tmp_path / "services.json"))
    registry.reset()
    yield registry
    registry.reset()


def test_seeds_from_env_when_no_file(reg, monkeypatch):
    monkeypatch.setenv("PORTAL_MODULES", "nginx=http://a:1,bind=http://b:2")
    entries = reg.load()
    assert [(e["name"], e["url"]) for e in entries] == [("nginx", "http://a:1"), ("bind", "http://b:2")]
    assert entries[0]["type"] == "nginx"
    assert entries[0]["enabled"] is True


def test_load_skips_malformed_entries(reg):
    reg._persist([
        {"name": "a", "url": "http://x:1"},
        {"name": "b", "url": "http://y:2"},
        {"broken": True},
        "junk",
    ])
    reg.reset()
    entries = reg.load()
    assert [e["name"] for e in entries] == ["a", "b"]


def test_add_and_persist(reg):
    reg.add("nginx-us", "192.168.1.10:8400", type="nginx")
    entry = reg.get("nginx-us")
    assert entry["url"] == "http://192.168.1.10:8400"  # scheme auto-added
    reg.reset()
    assert reg.get("nginx-us")["type"] == "nginx"       # survived a reload


def test_add_duplicate_rejected(reg):
    reg.add("a", "http://x:1")
    with pytest.raises(ValueError):
        reg.add("a", "http://y:2")


def test_add_requires_valid_url(reg):
    with pytest.raises(ValueError):
        reg.add("bad", "")
    with pytest.raises(ValueError):
        reg.add("bad", "ftp://nope:1")


def test_name_required(reg):
    with pytest.raises(ValueError):
        reg.add("   ", "http://x:1")


def test_update_and_disable(reg):
    reg.add("a", "http://x:1", type="nginx")
    reg.update("a", url="http://y:2", enabled=False)
    e = reg.get("a")
    assert e["url"] == "http://y:2"
    assert e["enabled"] is False
    with pytest.raises(ValueError):
        reg.update("nope", url="http://z:3")


def test_update_rename(reg):
    reg.add("a", "http://x:1", type="nginx")
    e = reg.update("a", name="b")
    assert e["name"] == "b"
    assert reg.get("a") is None
    assert reg.get("b")["url"] == "http://x:1"
    reg.reset()
    assert reg.get("b")["name"] == "b"  # rename survived a reload


def test_update_rename_collision(reg):
    reg.add("a", "http://x:1")
    reg.add("b", "http://y:2")
    with pytest.raises(ValueError):
        reg.update("a", name="b")


def test_remove(reg):
    reg.add("a", "http://x:1")
    reg.remove("a")
    assert reg.get("a") is None
    # remove is idempotent
    reg.remove("a")


TOKEN = "k" * 64


def test_seed_takes_tokens_from_env(reg, monkeypatch):
    monkeypatch.setenv("PORTAL_MODULES", "nginx=http://a:1,bind-eu=http://b:2,other=http://c:3")
    monkeypatch.setenv("PORTAL_TOKEN_NGINX", TOKEN)
    monkeypatch.setenv("PORTAL_TOKEN_BIND_EU", "b" * 40)
    tokens = {e["name"]: e["token"] for e in reg.load()}
    assert tokens == {"nginx": TOKEN, "bind-eu": "b" * 40, "other": ""}


def test_add_with_token_and_public_view_hides_it(reg):
    e = reg.add("a", "http://x:1", token=TOKEN)
    assert e["token"] == TOKEN
    pub = reg.public(e)
    assert "token" not in pub
    assert pub["has_token"] is True
    assert reg.public(reg.add("b", "http://y:2"))["has_token"] is False


@pytest.mark.parametrize("bad", ["short", "x" * 31, "a" * 20 + " " + "b" * 20, "é" * 40, 12345])
def test_bad_tokens_are_rejected(reg, bad):
    with pytest.raises(ValueError):
        reg.add("a", "http://x:1", token=bad)


def test_update_token_keep_replace_clear(reg):
    reg.add("a", "http://x:1", token=TOKEN)
    reg.update("a", url="http://y:2")              # token omitted: kept
    assert reg.get("a")["token"] == TOKEN
    reg.update("a", token="n" * 40)
    assert reg.get("a")["token"] == "n" * 40
    reg.update("a", token="")
    assert reg.get("a")["token"] == ""


def test_registry_file_is_owner_only(reg, tmp_path):
    reg.add("a", "http://x:1", token=TOKEN)
    path = tmp_path / "services.json"
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    reg.reset()
    assert reg.get("a")["token"] == TOKEN       # survived a reload
    assert not (tmp_path / "services.json.tmp").exists()


def test_old_files_without_tokens_still_load(reg, tmp_path):
    (tmp_path / "services.json").write_text('[{"name": "a", "url": "http://x:1"}]')
    reg.reset()
    assert reg.get("a")["token"] == ""
