"""Provider request contracts using the installed SDK and in-memory HTTP transports."""

import json

import httpx
import langchain_openai
import pytest
from pydantic import ValidationError

from app.agent import AnalysisChunk, EmbeddingService, KnowledgeExtractor, validate_extraction_items
from app.config import Settings
from app.schemas import Extraction


@pytest.fixture(autouse=True)
def isolate_optional_provider_environment(monkeypatch):
    for name in (
        "MODEL_ENABLE_THINKING",
        "EMBEDDING_BATCH_SIZE",
        "EMBEDDING_REQUEST_DIMENSIONS",
    ):
        monkeypatch.delenv(name, raising=False)


def provider_settings(**overrides):
    return Settings(
        _env_file=None,
        chat_model="test-chat",
        embedding_model="test-embedding",
        model_api_key="test-key-never-sent-to-a-network",
        model_base_url="https://provider.example.invalid/v1",
        embedding_dimensions=2,
        **overrides,
    )


def test_provider_options_default_to_omitted_extensions_and_small_batches():
    cfg = provider_settings()
    assert cfg.model_enable_thinking is None
    assert cfg.embedding_request_dimensions is None
    assert cfg.embedding_batch_size == 10


@pytest.mark.parametrize("value", [0, -1])
def test_embedding_batch_size_must_be_positive(value):
    with pytest.raises(ValidationError, match="Invalid size, timeout or chunk limits"):
        provider_settings(embedding_batch_size=value)


@pytest.mark.parametrize("value", [0, -1, 3])
def test_requested_dimensions_must_be_positive_and_match_expected_vectors(value):
    with pytest.raises(ValidationError, match="embedding_request_dimensions"):
        provider_settings(embedding_request_dimensions=value)


def test_provider_options_parse_from_environment(monkeypatch):
    monkeypatch.setenv("MODEL_ENABLE_THINKING", "false")
    monkeypatch.setenv("EMBEDDING_BATCH_SIZE", "7")
    monkeypatch.setenv("EMBEDDING_REQUEST_DIMENSIONS", "2")
    cfg = provider_settings()
    assert cfg.model_enable_thinking is False
    assert cfg.embedding_batch_size == 7
    assert cfg.embedding_request_dimensions == cfg.embedding_dimensions == 2


@pytest.mark.parametrize("batch_size,expected_sizes", [(10, [10, 10, 3]), (4, [4] * 5 + [3])])
def test_embedding_batches_preserve_all_inputs_in_order(batch_size, expected_sizes):
    calls = []

    class Client:
        def embed_documents(self, texts):
            calls.append(list(texts))
            return [[float(text) + 1, 1.0] for text in texts]

    service = EmbeddingService(provider_settings(embedding_batch_size=batch_size), Client())
    texts = [str(index) for index in range(23)]
    assert service.embed_documents(texts) == [[index + 1.0, 1.0] for index in range(23)]
    assert [len(batch) for batch in calls] == expected_sizes
    assert [text for batch in calls for text in batch] == texts
    assert service.embed_documents([]) == []
    assert [len(batch) for batch in calls] == expected_sizes


@pytest.mark.parametrize("request_dimensions", [None, 2])
def test_embedding_sdk_sends_only_explicit_dimensions_and_respects_batch_size(
    monkeypatch, request_dimensions
):
    requests = []

    def respond(request):
        payload = json.loads(request.content)
        requests.append(payload)
        assert request.url.path == "/v1/embeddings"
        return httpx.Response(
            200,
            json={
                "object": "list",
                "model": "test-embedding",
                "data": [
                    {"object": "embedding", "index": index, "embedding": [1.0, 2.0]}
                    for index, _text in enumerate(payload["input"])
                ],
                "usage": {"prompt_tokens": 1, "total_tokens": 1},
            },
        )

    original = langchain_openai.OpenAIEmbeddings
    with httpx.Client(transport=httpx.MockTransport(respond)) as http_client:
        monkeypatch.setattr(
            langchain_openai,
            "OpenAIEmbeddings",
            lambda **kwargs: original(http_client=http_client, **kwargs),
        )
        cfg = provider_settings(embedding_request_dimensions=request_dimensions)
        assert cfg.embedding_batch_size == 10
        service = EmbeddingService(cfg)
        texts = [f"课程片段 {index}" for index in range(23)]
        assert service.embed_documents(texts) == [[1.0, 2.0]] * 23
        assert service.embed_query("查询片段") == [1.0, 2.0]

    assert [len(payload["input"]) for payload in requests] == [10, 10, 3, 1]
    assert [text for payload in requests[:3] for text in payload["input"]] == texts
    for payload in requests:
        assert payload["model"] == "test-embedding"
        if request_dimensions is None:
            assert "dimensions" not in payload
        else:
            assert payload["dimensions"] == request_dimensions


@pytest.mark.parametrize("enable_thinking", [None, False, True])
def test_chat_sdk_uses_optional_extra_body_and_keeps_function_calling(
    monkeypatch, enable_thinking
):
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        assert request.url.path == "/v1/chat/completions"
        return httpx.Response(
            200,
            json={
                "id": "chat-test",
                "object": "chat.completion",
                "created": 0,
                "model": "test-chat",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call-extraction",
                                    "type": "function",
                                    "function": {"name": "Extraction", "arguments": '{"topics":[]}'},
                                }
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    original = langchain_openai.ChatOpenAI
    with httpx.Client(transport=httpx.MockTransport(respond)) as http_client:
        monkeypatch.setattr(
            langchain_openai,
            "ChatOpenAI",
            lambda **kwargs: original(http_client=http_client, **kwargs),
        )
        extractor = KnowledgeExtractor(provider_settings(model_enable_thinking=enable_thinking))
        result = extractor.chain.invoke([("human", "示例课程片段")])
    assert result["parsed"] == Extraction(topics=[])
    assert result["parsing_error"] is None
    assert result["raw"].tool_calls[0]["name"] == "Extraction"
    assert len(requests) == 1
    payload = requests[0]
    if enable_thinking is None:
        assert "enable_thinking" not in payload
    else:
        assert payload["enable_thinking"] is enable_thinking
    assert payload["tools"][0]["type"] == "function"
    assert payload["tools"][0]["function"]["name"] == "Extraction"
    assert "response_format" not in payload


def test_real_sdk_salvages_good_topics_when_one_evidence_quote_is_too_short(monkeypatch):
    from uuid import uuid4
    requests = []
    text = "归零制。Binary encoding uses two symbols."
    candidates = [
        {"name": "归零制", "chapter": "Chapter 1", "evidence_quote": "归零制"},
        {"name": "Binary encoding", "chapter": "Chapter 1", "evidence_quote": "Binary encoding uses two symbols"},
    ]
    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={
            "id": "self-authored-mixed-topics", "object": "chat.completion", "created": 0, "model": "test-chat",
            "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": None, "tool_calls": [{"id": "call-mixed", "type": "function",
                    "function": {"name": "Extraction", "arguments": json.dumps({"topics": candidates}, ensure_ascii=False)}}],
            }}], "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        })
    original = langchain_openai.ChatOpenAI
    with httpx.Client(transport=httpx.MockTransport(respond)) as http_client:
        monkeypatch.setattr(langchain_openai, "ChatOpenAI", lambda **kwargs: original(http_client=http_client, **kwargs))
        extractor = KnowledgeExtractor(provider_settings())
        chunks = [AnalysisChunk(uuid4(), text, "Chapter 1", {"page": page}, "native", .95, 0, len(text)) for page in (1, 2)]
        result, warnings = extractor.extract("Self-authored test", uuid4(), "fixture.pdf", chunks)
    assert len(requests) == 1
    topics = result.chapters[0].topics
    assert [topic.name for topic in topics] == ["Binary encoding"]
    assert [source.page for source in topics[0].source] == [1, 2]
    assert len([warning for warning in warnings if warning.startswith("EXTRACTION_TOPIC_REJECTED")]) == 2
    assert all("string_too_short" in warning for warning in warnings)
    assert "归零制" not in str(warnings) and text not in str(warnings)
    schema = requests[0]["tools"][0]["function"]["parameters"]
    assert schema["properties"]["topics"]["items"]["properties"]["evidence_quote"]["minLength"] == 5


def test_custom_chain_invalid_items_are_skipped_without_repairing_quotes():
    response, warnings = validate_extraction_items({"topics": [
        {"name": "Too short", "chapter": "One", "evidence_quote": "1234"},
        {"name": "Valid", "chapter": "One", "evidence_quote": "12345"},
        {"name": "Unsupported role", "chapter": "One", "evidence_quote": "12345", "content_role": "GUESS"},
    ]})
    assert [topic.name for topic in response.topics] == ["Valid"]
    assert response.topics[0].evidence_quote == "12345"
    assert len(warnings) == 2 and all("EXTRACTION_TOPIC_REJECTED" in warning for warning in warnings)


@pytest.mark.parametrize("response", [None, {}, {"topics": "wrong"}, {"raw": {"tool_calls": []}, "parsed": None}])
def test_invalid_extraction_envelopes_do_not_invent_or_repair_data(response):
    from app.parsers import AnalysisError
    with pytest.raises(AnalysisError, match="EXTRACTION_RESPONSE_INVALID"):
        validate_extraction_items(response)
