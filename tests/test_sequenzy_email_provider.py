"""Tests for optional Sequenzy email provider support."""

import asyncio
import importlib.util
import json
import sys
from pathlib import Path

import httpx
from jinja2 import Template

from fastapi_gen.config import EmailProviderType, ProjectConfig


def test_email_provider_enum_includes_sequenzy() -> None:
    cfg = ProjectConfig(
        project_name="sequenzy_demo",
        enable_redis=True,
        enable_email=True,
        email_provider=EmailProviderType.SEQUENZY,
    )
    ctx = cfg.to_cookiecutter_context()
    assert ctx["email_provider"] == "sequenzy"


def test_sequenzy_provider_renders_and_sends(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    base_tpl = (
        repo_root
        / "template"
        / "{{cookiecutter.project_slug}}"
        / "backend"
        / "app"
        / "services"
        / "email"
        / "providers"
        / "base.py"
    )
    seq_tpl = base_tpl.with_name("sequenzy.py")

    cookiecutter = {"enable_email": True, "email_provider": "sequenzy"}
    base_code = Template(base_tpl.read_text()).render(cookiecutter=cookiecutter)
    seq_code = Template(seq_tpl.read_text()).render(cookiecutter=cookiecutter)

    pkg_dir = tmp_path / "app" / "services" / "email" / "providers"
    pkg_dir.mkdir(parents=True)
    for rel in ["app", "app/services", "app/services/email", "app/services/email/providers"]:
        (tmp_path / rel / "__init__.py").write_text("")
    (pkg_dir / "base.py").write_text(base_code)
    (pkg_dir / "sequenzy.py").write_text(seq_code)

    sys.path.insert(0, str(tmp_path))
    try:
        spec_base = importlib.util.spec_from_file_location(
            "app.services.email.providers.base", pkg_dir / "base.py"
        )
        assert spec_base and spec_base.loader
        mod_base = importlib.util.module_from_spec(spec_base)
        sys.modules["app.services.email.providers.base"] = mod_base
        spec_base.loader.exec_module(mod_base)

        spec_seq = importlib.util.spec_from_file_location(
            "app.services.email.providers.sequenzy", pkg_dir / "sequenzy.py"
        )
        assert spec_seq and spec_seq.loader
        mod_seq = importlib.util.module_from_spec(spec_seq)
        sys.modules["app.services.email.providers.sequenzy"] = mod_seq
        spec_seq.loader.exec_module(mod_seq)

        captured: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            captured["auth"] = request.headers.get("Authorization")
            captured["body"] = json.loads(request.content.decode())
            return httpx.Response(200, json={"success": True, "emailSendId": "send_42"})

        provider = mod_seq.SequenzyProvider(
            api_key="seq_live_test",
            transport=httpx.MockTransport(handler),
        )
        msg = mod_base.EmailMessage(
            to=["user@example.com"],
            subject="Welcome",
            html="<p>Hello</p>",
            text="Hello",
            from_email="noreply@example.com",
            from_name="Demo",
        )
        result = asyncio.run(provider.send(msg))
        assert result.accepted is True
        assert result.provider_message_id == "send_42"
        assert captured["url"] == "https://api.sequenzy.com/api/v1/transactional/send"
        assert captured["auth"] == "Bearer seq_live_test"
        assert captured["body"] == {
            "from": "Demo <noreply@example.com>",
            "to": ["user@example.com"],
            "subject": "Welcome",
            "body": "<p>Hello</p>",
        }

        def fail_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"success": False, "error": "Invalid API key"})

        fail_provider = mod_seq.SequenzyProvider(
            api_key="seq_live_secret_value",
            transport=httpx.MockTransport(fail_handler),
        )
        fail_result = asyncio.run(fail_provider.send(msg))
        assert fail_result.accepted is False
        assert "401" in (fail_result.error or "")
        assert "seq_live_secret_value" not in (fail_result.error or "")
    finally:
        sys.path.remove(str(tmp_path))
        for k in list(sys.modules):
            if k == "app" or k.startswith("app."):
                del sys.modules[k]
