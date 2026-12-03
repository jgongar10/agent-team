"""Offline tests for chat attachments (uploads, prompts, adapters, API, and UI).

The suite is deliberately dependency-free: it uses only the standard library,
temporary git repositories, and mocked HTTP transports.  It covers the complete
attachment path from disk storage through the Web UI contract so regressions in
sanitization, prompt formatting, multimodal payloads, or browser hooks fail
quickly without a network connection.
"""

from __future__ import annotations

import base64
import http.client
import json
import re
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest import mock

from agent_team import attachments as attachments_module
from agent_team.adapters.base import AgentRequest, AgentResponse
from agent_team.adapters.http import HTTPAdapter
from agent_team.attachments import (
    ALLOWED_IMAGE_MIMES,
    MAX_ATTACHMENTS_PER_MESSAGE,
    AttachmentTooLargeError,
    build_image_data_uris,
    classify_attachment,
    format_attachments_for_prompt,
    load_attachment_meta,
    parse_base64_upload,
    parse_multipart_upload,
    resolve_attachment_path,
    resolve_attachments,
    sanitize_filename,
    save_attachment,
    uploads_dir,
)
from agent_team.chat_hub import ChatHub
from agent_team.chat_storage import (
    MAX_MESSAGE_ATTACHMENTS,
    compact_attachments,
    compact_message,
    load_workspace_chat,
    save_workspace_chat,
)
from agent_team.config import build_mock_config
from agent_team.models import AgentSpec
from agent_team.web_server import create_web_server

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"fake-png-payload"
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"fake-jpeg-payload"
TEXT_BYTES = b"line one\nline two\nline three\n"
SVG_BYTES = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
HTML_BYTES = b"<!doctype html><script>alert(1)</script>"

_WEB_ASSETS_DIR = Path(__file__).resolve().parents[1] / "src" / "agent_team" / "assets" / "web"


# --------------------------------------------------------------------------- helpers


def _init_git_repo(root: Path) -> Path:
    """Create a tiny committed git repository for ChatHub/WebServer tests."""
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Attachment Test"], cwd=str(root), check=True)
    subprocess.run(
        ["git", "config", "user.email", "attachments@example.com"], cwd=str(root), check=True
    )
    (root / "README.md").write_text("# Attachments demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)
    subprocess.run(
        ["git", "commit", "-m", "initial commit"],
        cwd=str(root),
        check=True,
        capture_output=True,
    )
    return root


def _make_hub(repo: Path) -> ChatHub:
    return ChatHub(repo_root=repo, config=build_mock_config(), dry_run=True)


def _load_web_asset(filename: str) -> str:
    """Read a Web UI asset from this checkout (deterministic across worktrees)."""
    path = _WEB_ASSETS_DIR / filename
    if path.is_file():
        return path.read_text(encoding="utf-8")
    # Fall back to the installed package if the source tree is unavailable.
    from agent_team.web_server import _read_web_asset

    return _read_web_asset(filename).decode("utf-8")


def _multipart_body(
    files: list[tuple[str, str, str, bytes]],
) -> tuple[str, bytes]:
    """Build a deterministic multipart/form-data body from ``(field, name, mime, data)``."""
    boundary = "----agentTeamAttachmentTestBoundary"
    chunks: list[bytes] = []
    for field, filename, mime_type, content in files:
        chunks.append(f"--{boundary}\r\n".encode("ascii"))
        chunks.append(
            (
                f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
                f"Content-Type: {mime_type}\r\n\r\n"
            ).encode("utf-8")
        )
        chunks.append(content)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("ascii"))
    return boundary, b"".join(chunks)


class _FakeUrlopenResponse:
    """Minimal context-manager response for mocking ``urllib.request.urlopen``."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def __enter__(self) -> "_FakeUrlopenResponse":
        return self

    def __exit__(self, *_exc: Any) -> bool:
        return False

    def read(self) -> bytes:
        return self._raw


class _CapturingAdapter:
    """Adapter stub that records AgentRequest objects instead of calling an LLM."""

    def __init__(self, sink: list[AgentRequest], reply: str = "respuesta simulada") -> None:
        self._sink = sink
        self._reply = reply

    def invoke(self, request: AgentRequest) -> AgentResponse:
        self._sink.append(request)
        return AgentResponse(ok=True, output=self._reply, summary=self._reply[:200])


def _wait_for(predicate: Any, timeout: float = 5.0) -> Any:
    """Poll ``predicate`` until it returns a truthy value or the deadline expires."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    return predicate()


# --------------------------------------------------------------------------- storage


class AttachmentStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name) / "repo"
        self.repo.mkdir()

    def test_save_png_and_text_files_with_metadata(self) -> None:
        image = save_attachment(
            self.repo,
            filename="../../camera/My Photo.PNG",
            content_bytes=PNG_BYTES,
            mime_type="image/png",
        )
        self.assertRegex(image["id"], r"^att-[0-9a-f]{12}$")
        self.assertEqual(image["name"], "My_Photo.PNG")
        self.assertEqual(image["mime_type"], "image/png")
        self.assertEqual(image["kind"], "image")
        self.assertEqual(image["size"], len(PNG_BYTES))
        self.assertEqual(image["url"], f"/api/attachments/{image['id']}")
        self.assertEqual(image["text_excerpt"], "")
        self.assertTrue(image["rel_path"].startswith(".agent-team/uploads/"))
        image_path = self.repo / image["rel_path"]
        self.assertTrue(image_path.is_file())
        self.assertEqual(image_path.read_bytes(), PNG_BYTES)
        self.assertTrue((uploads_dir(self.repo) / f"{image['id']}.meta.json").is_file())

        text = save_attachment(
            self.repo,
            filename="notes.txt",
            content_bytes=TEXT_BYTES,
            mime_type="text/plain",
        )
        self.assertEqual(text["name"], "notes.txt")
        self.assertEqual(text["mime_type"], "text/plain")
        self.assertEqual(text["kind"], "text")
        self.assertEqual(text["text_excerpt"], TEXT_BYTES.decode("utf-8")[:300])

        loaded = load_attachment_meta(self.repo, image["id"])
        self.assertEqual(loaded, image)
        self.assertEqual(resolve_attachment_path(self.repo, image["id"])[0], image_path)

    def test_sanitization_and_text_classification(self) -> None:
        self.assertEqual(sanitize_filename("../../etc/passwd"), "passwd")
        self.assertEqual(sanitize_filename("..\\..\\evil.txt"), "evil.txt")
        self.assertEqual(sanitize_filename("../../My Photo.PNG"), "My_Photo.PNG")
        self.assertEqual(sanitize_filename("a\x00b.txt"), "ab.txt")
        self.assertEqual(sanitize_filename("...."), "attachment")
        self.assertEqual(sanitize_filename(""), "attachment")

        long_name = "x" * 200 + ".txt"
        safe_long = sanitize_filename(long_name)
        self.assertLessEqual(len(safe_long), 120)
        self.assertTrue(safe_long.endswith(".txt"))

        self.assertEqual(classify_attachment("notes.txt", "text/plain"), ("text/plain", "text"))
        self.assertEqual(classify_attachment("script.py", ""), ("text/x-python", "text"))
        self.assertEqual(classify_attachment("photo.jpg", "image/jpg"), ("image/jpeg", "image"))
        self.assertEqual(
            classify_attachment("archive.bin", "application/octet-stream"),
            ("application/octet-stream", "file"),
        )

    def test_svg_and_html_are_never_inline_images(self) -> None:
        for mime_type in ("", "image/svg+xml", "text/plain", "image/png"):
            with self.subTest(mime_type=mime_type):
                normalized, kind = classify_attachment("diagram.svg", mime_type)
                self.assertIn(normalized, {"image/svg+xml", "text/plain", "image/png"})
                self.assertNotEqual(kind, "image")
                self.assertNotIn(normalized, ALLOWED_IMAGE_MIMES)

        self.assertEqual(classify_attachment("page.html", "text/html"), ("text/html", "text"))
        # A client cannot turn a non-image into an image by lying about its MIME.
        normalized, kind = classify_attachment("payload.png", "image/svg+xml")
        self.assertEqual(normalized, "image/svg+xml")
        self.assertNotEqual(kind, "image")

        svg = save_attachment(
            self.repo,
            filename="diagram.svg",
            content_bytes=SVG_BYTES,
            mime_type="image/svg+xml",
        )
        self.assertNotEqual(svg["kind"], "image")
        self.assertIn("alert", svg["text_excerpt"])

    def test_size_limit_empty_payload_and_bad_types(self) -> None:
        with mock.patch.object(attachments_module, "MAX_ATTACHMENT_BYTES", 8):
            saved = save_attachment(
                self.repo, filename="tiny.txt", content_bytes=b"12345678", mime_type="text/plain"
            )
            self.assertEqual(saved["size"], 8)
            with self.assertRaises(AttachmentTooLargeError):
                save_attachment(
                    self.repo,
                    filename="too-big.txt",
                    content_bytes=b"123456789",
                    mime_type="text/plain",
                )
            with self.assertRaises(ValueError):
                save_attachment(
                    self.repo, filename="empty.txt", content_bytes=b"", mime_type="text/plain"
                )
            with self.assertRaises(ValueError):
                save_attachment(
                    self.repo,
                    filename="not-bytes.txt",
                    content_bytes="text",  # type: ignore[arg-type]
                    mime_type="text/plain",
                )

    def test_path_traversal_is_rejected_for_metadata_and_downloads(self) -> None:
        for bad_id in (
            "",
            "..",
            "../../etc/passwd",
            "att-../../passwd",
            "att-AAAAAAAAAAAA",
            "att-1234",
            "not-an-attachment",
        ):
            with self.subTest(attachment_id=bad_id):
                self.assertIsNone(load_attachment_meta(self.repo, bad_id))
                self.assertIsNone(resolve_attachment_path(self.repo, bad_id))

        self.assertIsNone(load_attachment_meta(self.repo, "att-000000000000"))

        outside = Path(self._tmp.name) / "outside-secret.txt"
        outside.write_text("secret", encoding="utf-8")
        attach_dir = uploads_dir(self.repo)
        attach_dir.mkdir(parents=True, exist_ok=True)

        escape_id = "att-aaaaaaaaaaaa"
        (attach_dir / f"{escape_id}.meta.json").write_text(
            json.dumps({"id": escape_id, "rel_path": "../outside-secret.txt"}),
            encoding="utf-8",
        )
        self.assertIsNotNone(load_attachment_meta(self.repo, escape_id))
        self.assertIsNone(resolve_attachment_path(self.repo, escape_id))

        absolute_id = "att-bbbbbbbbbbbb"
        (attach_dir / f"{absolute_id}.meta.json").write_text(
            json.dumps({"id": absolute_id, "rel_path": str(outside)}),
            encoding="utf-8",
        )
        self.assertIsNone(resolve_attachment_path(self.repo, absolute_id))

        # Symlinks inside uploads must not be followed outside the uploads root.
        link_id = "att-cccccccccccc"
        link_path = attach_dir / f"{link_id}-link.txt"
        try:
            link_path.symlink_to(outside)
        except (OSError, NotImplementedError):  # pragma: no cover - platform specific
            pass
        else:
            (attach_dir / f"{link_id}.meta.json").write_text(
                json.dumps(
                    {
                        "id": link_id,
                        "name": "link.txt",
                        "rel_path": link_path.relative_to(self.repo).as_posix(),
                    }
                ),
                encoding="utf-8",
            )
            self.assertIsNone(resolve_attachment_path(self.repo, link_id))

        mismatched_id = "att-dddddddddddd"
        (attach_dir / f"{mismatched_id}.meta.json").write_text(
            json.dumps({"id": "att-eeeeeeeeeeee", "rel_path": "ignored"}),
            encoding="utf-8",
        )
        self.assertIsNone(load_attachment_meta(self.repo, mismatched_id))

    def test_resolve_attachments_validates_refs_limits_and_duplicates(self) -> None:
        text = save_attachment(
            self.repo, filename="notes.txt", content_bytes=TEXT_BYTES, mime_type="text/plain"
        )
        resolved = resolve_attachments(
            self.repo, [text["id"], text["id"], {"id": text["id"]}]
        )
        self.assertEqual([item["id"] for item in resolved], [text["id"]])

        with self.assertRaisesRegex(ValueError, "más de 10"):
            resolve_attachments(self.repo, [text["id"]] * (MAX_ATTACHMENTS_PER_MESSAGE + 1))
        with self.assertRaisesRegex(ValueError, "desconocido"):
            resolve_attachments(self.repo, ["att-000000000000"])
        with self.assertRaisesRegex(ValueError, "inválid"):
            resolve_attachments(self.repo, ["../../etc/passwd"])
        with self.assertRaisesRegex(ValueError, "inválid"):
            resolve_attachments(self.repo, [object()])
        with self.assertRaisesRegex(ValueError, "lista"):
            resolve_attachments(self.repo, text["id"])  # type: ignore[arg-type]

    def test_parse_multipart_upload(self) -> None:
        boundary, body = _multipart_body(
            [
                ("files", "notes.txt", "text/plain", TEXT_BYTES),
                ("files", "pixel.png", "image/png", PNG_BYTES),
            ]
        )
        parsed = parse_multipart_upload(f"multipart/form-data; boundary={boundary}", body)
        self.assertEqual(
            parsed,
            [
                ("notes.txt", "text/plain", TEXT_BYTES),
                ("pixel.png", "image/png", PNG_BYTES),
            ],
        )

        with self.assertRaisesRegex(ValueError, "multipart/form-data"):
            parse_multipart_upload("application/json", body)
        with self.assertRaisesRegex(ValueError, "boundary"):
            parse_multipart_upload("multipart/form-data", body)
        with self.assertRaisesRegex(ValueError, "vacío"):
            parse_multipart_upload(f"multipart/form-data; boundary={boundary}", b"")
        with self.assertRaisesRegex(ValueError, "bytes"):
            parse_multipart_upload(
                f"multipart/form-data; boundary={boundary}", body.decode("latin-1")
            )
        with self.assertRaisesRegex(ValueError, "más de 1"):
            parse_multipart_upload(
                f"multipart/form-data; boundary={boundary}", body, max_files=1
            )

    def test_parse_base64_upload(self) -> None:
        self.assertEqual(
            parse_base64_upload({"filename": "notes.txt", "data_base64": "aGVsbG8="}),
            ("notes.txt", "text/plain", b"hello"),
        )
        self.assertEqual(
            parse_base64_upload(
                {
                    "name": "pixel.png",
                    "data_url": "data:image/png;base64,"
                    + base64.b64encode(PNG_BYTES).decode("ascii"),
                }
            ),
            ("pixel.png", "image/png", PNG_BYTES),
        )
        self.assertEqual(
            parse_base64_upload(
                {
                    "filename": "blob.bin",
                    "content_base64": " YW Jj\n",
                    "mime_type": "application/octet-stream",
                }
            ),
            ("blob.bin", "application/octet-stream", b"abc"),
        )

        invalid_payloads = [
            (["not", "a", "dict"], "objeto"),
            ({"data_base64": "aGVsbG8="}, "nombre"),
            ({"filename": "x.txt"}, "contenido"),
            ({"filename": "x.txt", "data_url": "data:text/plain,aGVsbG8="}, "base64"),
            ({"filename": "x.txt", "data_url": "data:text/plain"}, "coma"),
            ({"filename": "x.txt", "data_base64": "%%%not-base64%%%"}, "base64"),
            ({"filename": "x.txt", "data_base64": "   "}, "contenido"),
        ]
        for payload, message in invalid_payloads:
            with self.subTest(payload=payload):
                with self.assertRaisesRegex(ValueError, message):
                    parse_base64_upload(payload)  # type: ignore[arg-type]

        with mock.patch.object(attachments_module, "MAX_ATTACHMENT_BYTES", 4):
            with self.assertRaises(AttachmentTooLargeError):
                parse_base64_upload(
                    {"filename": "big.txt", "data_base64": "MTIzNDU="}
                )

    def test_format_attachments_for_prompt_inline_text_truncation_and_abs_path(self) -> None:
        first = save_attachment(
            self.repo,
            filename="first.txt",
            content_bytes=b"A" * 50,
            mime_type="text/plain",
        )
        second = save_attachment(
            self.repo,
            filename="second.txt",
            content_bytes=b"B" * 50,
            mime_type="text/plain",
        )
        first_path = resolve_attachment_path(self.repo, first["id"])[0]
        second_path = resolve_attachment_path(self.repo, second["id"])[0]

        rendered = format_attachments_for_prompt(
            self.repo, [first, second], max_text_chars=30
        )
        self.assertIn("## Adjuntos del usuario", rendered)
        self.assertIn("### first.txt", rendered)
        self.assertIn("- Tipo: text", rendered)
        self.assertIn("- MIME: text/plain", rendered)
        self.assertIn(f"- Ruta: {first_path}", rendered)
        self.assertIn(f"- Ruta: {second_path}", rendered)
        self.assertIn("A" * 30, rendered)
        self.assertNotIn("A" * 31, rendered)
        self.assertIn("[... truncado ...]", rendered)
        self.assertIn("Contenido omitido", rendered)
        self.assertEqual(format_attachments_for_prompt(self.repo, []), "")

    def test_build_image_data_uris(self) -> None:
        image = save_attachment(
            self.repo, filename="pixel.png", content_bytes=PNG_BYTES, mime_type="image/png"
        )
        second = save_attachment(
            self.repo, filename="second.jpg", content_bytes=JPEG_BYTES, mime_type="image/jpeg"
        )
        text = save_attachment(
            self.repo, filename="notes.txt", content_bytes=TEXT_BYTES, mime_type="text/plain"
        )
        svg = save_attachment(
            self.repo, filename="diagram.svg", content_bytes=SVG_BYTES, mime_type="image/svg+xml"
        )

        images = build_image_data_uris(
            self.repo, [image, text, svg, second, {"id": "att-000000000000"}]
        )
        self.assertEqual([item["id"] for item in images], [image["id"], second["id"]])
        self.assertEqual(images[0]["mime_type"], "image/png")
        self.assertEqual(images[0]["path"], str(resolve_attachment_path(self.repo, image["id"])[0]))
        self.assertEqual(
            images[0]["data_uri"],
            "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode("ascii"),
        )
        self.assertEqual(base64.b64decode(images[0]["base64"]), PNG_BYTES)
        self.assertEqual(base64.b64decode(images[1]["base64"]), JPEG_BYTES)

        self.assertEqual(len(build_image_data_uris(self.repo, [image, second], max_images=1)), 1)
        self.assertEqual(build_image_data_uris(self.repo, [image], max_images=0), [])
        self.assertEqual(build_image_data_uris(self.repo, [image], max_bytes_each=4), [])
        self.assertEqual(build_image_data_uris(self.repo, []), [])


# --------------------------------------------------------------------------- adapters


class HTTPAdapterAttachmentTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.workdir = Path(self._tmp.name)
        self.prompt_file = self.workdir / "prompt.md"
        self.prompt_file.write_text("prompt", encoding="utf-8")
        self.image = {
            "id": "att-000000000001",
            "name": "pixel.png",
            "mime_type": "image/png",
            "data_uri": "data:image/png;base64,"
            + base64.b64encode(PNG_BYTES).decode("ascii"),
        }

    def _invoke(
        self,
        spec: AgentSpec,
        *,
        attachments: list[dict[str, Any]],
        response_payload: dict[str, Any],
    ) -> tuple[dict[str, Any], AgentResponse]:
        captured: dict[str, Any] = {}

        def _fake_urlopen(request: urllib.request.Request, **_kwargs: Any) -> _FakeUrlopenResponse:
            captured["url"] = request.full_url
            captured["headers"] = {key.lower(): value for key, value in request.header_items()}
            captured["body"] = json.loads(request.data.decode("utf-8"))
            return _FakeUrlopenResponse(response_payload)

        with mock.patch(
            "agent_team.adapters.http.urllib.request.urlopen", side_effect=_fake_urlopen
        ):
            response = HTTPAdapter(spec).invoke(
                AgentRequest(
                    role="chat",
                    prompt="Describe la imagen",
                    prompt_file=self.prompt_file,
                    workdir=self.workdir,
                    attachments=attachments,
                )
            )
        self.assertTrue(response.ok, response.stderr)
        return captured, response

    def test_openai_payload_uses_image_url_blocks_only_when_attached(self) -> None:
        spec = AgentSpec(
            name="openai-attachments",
            adapter="http",
            api_base="https://api.example.test/v1",
            api_key_env=None,
            api_style="openai",
            model="vision-model",
        )
        captured, _response = self._invoke(
            spec,
            attachments=[self.image],
            response_payload={"choices": [{"message": {"content": "ok"}}]},
        )
        self.assertEqual(captured["url"], "https://api.example.test/v1/chat/completions")
        messages = captured["body"]["messages"]
        self.assertEqual(messages[-1]["role"], "user")
        content = messages[-1]["content"]
        self.assertIsInstance(content, list)
        self.assertEqual(content[0], {"type": "text", "text": "Describe la imagen"})
        self.assertEqual(
            content[1],
            {
                "type": "image_url",
                "image_url": {"url": self.image["data_uri"]},
            },
        )

        captured, _response = self._invoke(
            spec,
            attachments=[],
            response_payload={"choices": [{"message": {"content": "ok"}}]},
        )
        self.assertEqual(captured["body"]["messages"][-1]["content"], "Describe la imagen")

    def test_anthropic_payload_uses_base64_image_source_only_when_attached(self) -> None:
        spec = AgentSpec(
            name="anthropic-attachments",
            adapter="http",
            api_base="https://api.anthropic.test/v1",
            api_key_env=None,
            api_style="anthropic",
            model="claude-test",
        )
        captured, _response = self._invoke(
            spec,
            attachments=[self.image],
            response_payload={"content": [{"type": "text", "text": "ok"}]},
        )
        self.assertEqual(captured["url"], "https://api.anthropic.test/v1/messages")
        content = captured["body"]["messages"][-1]["content"]
        self.assertIsInstance(content, list)
        self.assertEqual(
            content[0],
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": base64.b64encode(PNG_BYTES).decode("ascii"),
                },
            },
        )
        self.assertEqual(content[1], {"type": "text", "text": "Describe la imagen"})

        captured, _response = self._invoke(
            spec,
            attachments=[],
            response_payload={"content": [{"type": "text", "text": "ok"}]},
        )
        self.assertEqual(captured["body"]["messages"][-1]["content"], "Describe la imagen")

    def test_gemini_payload_uses_inline_data_parts_only_when_attached(self) -> None:
        spec = AgentSpec(
            name="gemini-attachments",
            adapter="http",
            api_base="https://generativelanguage.googleapis.com/v1beta",
            api_key_env=None,
            api_style="gemini",
            model="gemini-test",
        )
        captured, _response = self._invoke(
            spec,
            attachments=[self.image],
            response_payload={"candidates": [{"content": {"parts": [{"text": "ok"}]}}]},
        )
        self.assertIn(":generateContent", captured["url"])
        parts = captured["body"]["contents"][-1]["parts"]
        self.assertEqual(parts[0], {"text": "Describe la imagen"})
        self.assertEqual(
            parts[1],
            {
                "inline_data": {
                    "mime_type": "image/png",
                    "data": base64.b64encode(PNG_BYTES).decode("ascii"),
                }
            },
        )

        captured, _response = self._invoke(
            spec,
            attachments=[],
            response_payload={"candidates": [{"content": {"parts": [{"text": "ok"}]}}]},
        )
        parts = captured["body"]["contents"][-1]["parts"]
        self.assertEqual(parts, [{"text": "Describe la imagen"}])


# --------------------------------------------------------------------------- chat hub


class ChatHubAttachmentTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = _init_git_repo(Path(self._tmp.name) / "repo")
        self.hub = _make_hub(self.repo)

    def _save_image_and_text(self) -> tuple[dict[str, Any], dict[str, Any]]:
        image = save_attachment(
            self.repo, filename="pixel.png", content_bytes=PNG_BYTES, mime_type="image/png"
        )
        text = save_attachment(
            self.repo,
            filename="notes.txt",
            content_bytes=b"contenido secreto del adjunto\n",
            mime_type="text/plain",
        )
        return image, text

    def test_direct_message_persists_attachments_and_includes_them_in_request(self) -> None:
        image, text = self._save_image_and_text()
        text_path = resolve_attachment_path(self.repo, text["id"])[0]
        captured: list[AgentRequest] = []

        with mock.patch(
            "agent_team.chat_hub.create_adapter",
            side_effect=lambda _spec: _CapturingAdapter(captured),
        ):
            message = self.hub.send_direct_message(
                "lead",
                "Revisa estos archivos",
                attachments=[image["id"], text["id"]],
                async_exec=False,
            )

        self.assertEqual(message["content"], "Revisa estos archivos")
        self.assertEqual(
            [item["id"] for item in message["attachments"]], [image["id"], text["id"]]
        )
        self.assertEqual(len(captured), 1)
        request = captured[0]
        self.assertEqual(request.prompt.count("## Adjuntos del usuario"), 1)
        self.assertIn("contenido secreto del adjunto", request.prompt)
        self.assertIn(f"- Ruta: {text_path}", request.prompt)
        self.assertIn("### pixel.png", request.prompt)
        self.assertEqual([item["id"] for item in request.attachments], [image["id"]])
        self.assertEqual(request.attachments[0]["mime_type"], "image/png")
        self.assertTrue(request.attachments[0]["data_uri"].startswith("data:image/png;base64,"))

        state_path = self.repo / ".agent-team" / "workspace-chat.json"
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        direct = saved["agents"]["lead"]["direct_messages"]
        user_message = next(item for item in direct if item["sender_id"] == "user")
        self.assertEqual(
            [item["id"] for item in user_message["attachments"]],
            [image["id"], text["id"]],
        )
        self.assertTrue(all(isinstance(item, dict) for item in user_message["attachments"]))

        reloaded = _make_hub(self.repo)
        reloaded_user = next(
            item for item in reloaded.agents["lead"].direct_messages if item["sender_id"] == "user"
        )
        self.assertEqual(
            [item["id"] for item in reloaded_user["attachments"]],
            [image["id"], text["id"]],
        )

    def test_team_attachment_only_message_persists_and_uses_explicit_note(self) -> None:
        _image, text = self._save_image_and_text()
        captured: list[AgentRequest] = []

        with mock.patch(
            "agent_team.chat_hub.create_adapter",
            side_effect=lambda _spec: _CapturingAdapter(captured),
        ):
            message = self.hub.send_team_message(
                "",
                attachments=[text["id"]],
                allow_delegation=False,
                auto_execute=False,
                async_exec=False,
            )

        self.assertEqual(message["content"], "")
        self.assertEqual([item["id"] for item in message["attachments"]], [text["id"]])
        self.assertEqual(len(captured), 1)
        request = captured[0]
        self.assertIn("El usuario adjuntó archivos sin texto adicional", request.prompt)
        self.assertIn("## Adjuntos del usuario", request.prompt)
        self.assertIn("contenido secreto del adjunto", request.prompt)

        user_messages = [item for item in self.hub.team_messages if item["sender_role"] == "user"]
        self.assertEqual(len(user_messages), 1)
        self.assertEqual(user_messages[0]["content"], "")
        self.assertEqual([item["id"] for item in user_messages[0]["attachments"]], [text["id"]])

        saved = json.loads(
            (self.repo / ".agent-team" / "workspace-chat.json").read_text(encoding="utf-8")
        )
        persisted = next(item for item in saved["team_messages"] if item["sender_id"] == "user")
        self.assertEqual([item["id"] for item in persisted["attachments"]], [text["id"]])
        self.assertEqual(persisted["attachments"][0]["name"], "notes.txt")

        reloaded = _make_hub(self.repo)
        reloaded_user = next(
            item for item in reloaded.team_messages if item["sender_id"] == "user"
        )
        self.assertEqual([item["id"] for item in reloaded_user["attachments"]], [text["id"]])

    def test_chat_rejects_unknown_malformed_and_empty_messages(self) -> None:
        with self.assertRaisesRegex(ValueError, "desconocido"):
            self.hub.send_direct_message(
                "lead", "hola", attachments=["att-000000000000"], async_exec=False
            )
        with self.assertRaisesRegex(ValueError, "desconocido"):
            self.hub.send_team_message(
                "hola", attachments=["att-000000000000"], async_exec=False
            )
        with self.assertRaisesRegex(ValueError, "inválido"):
            self.hub.send_direct_message(
                "lead", "hola", attachments=["../../etc/passwd"], async_exec=False
            )
        with self.assertRaisesRegex(ValueError, "vacío"):
            self.hub.send_direct_message("lead", "   ", async_exec=False)
        with self.assertRaisesRegex(ValueError, "vacío"):
            self.hub.send_team_message("   ", async_exec=False)

    def test_chat_storage_keeps_and_bounds_attachment_lists(self) -> None:
        attachment = {"id": "att-000000000001", "name": "pixel.png", "kind": "image"}
        self.assertEqual(compact_message({"content": "legacy"})["attachments"], [])
        compacted = compact_message(
            {"content": "hola", "attachments": [attachment, "bad", None, {"id": "att-2"}]}
        )
        self.assertEqual(compacted["attachments"], [attachment, {"id": "att-2"}])

        many = [{"id": f"att-{index:012d}"} for index in range(MAX_MESSAGE_ATTACHMENTS + 5)]
        self.assertEqual(len(compact_attachments(many)), MAX_MESSAGE_ATTACHMENTS)

        path = Path(self._tmp.name) / "workspace-chat.json"
        save_workspace_chat(
            path,
            active_run_id="",
            team_messages=[
                {"id": "legacy", "content": "sin adjuntos"},
                {"id": "with", "content": "", "attachments": [attachment]},
            ],
            agents={"lead": {"direct_messages": [{"id": "direct", "content": "", "attachments": [attachment]}]}},
        )
        loaded = load_workspace_chat(path)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded["team_messages"][0]["attachments"], [])
        self.assertEqual(loaded["team_messages"][1]["attachments"], [attachment])
        self.assertEqual(
            loaded["agents"]["lead"]["direct_messages"][0]["attachments"], [attachment]
        )


# --------------------------------------------------------------------------- web server


class WebServerAttachmentTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = _init_git_repo(Path(self._tmp.name) / "repo")
        self.hub = _make_hub(self.repo)
        self.server = create_web_server(
            self.hub,
            host="127.0.0.1",
            port=0,
            recent_projects_file=Path(self._tmp.name) / "recent-projects.json",
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._shutdown)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def _shutdown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.hub._pool.shutdown(wait=True)

    def _request(
        self,
        method: str,
        path: str,
        *,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, http.client.HTTPMessage | Any, bytes]:
        request = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=headers or {},
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.headers, exc.read()
            finally:
                exc.close()

    def _post_json(
        self, path: str, payload: dict[str, Any]
    ) -> tuple[int, http.client.HTTPMessage | Any, dict[str, Any]]:
        status, headers, body = self._request(
            "POST",
            path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        parsed = json.loads(body.decode("utf-8")) if body else {}
        return status, headers, parsed

    def _upload_png(self) -> dict[str, Any]:
        payload = {
            "filename": "../pixel.png",
            "mime_type": "image/png",
            "data_base64": base64.b64encode(PNG_BYTES).decode("ascii"),
        }
        status, _headers, body = self._post_json("/api/attachments", payload)
        self.assertEqual(status, 201, body)
        return body["attachment"]

    def _get_state(self) -> dict[str, Any]:
        status, _headers, body = self._request("GET", "/api/state")
        self.assertEqual(status, 200)
        return json.loads(body.decode("utf-8"))

    def test_multipart_upload_and_inline_png_download(self) -> None:
        boundary, body = _multipart_body(
            [
                ("files", "../pixel.png", "image/png", PNG_BYTES),
                ("files", "notes.txt", "text/plain", TEXT_BYTES),
            ]
        )
        status, _headers, response_body = self._request(
            "POST",
            "/api/attachments",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        self.assertEqual(status, 201)
        payload = json.loads(response_body.decode("utf-8"))
        self.assertEqual(len(payload["attachments"]), 2)
        self.assertEqual(payload["attachment"]["id"], payload["attachments"][0]["id"])
        image = payload["attachments"][0]
        text = payload["attachments"][1]
        self.assertEqual(image["name"], "pixel.png")
        self.assertEqual(image["kind"], "image")
        self.assertEqual(text["kind"], "text")
        self.assertTrue((self.repo / image["rel_path"]).is_file())

        status, headers, downloaded = self._request("GET", image["url"])
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "image/png")
        self.assertTrue(headers.get("Content-Disposition", "").startswith("inline;"))
        self.assertIn('filename="pixel.png"', headers.get("Content-Disposition", ""))
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(downloaded, PNG_BYTES)

    def test_json_base64_upload_and_unsafe_download_headers(self) -> None:
        cases = [
            ("evil.html", "text/html", HTML_BYTES),
            ("diagram.svg", "image/svg+xml", SVG_BYTES),
        ]
        for filename, mime_type, content in cases:
            with self.subTest(filename=filename):
                status, _headers, body = self._post_json(
                    "/api/attachments",
                    {
                        "filename": filename,
                        "mime_type": mime_type,
                        "data_base64": base64.b64encode(content).decode("ascii"),
                    },
                )
                self.assertEqual(status, 201)
                attachment = body["attachment"]
                self.assertNotEqual(attachment["kind"], "image")
                self.assertNotIn(attachment["mime_type"], ALLOWED_IMAGE_MIMES)

                status, headers, downloaded = self._request("GET", attachment["url"])
                self.assertEqual(status, 200)
                self.assertEqual(headers.get("Content-Type"), "application/octet-stream")
                self.assertTrue(
                    headers.get("Content-Disposition", "").startswith("attachment;")
                )
                self.assertIn(f'filename="{filename}"', headers.get("Content-Disposition", ""))
                self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
                self.assertEqual(downloaded, content)

        # The multi-file JSON form is supported too and preserves every attachment.
        status, _headers, body = self._post_json(
            "/api/attachments",
            {
                "files": [
                    {
                        "filename": "multi.txt",
                        "data_base64": base64.b64encode(b"multi").decode("ascii"),
                    },
                    {
                        "filename": "multi.png",
                        "mime_type": "image/png",
                        "data_base64": base64.b64encode(PNG_BYTES).decode("ascii"),
                    },
                ]
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual([item["name"] for item in body["attachments"]], ["multi.txt", "multi.png"])

    def test_attachment_download_404s_for_missing_and_traversal_ids(self) -> None:
        for path in (
            "/api/attachments/att-000000000000",
            "/api/attachments/not-an-attachment",
            "/api/attachments/%2e%2e%2fetc%2fpasswd",
            "/api/attachments/..%2f..%2fetc%2fpasswd",
        ):
            with self.subTest(path=path):
                status, _headers, body = self._request("GET", path)
                self.assertEqual(status, 404)
                self.assertIn("error", json.loads(body.decode("utf-8")))

    def test_upload_endpoint_rejects_unsupported_and_malformed_payloads(self) -> None:
        status, _headers, body = self._request(
            "POST",
            "/api/attachments",
            data=b"hello",
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(status, 415)
        self.assertIn("Content-Type", json.loads(body.decode("utf-8"))["error"])

        status, _headers, body = self._post_json(
            "/api/attachments", {"filename": "bad.txt", "data_base64": "%%%not-base64%%%"}
        )
        self.assertEqual(status, 400)
        self.assertIn("base64", body["error"])

        status, _headers, body = self._post_json("/api/attachments", {"filename": "bad.txt"})
        self.assertEqual(status, 400)
        self.assertIn("contenido", body["error"])

    def test_team_and_direct_chat_endpoints_accept_attachment_ids(self) -> None:
        attachment = self._upload_png()
        attachment_id = attachment["id"]

        status, _headers, body = self._post_json(
            "/api/chat/team",
            {
                "content": "hola",
                "attachments": [attachment_id],
                "allow_delegation": False,
                "auto_execute": False,
            },
        )
        self.assertEqual(status, 202)
        self.assertEqual(
            [item["id"] for item in body["message"]["attachments"]], [attachment_id]
        )

        def _team_ready() -> dict[str, Any] | None:
            snap = self._get_state()
            return snap if len(snap.get("team_messages", [])) >= 2 else None

        snapshot = _wait_for(_team_ready)
        self.assertIsNotNone(snapshot)
        team_user = next(
            item for item in snapshot["team_messages"] if item["sender_role"] == "user"
        )
        self.assertEqual([item["id"] for item in team_user["attachments"]], [attachment_id])

        status, _headers, body = self._post_json(
            "/api/chat/agent/lead", {"content": "", "attachments": [attachment_id]}
        )
        self.assertEqual(status, 202)
        self.assertEqual(body["message"]["content"], "")
        self.assertEqual(
            [item["id"] for item in body["message"]["attachments"]], [attachment_id]
        )

        def _direct_ready() -> dict[str, Any] | None:
            snap = self._get_state()
            direct = snap["agents"]["lead"].get("direct_messages", [])
            return snap if len(direct) >= 2 else None

        snapshot = _wait_for(_direct_ready)
        self.assertIsNotNone(snapshot)
        direct_user = next(
            item
            for item in snapshot["agents"]["lead"]["direct_messages"]
            if item["sender_role"] == "user"
        )
        self.assertEqual([item["id"] for item in direct_user["attachments"]], [attachment_id])

        saved = json.loads(
            (self.repo / ".agent-team" / "workspace-chat.json").read_text(encoding="utf-8")
        )
        saved_team_user = next(
            item for item in saved["team_messages"] if item["sender_id"] == "user"
        )
        saved_direct_user = next(
            item
            for item in saved["agents"]["lead"]["direct_messages"]
            if item["sender_id"] == "user"
        )
        self.assertEqual(
            [item["id"] for item in saved_team_user["attachments"]], [attachment_id]
        )
        self.assertEqual(
            [item["id"] for item in saved_direct_user["attachments"]], [attachment_id]
        )

        # Unknown IDs never reach an agent; both chat endpoints answer 400.
        for path in ("/api/chat/team", "/api/chat/agent/lead"):
            with self.subTest(path=path):
                status, _headers, body = self._post_json(
                    path,
                    {
                        "content": "hola",
                        "attachments": ["att-000000000000"],
                        "auto_execute": False,
                    },
                )
                self.assertEqual(status, 400)
                self.assertIn("desconocido", body["error"])

    def test_content_security_policy_allows_only_self_data_and_blob_images(self) -> None:
        status, headers, body = self._request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b'id="imageLightbox"', body)
        csp = headers.get("Content-Security-Policy", "")
        self.assertIn("img-src 'self' data: blob:", csp)
        self.assertIn("media-src 'self' blob: data:", csp)
        self.assertIn("object-src 'none'", csp)
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")


# --------------------------------------------------------------------------- web UI


class WebUIAttachmentContractTests(unittest.TestCase):
    def test_index_html_exposes_upload_drop_voice_and_lightbox_controls(self) -> None:
        html = _load_web_asset("index.html")
        html_ids = set(re.findall(r'\bid="([^"]+)"', html))
        required_ids = {
            "composerAddBtn",
            "composerAddMenu",
            "menuAttachLocalBtn",
            "openProjectFromGithubBtn",
            "githubRepoModal",
            "attachmentInput",
            "composerAttachments",
            "dropOverlay",
            "voiceBtn",
            "voiceStatus",
            "imageLightbox",
            "lightboxImg",
            "lightboxCaption",
            "lightboxDownload",
            "lightboxClose",
        }
        self.assertEqual(sorted(required_ids - html_ids), [])
        for removed_id in ("delegationToggle", "photoBtn", "photoInput", "attachBtn", "voiceLang"):
            with self.subTest(removed_id=removed_id):
                self.assertNotIn(removed_id, html_ids)
        self.assertRegex(html, r'<input[^>]*id="attachmentInput"[^>]*multiple')
        self.assertIn('id="voiceBtn"', html)
        self.assertIn('aria-pressed="false"', html)
        self.assertNotIn("voice-lang-select", html)
        self.assertIn('id="imageLightbox"', html)
        self.assertIn('role="dialog"', html)
        self.assertIn("<script src=\"/ui_helpers.js\"></script>", html)
        self.assertIn("<script src=\"/app.js\"></script>", html)
        self.assertNotIn("https://cdn", html)
        self.assertNotIn("http://cdn", html)

    def test_app_js_wires_uploads_drag_drop_paste_lightbox_and_dictation(self) -> None:
        app_js = _load_web_asset("app.js")
        required_tokens = [
            'fetch("/api/attachments"',
            "new FormData()",
            'form.append("files"',
            "MAX_ATTACHMENTS = 10",
            "MAX_ATTACHMENT_BYTES",
            "uploadFiles",
            "wireDropZone",
            '"dragenter"',
            '"dragover"',
            '"dragleave"',
            '"drop"',
            "dataTransfer.files",
            "filesFromClipboard",
            '"paste"',
            "clipboardData",
            "openLightbox",
            "closeLightbox",
            "lightboxImg",
            "imageLightbox",
            "window.SpeechRecognition",
            "window.webkitSpeechRecognition",
            "startDictation",
            "stopDictation",
            "appendDictationText",
            "voiceStatus",
            "getVoiceLang",
            "navigator.language",
            "attachments: readyAttachments.map((a) => a.meta.id)",
            "renderAttachmentsHtml",
            "isSafeAttachmentUrl",
        ]
        for token in required_tokens:
            with self.subTest(token=token):
                self.assertIn(token, app_js)
        self.assertNotIn("voiceLang", app_js)
        self.assertNotIn("VOICE_LANG_STORAGE_KEY", app_js)

        # Attachment IDs, not raw files, must be sent to the chat endpoints.
        self.assertIn('"/api/chat/team"', app_js)
        self.assertIn('`/api/chat/agent/${encodeURIComponent', app_js)
        self.assertIn('auto_execute: true', app_js)
        self.assertIn('if (!res.ok)', app_js)

    def test_ui_helpers_sanitize_and_render_attachment_markup(self) -> None:
        helpers = _load_web_asset("ui_helpers.js")
        required_tokens = [
            "function escapeHtml",
            "function formatFileSize",
            "function isSafeAttachmentUrl",
            "function attachmentKindFromMime",
            "function renderAttachmentsHtml",
            'url.startsWith("/api/attachments/")',
            'lower.startsWith("blob:")',
            'lower.startsWith("data:image/")',
            "data-lightbox-src",
            "data-lightbox-name",
            'class="msg-attachment-image"',
            'download="${safeName}"',
            "window.AgentTeamUI",
        ]
        for token in required_tokens:
            with self.subTest(token=token):
                self.assertIn(token, helpers)
        self.assertIn("escapeHtml(url)", helpers)
        self.assertIn("escapeHtml(name)", helpers)

    def test_styles_define_composer_drop_overlay_voice_and_lightbox_states(self) -> None:
        css = _load_web_asset("styles.css")
        required_tokens = [
            ".composer-attachments",
            ".composer-attachment-chip",
            ".composer-attachment-thumb",
            ".composer-attachment-remove",
            ".composer-attachment-loading",
            ".drop-overlay",
            ".voice-status",
            ".voice-pulse",
            "#voiceBtn.is-recording",
            ".msg-attachments",
            ".msg-attachment-image",
            ".attachment-image-btn",
            ".msg-attachment-file",
            ".image-lightbox",
            ".lightbox-dialog",
            ".lightbox-img",
            ".lightbox-caption",
        ]
        for token in required_tokens:
            with self.subTest(token=token):
                self.assertIn(token, css)
        self.assertNotIn(".voice-lang-select", css)
        self.assertIn("@keyframes voice-recording-pulse", css)
        self.assertIn("@media", css)


if __name__ == "__main__":
    unittest.main()
