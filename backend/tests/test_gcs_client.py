from app.clients import gcs


class FakeSettings:
    def __init__(self, data_source="gcs", gcs_bucket_name="", local_base_dir=""):
        self.data_source = data_source
        self.gcs_bucket_name = gcs_bucket_name
        self.local_base_dir = local_base_dir


def test_check_health_skipped_when_client_not_initialized(monkeypatch):
    monkeypatch.setattr(gcs, "_storage_client", None)
    monkeypatch.setattr(gcs, "get_settings", lambda: FakeSettings(gcs_bucket_name=""))

    result = gcs.check_health()

    assert result == {"status": "skipped", "healthy": True, "details": "GCS client not initialized"}


def test_check_health_skipped_when_client_initialized_but_bucket_unconfigured(monkeypatch):
    # Regression: a client can initialize successfully (valid credentials) while the
    # bucket is simply not configured for this env — that must stay "skipped", not
    # a ping failure, matching health_service's required=gcs-mode-and-bucket-set.
    monkeypatch.setattr(gcs, "_storage_client", object())
    monkeypatch.setattr(gcs, "get_settings", lambda: FakeSettings(gcs_bucket_name=""))

    result = gcs.check_health()

    assert result == {"status": "skipped", "healthy": True, "details": "GCS client not initialized"}


def test_check_health_error_when_bucket_configured_and_ping_fails(monkeypatch):
    monkeypatch.setattr(gcs, "_storage_client", object())
    monkeypatch.setattr(gcs, "get_settings", lambda: FakeSettings(gcs_bucket_name="my-bucket"))
    monkeypatch.setattr(gcs, "ping", lambda: False)

    result = gcs.check_health()

    assert result == {"status": "error", "healthy": False, "details": "GCS ping failed (my-bucket)"}


def test_check_health_ok_when_bucket_configured_and_ping_succeeds(monkeypatch):
    monkeypatch.setattr(gcs, "_storage_client", object())
    monkeypatch.setattr(gcs, "get_settings", lambda: FakeSettings(gcs_bucket_name="my-bucket"))
    monkeypatch.setattr(gcs, "ping", lambda: True)

    result = gcs.check_health()

    assert result == {"status": "ok", "healthy": True, "details": "my-bucket"}
