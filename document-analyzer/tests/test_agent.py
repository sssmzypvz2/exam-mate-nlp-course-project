import uuid

import pytest

from app.agent import EmbeddingService, KnowledgeExtractor, make_chunks, merge_results
from app.config import Settings
from app.parsers import AnalysisError, ParsedDocument, Segment
from app.schemas import AnalysisResult, Extraction


class FakeChain:
    def __init__(self, topics):
        self.topics = topics

    def invoke(self, messages):
        assert messages[0][0] == "system"
        assert "document_content" in messages[1][1]
        return Extraction(topics=self.topics)


def extract(topics, quality=0.95):
    parsed = ParsedDocument(
        [
            Segment(
                "第三章 积分方法\n分部积分法由乘积求导公式推导，用于积分计算。",
                "第三章 积分方法",
                {"page": 3},
                quality=quality,
            )
        ]
    )
    chunks = make_chunks(parsed, Settings())
    return KnowledgeExtractor(Settings(), FakeChain(topics)).extract(
        "高等数学",
        uuid.uuid4(),
        "lecture.pdf",
        chunks,
    )


def test_grounded_extraction_and_locator():
    result, notices = extract(
        [
            {
                "name": "分部积分法",
                "chapter": "第三章 积分方法",
                "evidence_quote": "分部积分法由乘积求导公式推导",
            }
        ]
    )
    topic = result.chapters[0].topics[0]
    assert topic.name == "分部积分法"
    assert topic.confidence == 0.95
    assert topic.source[0].page == 3
    assert topic.source[0].start_char == 0
    assert not notices


def test_fabricated_quote_is_rejected():
    result, notices = extract(
        [
            {
                "name": "泰勒展开",
                "chapter": "第五章",
                "evidence_quote": "泰勒展开可用于近似函数",
            }
        ]
    )
    assert result.chapters == []
    assert any("UNGROUNDED_TOPIC_REJECTED" in notice for notice in notices)


def test_fabricated_chapter_falls_back():
    result, _ = extract(
        [
            {
                "name": "分部积分法",
                "chapter": "第十章 随机过程",
                "evidence_quote": "分部积分法由乘积求导公式推导",
            }
        ]
    )
    assert result.chapters[0].name == "第三章 积分方法"


def test_duplicate_topics_do_not_duplicate_sources():
    topic = {
        "name": "分部积分法",
        "chapter": "第三章 积分方法",
        "evidence_quote": "分部积分法由乘积求导公式推导",
    }
    result, _ = extract([topic, topic])
    assert len(result.chapters[0].topics) == 1
    assert len(result.chapters[0].topics[0].source) == 1


def test_confidence_is_parser_quality_not_llm_probability():
    result, _ = extract(
        [
            {
                "name": "分部积分法",
                "chapter": "第三章 积分方法",
                "evidence_quote": "分部积分法由乘积求导公式推导",
            }
        ],
        quality=0.42,
    )
    assert result.chapters[0].topics[0].confidence == 0.42


def test_chunk_offsets_and_limits():
    text = "第一章\n" + "这是用于验证分块位置的课程资料。" * 20
    parsed = ParsedDocument([Segment(text, "第一章", {"page": 1})])
    chunks = make_chunks(parsed, Settings(chunk_size=50, chunk_overlap=10))
    assert len(chunks) > 1
    for chunk in chunks:
        assert text[chunk.start_char : chunk.end_char] == chunk.text
    with pytest.raises(AnalysisError, match="TOO_MANY_CHUNKS"):
        make_chunks(parsed, Settings(chunk_size=50, chunk_overlap=10, max_chunks=1))


def test_result_merge_is_conservative_and_nonmutating():
    result, _ = extract(
        [
            {
                "name": "分部积分法",
                "chapter": "第三章 积分方法",
                "evidence_quote": "分部积分法由乘积求导公式推导",
            }
        ]
    )
    merged = merge_results("高等数学", [result, result])
    assert len(merged.chapters[0].topics[0].source) == 1
    assert len(result.chapters[0].topics[0].source) == 1
    assert AnalysisResult.model_validate(merged.model_dump()).course == "高等数学"


@pytest.mark.parametrize(
    "vector,code",
    [
        ([1], "EMBEDDING_DIMENSION_MISMATCH"),
        ([0, 0], "INVALID_EMBEDDING"),
        ([float("nan"), 1], "INVALID_EMBEDDING"),
    ],
)
def test_bad_embeddings_are_rejected(vector, code):
    class Client:
        def embed_query(self, text):
            return vector

    service = EmbeddingService(
        Settings(embedding_dimensions=2, embedding_request_dimensions=None), Client()
    )
    with pytest.raises(AnalysisError, match=code):
        service.embed_query("积分方法")


def test_embedding_count_is_checked():
    class Client:
        def embed_documents(self, texts):
            return []

    service = EmbeddingService(
        Settings(embedding_dimensions=2, embedding_request_dimensions=None), Client()
    )
    with pytest.raises(AnalysisError, match="EMBEDDING_COUNT_MISMATCH"):
        service.embed_documents(["text"])
