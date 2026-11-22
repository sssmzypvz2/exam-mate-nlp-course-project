import io

import pytest
from PIL import Image
from pptx import Presentation

from app.config import Settings
from app.parsers import (
    AnalysisError,
    DocumentParser,
    chapter_heading,
    pdf_encoding_fallback_pages,
    validate_file,
)


class FakeOCR:
    def read(self, image):
        return "第三章 积分\n分部积分法用于积分计算", 0.72


class CountingOCR:
    warning_code = "TEST_HEURISTIC_QUALITY"

    def __init__(self, fail_first=False, empty=False):
        self.calls = 0
        self.fail_first = fail_first
        self.empty = empty

    def read(self, image):
        self.calls += 1
        if self.fail_first and self.calls == 1:
            raise AnalysisError("OCR_TIMEOUT")
        return ("" if self.empty else "第三章 积分\n分部积分法用于积分计算"), 0.60


def picture_pdf(path, colors=("white", "white"), native=True):
    import pymupdf

    with pymupdf.open() as pdf:
        for color in colors:
            page = pdf.new_page(width=200, height=200)
            if native:
                page.insert_text((20, 20), "Chapter 3 Integration")
            stream = io.BytesIO()
            Image.new("RGB", (100, 100), color).save(stream, format="PNG")
            page.insert_image(pymupdf.Rect(20, 50, 180, 180), stream=stream.getvalue())
        pdf.save(path)


def picture_pptx(path, colors=("white", "white")):
    from pptx.util import Inches

    presentation = Presentation()
    for color in colors:
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        stream = io.BytesIO()
        Image.new("RGB", (100, 100), color).save(stream, format="PNG")
        stream.seek(0)
        slide.shapes.add_picture(stream, Inches(1), Inches(1))
    presentation.save(path)


@pytest.mark.parametrize("kind", ["native_pdf", "scanned_pdf", "pptx"])
def test_repeated_image_ocr_cache_preserves_each_locator_and_warning(tmp_path, kind):
    path = tmp_path / ("lecture.pptx" if kind == "pptx" else "lecture.pdf")
    if kind == "pptx":
        picture_pptx(path)
    else:
        picture_pdf(path, native=kind == "native_pdf")
    ocr = CountingOCR()
    progress = []
    parser = DocumentParser(Settings(), ocr, on_progress=lambda **event: progress.append(event))
    parsed = parser.parse(path)
    image_segments = [segment for segment in parsed.segments if segment.method == "ocr"]
    locator = "slide" if kind == "pptx" else "page"
    assert ocr.calls == 1
    assert [segment.locator[locator] for segment in image_segments] == [1, 2]
    assert len(parsed.warnings) == 2
    assert all("TEST_HEURISTIC_QUALITY" in warning for warning in parsed.warnings)
    parsing = [event for event in progress if event["stage"] == "PARSING" and event["total"]]
    assert [event["current"] for event in parsing] == [1, 2, 2]
    assert all(event["total"] == 2 for event in parsing)
    recognition = [event for event in progress if event["stage"] == "OCR"]
    assert [event["current"] for event in recognition] == [1, 2]
    assert all(event["total"] is None for event in recognition)
    assert "复用" in recognition[-1]["message"]
    parser.parse(path)
    assert ocr.calls == 2  # A second document/job must not inherit this cache.


def test_distinct_pixels_are_not_deduplicated(tmp_path):
    path = tmp_path / "distinct.pdf"
    picture_pdf(path, colors=("white", "black"))
    ocr = CountingOCR()
    parsed = DocumentParser(Settings(), ocr).parse(path)
    assert ocr.calls == 2
    assert len([segment for segment in parsed.segments if segment.method == "ocr"]) == 2


def test_transient_failure_and_empty_ocr_are_not_cached(tmp_path):
    path = tmp_path / "repeated.pdf"
    picture_pdf(path, colors=("white", "white", "white"))
    ocr = CountingOCR(fail_first=True)
    parsed = DocumentParser(Settings(), ocr).parse(path)
    assert ocr.calls == 2
    image_segments = [segment for segment in parsed.segments if segment.method == "ocr"]
    assert [segment.locator["page"] for segment in image_segments] == [2, 3]
    assert len(parsed.warnings) == 3 and parsed.warnings[0].startswith("OCR_TIMEOUT")
    empty = CountingOCR(empty=True)
    parsed = DocumentParser(Settings(), empty).parse(path)
    assert empty.calls == 3
    assert len(parsed.warnings) == 3 and all("OCR_EMPTY" in warning for warning in parsed.warnings)


@pytest.mark.parametrize("kind", ["native_pdf", "scanned_pdf", "pptx", "image"])
def test_progress_cancellation_is_never_downgraded_to_ocr_warning(tmp_path, kind):
    class LostLease(Exception):
        pass

    def cancel(**event):
        if event["stage"] == "OCR":
            raise LostLease("job no longer owns its lease")

    path = tmp_path / (
        "lecture.pptx" if kind == "pptx" else "image.png" if kind == "image" else "lecture.pdf"
    )
    if kind == "pptx":
        picture_pptx(path)
    elif kind == "image":
        Image.new("RGB", (100, 100)).save(path)
    else:
        picture_pdf(path, native=kind == "native_pdf")
    ocr = CountingOCR()
    with pytest.raises(LostLease):
        DocumentParser(Settings(), ocr, on_progress=cancel).parse(path)
    assert ocr.calls == 0


def test_pdf_text_and_chapter_inheritance(tmp_path):
    import pymupdf

    path = tmp_path / "course.pdf"
    with pymupdf.open() as pdf:
        first = pdf.new_page()
        first.insert_text((40, 40), "Chapter 3 Integration\nIntegration by parts")
        second = pdf.new_page()
        second.insert_text((40, 40), "Worked examples")
        pdf.save(path)
    result = DocumentParser(Settings(), FakeOCR()).parse(path)
    assert len(result.segments) == 2
    assert result.segments[1].chapter == "Chapter 3 Integration"
    assert result.segments[1].locator["page"] == 2
    assert result.segments[0].method == "native"


def test_scanned_pdf_uses_ocr(tmp_path):
    import pymupdf

    blob = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(blob, format="PNG")
    path = tmp_path / "scan.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_image(page.rect, stream=blob.getvalue())
        pdf.save(path)
    result = DocumentParser(Settings(), FakeOCR()).parse(path)
    assert result.segments[0].method == "ocr"
    assert result.segments[0].quality == 0.72
    assert result.segments[0].locator["page"] == 1


def test_pptx_chapters_notes_and_tables(tmp_path):
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide.shapes.title.text = "第三章 积分方法"
    slide.placeholders[1].text = "分部积分法：由乘积求导公式推导"
    slide.notes_slide.notes_text_frame.text = "课堂补充：换元积分法"
    slide2 = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide2.shapes.title.text = "例题"
    from pptx.util import Inches

    table = slide2.shapes.add_table(1, 2, Inches(1), Inches(2), Inches(5), Inches(1)).table
    table.cell(0, 0).text = "方法"
    table.cell(0, 1).text = "换元积分法"
    path = tmp_path / "course.pptx"
    presentation.save(path)
    result = DocumentParser(Settings(), FakeOCR()).parse(path)
    assert all(segment.chapter == "第三章 积分方法" for segment in result.segments)
    assert any(segment.locator["region"] == "speaker_notes" for segment in result.segments)
    assert any("换元积分法" in segment.text for segment in result.segments)


def test_image_ocr(tmp_path):
    path = tmp_path / "board.png"
    Image.new("RGB", (100, 100)).save(path)
    parsed = DocumentParser(Settings(), FakeOCR()).parse(path)
    assert parsed.segments[0].chapter == "第三章 积分"
    assert parsed.segments[0].method == "ocr"


def test_multi_frame_tiff(tmp_path):
    path = tmp_path / "notes.tiff"
    frame = Image.new("RGB", (30, 30))
    frame.save(path, save_all=True, append_images=[frame])
    parsed = DocumentParser(Settings(), FakeOCR()).parse(path)
    assert [s.locator["page"] for s in parsed.segments] == [1, 2]


def test_ocr_failure_is_recorded(tmp_path):
    class BrokenOCR:
        def read(self, image):
            raise AnalysisError("OCR_UNAVAILABLE_OR_FAILED")

    path = tmp_path / "board.png"
    Image.new("RGB", (100, 100)).save(path)
    parsed = DocumentParser(Settings(), BrokenOCR()).parse(path)
    assert not parsed.segments
    assert "OCR_UNAVAILABLE_OR_FAILED" in parsed.warnings[0]


@pytest.mark.parametrize(
    "suffix,code",
    [
        (".pdf", "INVALID_PDF"),
        (".pptx", "INVALID_PPTX"),
        (".ppt", "INVALID_LEGACY_PPT"),
        (".exe", "UNSUPPORTED_FILE_TYPE"),
    ],
)
def test_invalid_files(tmp_path, suffix, code):
    path = tmp_path / f"wrong{suffix}"
    path.write_bytes(b"invalid file")
    with pytest.raises(AnalysisError, match=code):
        validate_file(path, Settings())


def test_image_resource_limit(tmp_path):
    path = tmp_path / "image.png"
    Image.new("RGB", (100, 100)).save(path)
    with pytest.raises(AnalysisError, match="IMAGE_TOO_LARGE"):
        validate_file(path, Settings(max_image_pixels=100))


def test_pdf_page_limit(tmp_path):
    import pymupdf

    path = tmp_path / "large.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.new_page()
        pdf.save(path)
    with pytest.raises(AnalysisError, match="TOO_MANY_PAGES"):
        DocumentParser(Settings(max_pages=1)).parse(path)


def test_chapter_heading():
    assert chapter_heading("第三章 极限") == "第三章 极限"
    assert chapter_heading("Integration examples") is None


_BROKEN_CJK_TEXT = '!5"#$%!?@" 23 #$%"! 67 ?@#$%'


def span(text, font="SimHei"):
    return {"font": font, "text": text}


def test_pdf_encoding_detector_needs_repeated_corroborated_font_mapping_signals():
    pages = [
        [span(_BROKEN_CJK_TEXT), span(_BROKEN_CJK_TEXT)],
        [span(_BROKEN_CJK_TEXT)],
        [span("Alphabetic glyphs can also be wrongly mapped")],
        [span("Normal English uses another font", "ArialMT")],
        [span("数据结构的线性表和树，均可包含正常数学符号 x+y=1")],
    ]
    assert pdf_encoding_fallback_pages(pages) == {0, 1, 2, 4}
    assert pdf_encoding_fallback_pages([[span(_BROKEN_CJK_TEXT)]]) == set()
    assert (
        pdf_encoding_fallback_pages(
            [
                [span(_BROKEN_CJK_TEXT, "ArialMT")] * 3,
                [span(_BROKEN_CJK_TEXT, "ArialMT")] * 3,
            ]
        )
        == set()
    )


@pytest.mark.parametrize(
    "text",
    [
        "Chapter 3 Integration. Integration by parts and worked examples.",
        "f(x)=x^2+x+1; y=2*x+3; x!=y; p(A|B)=p(A,B)/p(B)",
        "$$x^2+y^2=1$$; 50%+25%=75%; (a+b)/(c+d) >= 0",
        "线性代数公式：向量 x+y=z；内积定义为 x·y。",
    ],
)
def test_pdf_encoding_detector_preserves_valid_english_math_and_chinese(text):
    assert pdf_encoding_fallback_pages([[span(text)] * 4, [span(text)] * 4]) == set()


def corrupt_mapping_fixture(path, monkeypatch):
    import pymupdf

    with pymupdf.open() as pdf:
        for number in range(3):
            pdf.new_page().insert_text((40, 40), f"Self-authored visible page {number + 1}")
        pdf.save(path)
    original = pymupdf.Page.get_text

    def mapped(page, option="text", *args, **kwargs):
        if page.number < 2:
            if option == "dict":
                count = 2 if page.number == 0 else 1
                return {"blocks": [{"lines": [{"spans": [span(_BROKEN_CJK_TEXT)] * count}]}]}
            if option == "text":
                return _BROKEN_CJK_TEXT
        return original(page, option, *args, **kwargs)

    monkeypatch.setattr(pymupdf.Page, "get_text", mapped)


def test_pdf_with_corroborated_broken_mapping_uses_whole_page_ocr_and_keeps_positions(
    tmp_path, monkeypatch
):
    path = tmp_path / "broken-mapping.pdf"
    corrupt_mapping_fixture(path, monkeypatch)
    ocr = CountingOCR()
    parsed = DocumentParser(Settings(), ocr).parse(path)
    recognized = [segment for segment in parsed.segments if segment.method == "ocr"]
    assert [segment.locator["page"] for segment in recognized] == [1, 2]
    assert all(segment.locator["region"] == "full_page_encoding_fallback" for segment in recognized)
    assert all(segment.quality == 0.60 for segment in recognized)
    assert ocr.calls == 2
    native = [segment for segment in parsed.segments if segment.method == "native"]
    assert len(native) == 1 and native[0].locator["page"] == 3
    assert all(_BROKEN_CJK_TEXT not in segment.text for segment in parsed.segments)
    assert "PDF_NATIVE_TEXT_ENCODING_SUSPECT" in parsed.warnings
    assert "PDF_TEXT_ENCODING_SUSPECT:page=1" in parsed.warnings
    assert "PDF_TEXT_ENCODING_SUSPECT:page=2" in parsed.warnings


def test_pdf_broken_mapping_ocr_failure_never_turns_garbled_native_into_candidates(
    tmp_path, monkeypatch
):
    class UnavailableOCR:
        def read(self, image):
            raise AnalysisError("OCR_UNAVAILABLE_OR_FAILED")

    path = tmp_path / "broken-unavailable.pdf"
    corrupt_mapping_fixture(path, monkeypatch)
    parsed = DocumentParser(Settings(), UnavailableOCR()).parse(path)
    assert len(parsed.segments) == 1 and parsed.segments[0].locator["page"] == 3
    assert sum("OCR_UNAVAILABLE_OR_FAILED" in warning for warning in parsed.warnings) == 2
    assert all(_BROKEN_CJK_TEXT not in segment.text for segment in parsed.segments)
