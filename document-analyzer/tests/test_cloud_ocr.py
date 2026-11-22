"""Opt-in cloud OCR contracts; all HTTP requests use an in-memory transport."""

import base64
import io
import json

import httpx
import openai
import pytest
from PIL import Image
from pydantic import ValidationError

from app.config import Settings
from app.parsers import AnalysisError, DashScopeOCR, DocumentParser, TesseractOCR


def config(**overrides):
    values = {
        "ocr_provider": "dashscope",
        "ocr_model": "qwen-vl-ocr-2025-11-20",
        "model_api_key": "test-key-never-sent-to-a-network",
        "model_base_url": "https://provider.example.invalid/v1",
        "ocr_max_retries": 0,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def completion(text="第三章 积分\n分部积分法用于积分计算", finish_reason="stop"):
    return {
        "id": "ocr-test",
        "object": "chat.completion",
        "created": 0,
        "model": "qwen-vl-ocr-2025-11-20",
        "choices": [
            {
                "index": 0,
                "finish_reason": finish_reason,
                "message": {"role": "assistant", "content": text},
            }
        ],
    }


@pytest.fixture
def fake_api(monkeypatch):
    calls = []
    options = []
    state = {"body": completion(), "status": 200, "timeout": False}

    def respond(request):
        assert request.url.path == "/v1/chat/completions"
        calls.append(json.loads(request.content))
        if state["timeout"]:
            raise httpx.ReadTimeout("in-memory timeout", request=request)
        return httpx.Response(state["status"], json=state["body"])

    original = openai.OpenAI
    with httpx.Client(transport=httpx.MockTransport(respond)) as http_client:

        def create_client(**kwargs):
            options.append(kwargs)
            return original(http_client=http_client, **kwargs)

        monkeypatch.setattr(openai, "OpenAI", create_client)
        yield calls, state, options


def test_local_ocr_remains_default_and_cloud_client_is_lazy(fake_api, monkeypatch):
    monkeypatch.delenv("OCR_PROVIDER", raising=False)
    assert isinstance(DocumentParser(Settings(_env_file=None)).ocr, TesseractOCR)
    assert isinstance(DocumentParser(config()).ocr, DashScopeOCR)
    assert fake_api[2] == []


@pytest.mark.parametrize(
    "changes",
    [
        {"ocr_provider": "automatic"},
        {"ocr_max_output_tokens": 0},
        {"ocr_max_output_tokens": 4097},
        {"ocr_max_retries": -1},
        {"ocr_max_retries": 3},
    ],
)
def test_cloud_ocr_configuration_limits(changes):
    with pytest.raises(ValidationError):
        config(**changes)


def test_cloud_ocr_uses_local_png_and_documented_plain_text_request(fake_api):
    calls, _state, options = fake_api
    cfg = config(ocr_max_output_tokens=1024, model_timeout_seconds=17)
    text, quality = DashScopeOCR(cfg).read(Image.new("RGBA", (100, 80), "white"))
    assert text.startswith("第三章 积分")
    assert quality == 0.60
    assert len(calls) == 1
    payload = calls[0]
    assert payload["model"] == cfg.ocr_model
    assert payload["max_tokens"] == 1024
    assert payload["stream"] is False
    assert len(payload["messages"]) == 1
    assert payload["messages"][0]["role"] == "user"
    image, prompt = payload["messages"][0]["content"]
    assert image["max_pixels"] == 4_000_000
    assert image["image_url"]["url"].startswith("data:image/png;base64,")
    with Image.open(io.BytesIO(base64.b64decode(image["image_url"]["url"].split(",")[1]))) as png:
        assert png.size == (100, 80)
        assert png.mode == "RGB"
    assert prompt["type"] == "text" and "逐字转录" in prompt["text"]
    assert "ocr_options" not in payload and "tools" not in payload
    assert "response_format" not in payload and "enable_thinking" not in payload
    assert options[0]["timeout"] == 17
    assert options[0]["max_retries"] == 0
    assert options[0]["base_url"] == cfg.model_base_url


def test_cloud_ocr_downscales_before_sending_and_never_fetches_remote_urls(fake_api):
    ocr = DashScopeOCR(config())
    with pytest.raises(AnalysisError, match="INVALID_IMAGE"):
        ocr.read("https://untrusted.example/image.png")
    assert fake_api[0] == []
    ocr.read(Image.new("RGB", (3000, 2000), "white"))
    data = fake_api[0][0]["messages"][0]["content"][0]["image_url"]["url"].split(",")[1]
    with Image.open(io.BytesIO(base64.b64decode(data))) as png:
        assert png.width * png.height <= 4_000_000


@pytest.mark.parametrize(
    "changes",
    [
        {"ocr_model": ""},
        {"model_api_key": ""},
        {"model_base_url": ""},
    ],
)
def test_cloud_ocr_requires_explicit_model_key_and_endpoint_before_request(fake_api, changes):
    with pytest.raises(AnalysisError, match="CLOUD_OCR_NOT_CONFIGURED"):
        DashScopeOCR(config(**changes)).read(Image.new("RGB", (100, 100)))
    assert fake_api[0] == []


def test_image_size_and_encoded_payload_fail_before_network(fake_api, monkeypatch):
    with pytest.raises(AnalysisError, match="IMAGE_TOO_LARGE"):
        DashScopeOCR(config(max_image_pixels=99)).read(Image.new("RGB", (100, 100)))
    monkeypatch.setattr(DashScopeOCR, "max_encoded_bytes", 16)
    with pytest.raises(AnalysisError, match="OCR_IMAGE_PAYLOAD_TOO_LARGE"):
        DashScopeOCR(config()).read(Image.new("RGB", (100, 100)))
    assert fake_api[0] == []


@pytest.mark.parametrize(
    "body,code",
    [
        (completion(" \n"), "OCR_EMPTY"),
        (completion("partial", "length"), "OCR_OUTPUT_TRUNCATED"),
        (completion(None), "OCR_RESPONSE_INVALID"),
        (completion("blocked", "content_filter"), "OCR_RESPONSE_INVALID"),
        (dict(completion(), choices=[]), "OCR_RESPONSE_INVALID"),
        (completion("x" * 32769), "OCR_OUTPUT_TOO_LARGE"),
    ],
)
def test_cloud_ocr_rejects_empty_incomplete_or_invalid_output(fake_api, body, code):
    fake_api[1]["body"] = body
    with pytest.raises(AnalysisError, match=code):
        DashScopeOCR(config()).read(Image.new("RGB", (100, 100)))


def test_timeout_has_no_sdk_retry_by_default_and_becomes_analysis_error(fake_api):
    fake_api[1]["timeout"] = True
    with pytest.raises(AnalysisError, match="OCR_TIMEOUT"):
        DashScopeOCR(config()).read(Image.new("RGB", (100, 100)))
    assert len(fake_api[0]) == 1


def test_cloud_ocr_images_and_scanned_pdf_keep_locators_and_quality_warnings(tmp_path, fake_api):
    import pymupdf

    image_path = tmp_path / "notes.png"
    Image.new("RGB", (100, 80), "white").save(image_path)
    pdf_path = tmp_path / "scanned.pdf"
    with pymupdf.open() as pdf:
        for _ in range(2):
            page = pdf.new_page(width=200, height=160)
            page.insert_image(page.rect, filename=str(image_path))
        pdf.save(pdf_path)
    parser = DocumentParser(config())
    image = parser.parse(image_path)
    pdf = parser.parse(pdf_path)
    assert [segment.locator["page"] for segment in pdf.segments] == [1, 2]
    assert image.segments[0].locator == {"page": 1, "region": "full_image"}
    assert all(segment.method == "ocr" and segment.quality == 0.60 for segment in pdf.segments)
    assert len(pdf.warnings) == 2
    assert all(DashScopeOCR.warning_code in warning for warning in pdf.warnings)
    # The standalone image parse and the PDF are separate cache scopes. Two
    # identical PDF pages retain both locators but reuse their successful OCR.
    assert len(fake_api[0]) == 2


def test_native_pdf_does_not_require_or_call_cloud_ocr(tmp_path, fake_api):
    import pymupdf

    path = tmp_path / "native.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((40, 40), "Chapter 1\nLinear lists")
        pdf.save(path)
    parsed = DocumentParser(config(ocr_model="", model_api_key="")).parse(path)
    assert parsed.segments[0].method == "native"
    assert fake_api[0] == []


def test_cloud_ocr_failure_keeps_page_warning_in_existing_parser_contract(tmp_path, fake_api):
    path = tmp_path / "notes.png"
    Image.new("RGB", (100, 100)).save(path)
    fake_api[1]["timeout"] = True
    parsed = DocumentParser(config()).parse(path)
    assert parsed.segments == []
    assert parsed.warnings == ["OCR_TIMEOUT:{'page': 1, 'region': 'full_image'}"]
