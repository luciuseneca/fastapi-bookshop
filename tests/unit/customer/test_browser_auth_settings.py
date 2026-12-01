from http.cookies import SimpleCookie
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core import app_factory
from app.core.config.base import ApiSettings, AuthSettings, Environment, Settings, get_settings
from app.user.api import cookies


@pytest.mark.parametrize("env,scheme,override,secure", [
    (Environment.DEV, "http", None, False),
    (Environment.DEV, "https", None, True),
    (Environment.PROD, "http", None, True),
    (Environment.DEV, "http", True, True),
    (Environment.TEST, "https", False, False),
])
def test_secure_auth_cookies_follow_environment(env, scheme, override, secure):
    settings = Settings.model_construct(
        env=env,
        app=SimpleNamespace(host=f"{scheme}://shop.example.test"),
        auth=AuthSettings(max_auth_user_sessions=3, secure_cookies=override),
    )

    assert settings.secure_auth_cookies is secure


@pytest.mark.parametrize("secure", [False, True])
def test_auth_cookies_keep_attributes_when_cleared(monkeypatch, secure):
    monkeypatch.setitem(cookies.JWT_REFRESH_COOKIE_CONF, "secure", secure)
    monkeypatch.setitem(cookies.CSRF_COOKIE_CONF, "secure", secure)

    issued = Response()
    cleared = Response()
    cookies.set_auth_cookies(issued, "example")
    cookies.clear_auth_cookies(cleared)

    def cookies_from(response):
        fields = SimpleCookie()
        for header in response.headers.getlist("set-cookie"):
            fields.load(header)
        return fields

    issued_cookies = cookies_from(issued)
    cleared_cookies = cookies_from(cleared)
    assert issued_cookies.keys() == cleared_cookies.keys()
    for name in issued_cookies:
        original = issued_cookies[name]
        deletion = cleared_cookies[name]
        assert bool(original["secure"]) is secure
        for attribute in ("secure", "httponly", "samesite", "path"):
            assert original[attribute] == deletion[attribute]
        assert deletion["max-age"] == "0"


@pytest.mark.parametrize("origin", ["*", "https://*.example.test", "https://shop.example.test/catalog"])
def test_cors_configuration_requires_explicit_origins(origin):
    with pytest.raises(ValidationError):
        ApiSettings(prefix="/api", cors_origins=[origin])


@pytest.mark.parametrize("origins", [[], ["https://shop.example.test"]])
def test_cors_allows_credentials_only_for_configured_origins(monkeypatch, origins):
    settings = get_settings().model_copy(
        update={"api": ApiSettings(prefix="/api", cors_origins=origins)},
    )
    monkeypatch.setattr(app_factory, "get_settings", lambda: settings)
    app = FastAPI()
    app_factory.setup_middlewares(app)

    @app.get("/health")
    async def health():
        return {"ok": True}

    with TestClient(app) as client:
        for origin in ("https://shop.example.test", "https://other.example.test"):
            response = client.get("/health", headers={"Origin": origin})
            preflight = client.options("/health", headers={
                "Origin": origin,
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "X-CSRF-Token, Authorization",
            })
            assert response.status_code == 200
            if origin in origins:
                assert preflight.status_code == 200
                for result in (response, preflight):
                    assert result.headers["access-control-allow-origin"] == origin
                    assert result.headers["access-control-allow-credentials"] == "true"
            else:
                assert preflight.status_code == 400
                for result in (response, preflight):
                    assert "access-control-allow-origin" not in result.headers
