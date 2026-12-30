"""Comprehensive unit & API tests for multi-format document parsing, chunking, and ingest."""

from __future__ import annotations

import io
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import docx
import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.chunking import chunk_sections
from app.services.document_parser import (
    DocumentParseError,
    JsonFieldMapping,
    ParsedSection,
    parse_docx_file,
    parse_json_bytes,
    parse_markdown_text,
    parse_pdf_file,
    parse_txt_text,
)


def _make_settings(tmp_path: Path, *, max_document_size_mb: int = 50) -> Settings:
    return Settings(
        env="test",
        data_dir=tmp_path / "data",
        frontend_dist_dir=tmp_path / "dist",
        max_document_size_mb=max_document_size_mb,
        cors_origins=["http://localhost:5173"],
    )


def _create_game(client: TestClient, name: str) -> dict[str, Any]:
    res = client.post("/api/v1/games", json={"name": name})
    assert res.status_code == 201, res.text
    return res.json()


def _wait_for_job(
    client: TestClient,
    game_id: str,
    job_id: str,
    *,
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        res = client.get(f"/api/v1/games/{game_id}/jobs/{job_id}")
        assert res.status_code == 200, res.text
        last = res.json()
        if last["status"] in ("done", "error", "cancelled"):
            return last
        time.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not finish within {timeout_s}s: {last}")


def _make_pdf_bytes(*, encrypted_password: str | None = None, blank_only: bool = False) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    if not blank_only:
        page.insert_text((72, 72), "Chapter 1 Starfall", fontsize=22)
        page.insert_text(
            (72, 118),
            "The floating citadel was forged during the Third Astral Era.",
            fontsize=12,
        )
        page.insert_text(
            (72, 142),
            "Its crystal engines still hum beneath the clouds.",
            fontsize=12,
        )
    if encrypted_password:
        return doc.tobytes(
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            user_pw=encrypted_password,
            owner_pw=encrypted_password,
        )
    return doc.tobytes()


def _make_docx_bytes() -> bytes:
    document = docx.Document()
    document.add_heading("世界观总览", level=1)
    document.add_paragraph("星陨纪元开启于天空圣殿坠落之时，大陆由此分裂为南北双境。")
    document.add_heading("主要势力", level=2)
    table = document.add_table(rows=3, cols=2)
    table.cell(0, 0).text = "势力名称"
    table.cell(0, 1).text = "核心信念"
    table.cell(1, 0).text = "苍穹议会"
    table.cell(1, 1).text = "守护古代星核遗迹"
    table.cell(2, 0).text = "灰烬旅团"
    table.cell(2, 1).text = "打破秩序重建自由荒原"
    document.add_paragraph("两大势力围绕边境能源矿脉已对峙百年。")
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Unit tests: multi-format parsers & chunking engine
# ---------------------------------------------------------------------------


def test_parse_markdown_preserves_heading_hierarchy_and_ignores_code_fences() -> None:
    md = """# 苍穹世界观

这是世界观总览。

## 势力设定

### 苍穹议会

议会驻守在浮空塔顶层。

```python
# 这不是 Markdown 标题
def cast_spell():
    return True
```

### 灰烬旅团

旅团常年活动在荒原边境。
"""
    parsed = parse_markdown_text(md)
    assert [s.heading_path for s in parsed.sections] == [
        "苍穹世界观",
        "苍穹世界观 / 势力设定 / 苍穹议会",
        "苍穹世界观 / 势力设定 / 灰烬旅团",
    ]
    assert "# 这不是 Markdown 标题" in parsed.sections[1].text


def test_parse_txt_detects_chinese_chapters_and_brackets() -> None:
    txt = """第一卷 灰烬纪元

第一章 陨落之城
夜色沉沉，钟楼上的青铜古钟突然响起。
艾琳握紧手杖望向北方。

【关键道具】
星辰罗盘能够感应古代遗迹的共鸣。

第二章 荒原重逢
风沙掠过废墟，旅团旗帜在远处若隐若现。
"""
    parsed = parse_txt_text(txt)
    assert [s.heading_path for s in parsed.sections] == [
        "第一卷 灰烬纪元 / 第一章 陨落之城",
        "第一卷 灰烬纪元 / 第一章 陨落之城 / 关键道具",
        "第一卷 灰烬纪元 / 第二章 荒原重逢",
    ]


def test_parse_pdf_valid_encrypted_and_blank(tmp_path: Path) -> None:
    valid_pdf = tmp_path / "valid.pdf"
    valid_pdf.write_bytes(_make_pdf_bytes())
    parsed = parse_pdf_file(valid_pdf)
    assert parsed.source_format == "pdf"
    assert any("floating citadel" in s.text for s in parsed.sections)
    assert any(s.heading_path for s in parsed.sections)

    blank_pdf = tmp_path / "blank.pdf"
    blank_pdf.write_bytes(_make_pdf_bytes(blank_only=True))
    with pytest.raises(DocumentParseError) as blank_exc:
        parse_pdf_file(blank_pdf)
    assert blank_exc.value.code == "PDF_NO_TEXT"

    enc_pdf = tmp_path / "encrypted.pdf"
    enc_pdf.write_bytes(_make_pdf_bytes(encrypted_password="secret"))
    with pytest.raises(DocumentParseError) as enc_exc:
        parse_pdf_file(enc_pdf)
    assert enc_exc.value.code == "PDF_ENCRYPTED"


def test_parse_docx_preserves_headings_and_tables_in_order(tmp_path: Path) -> None:
    docx_path = tmp_path / "lore.docx"
    docx_path.write_bytes(_make_docx_bytes())
    parsed = parse_docx_file(docx_path)
    assert [s.heading_path for s in parsed.sections] == [
        "世界观总览",
        "世界观总览 / 主要势力",
    ]
    assert "| 势力名称 | 核心信念 |" in parsed.sections[1].text
    assert "| 苍穹议会 | 守护古代星核遗迹 |" in parsed.sections[1].text
    assert "两大势力围绕边境能源矿脉已对峙百年。" in parsed.sections[1].text


def test_parse_json_auto_detect_and_explicit_dot_path_mapping() -> None:
    auto_payload = {
        "entries": [
            {
                "chapter": "主线序章",
                "title": "城门对峙",
                "speaker": "艾琳",
                "content": "请立刻放下武器，这里禁止携带未登记的星核装置。",
            },
            {
                "chapter": "主线序章",
                "title": "秘密通道",
                "dialogue": [
                    {"speaker": "凯恩", "text": "走地下水渠，守卫不会巡逻到那里。"},
                    {"speaker": "艾琳", "text": "小心脚下的青苔。"},
                ],
            },
        ]
    }
    parsed_auto = parse_json_bytes(json.dumps(auto_payload, ensure_ascii=False).encode("utf-8"))
    assert [s.heading_path for s in parsed_auto.sections] == [
        "主线序章 / 城门对峙",
        "主线序章 / 秘密通道",
    ]
    assert "speaker：艾琳" in parsed_auto.sections[0].text
    assert "凯恩：走地下水渠" in parsed_auto.sections[1].text

    nested_payload = {
        "payload": {
            "quests": [
                {
                    "meta": {"arc": "北境篇", "name": "失落灯塔", "giver": "守塔人"},
                    "body": {"lore": "百年前暴雪吞没了港湾，唯独灯塔核心仍在微微发光。"},
                }
            ]
        }
    }
    mapping = JsonFieldMapping(
        items_path="payload.quests",
        heading_field="meta.arc",
        title_field="meta.name",
        content_field="body.lore",
        extra_fields=("meta.giver",),
    )
    parsed_mapped = parse_json_bytes(
        json.dumps(nested_payload, ensure_ascii=False).encode("utf-8"),
        mapping=mapping,
    )
    assert len(parsed_mapped.sections) == 1
    assert parsed_mapped.sections[0].heading_path == "北境篇 / 失落灯塔"
    assert "giver：守塔人" in parsed_mapped.sections[0].text
    assert "灯塔核心仍在微微发光" in parsed_mapped.sections[0].text

    bad_mapping = JsonFieldMapping(items_path="payload.quests", content_field="body.nonexistent")
    with pytest.raises(DocumentParseError) as exc_info:
        parse_json_bytes(
            json.dumps(nested_payload, ensure_ascii=False).encode("utf-8"),
            mapping=bad_mapping,
        )
    assert exc_info.value.code == "JSON_MAPPING_ERROR"


def test_chunking_respects_heading_boundaries_sentences_overlap_and_dialogue() -> None:
    sentences = [
        f"第{i}句：苍穹议会的浮空塔在云层之上静静运转，古代星核持续为整座城邦供给柔和而稳定的以太能源。"
        for i in range(1, 22)
    ]
    long_section = ParsedSection(heading_path="世界观 / 浮空塔", text="".join(sentences))
    dialogue_section = ParsedSection(
        heading_path="主线剧情 / 对峙",
        text="\n".join(
            [
                f"角色{i}：我们必须在日落前穿过边境峡谷，否则风暴会封锁全部道路。"
                for i in range(1, 16)
            ]
        ),
    )

    chunks = chunk_sections([long_section, dialogue_section], chunk_size=260, chunk_overlap=60)
    assert len(chunks) >= 4
    assert [c.seq_index for c in chunks] == list(range(len(chunks)))

    tower_chunks = [c for c in chunks if c.heading_path == "世界观 / 浮空塔"]
    dialogue_chunks = [c for c in chunks if c.heading_path == "主线剧情 / 对峙"]
    assert len(tower_chunks) >= 2
    assert len(dialogue_chunks) >= 2

    # Never merges across different heading_paths.
    for c in tower_chunks:
        assert "角色1：" not in c.content
        assert len(c.content) <= 260
        assert c.content.endswith("。")
        assert c.token_estimate > 0

    # Adjacent chunks inside the same section carry clean sentence overlap.
    assert any(s in tower_chunks[0].content and s in tower_chunks[1].content for s in sentences)

    # Dialogue line breaks are preserved instead of glued into a single line.
    assert "\n" in dialogue_chunks[0].content


# ---------------------------------------------------------------------------
# End-to-end API tests: all 5 formats, async jobs, partial failure, isolation
# ---------------------------------------------------------------------------


def test_documents_batch_upload_all_five_formats_and_browsing(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        game = _create_game(client, "星陨编年史")
        game_id = game["id"]

        md_text = "# 世界观\n\n## 苍穹之城\n\n浮空城邦悬浮在万米高空，由三座古老星核维系平衡。"
        md_bytes = md_text.encode()
        txt_bytes = "第一章 初临废墟\n\n风雪交加，艾琳推开了尘封百年的圣殿大门。".encode()
        pdf_bytes = _make_pdf_bytes()
        docx_bytes = _make_docx_bytes()
        json_bytes = json.dumps(
            [
                {
                    "chapter": "支线：钟楼谜影",
                    "title": "断裂的指针",
                    "content": "钟楼在午夜三点停止走动，指针背面刻着议会徽记。",
                },
                {
                    "chapter": "支线：钟楼谜影",
                    "title": "守夜人手记",
                    "content": "只有携带星辰罗盘的人才能听见齿轮深处的低语。",
                },
            ],
            ensure_ascii=False,
        ).encode("utf-8")

        upload_res = client.post(
            f"/api/v1/games/{game_id}/documents/upload",
            data={"category": "worldview"},
            files=[
                ("files", ("worldview.md", md_bytes, "text/markdown")),
                ("files", ("chapter1.txt", txt_bytes, "text/plain")),
                ("files", ("starfall.pdf", pdf_bytes, "application/pdf")),
                (
                    "files",
                    (
                        "factions.docx",
                        docx_bytes,
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    ),
                ),
                ("files", ("side_quests.json", json_bytes, "application/json")),
            ],
        )
        assert upload_res.status_code == 200, upload_res.text
        upload_body = upload_res.json()
        assert upload_body["totalCount"] == 5
        assert upload_body["queuedCount"] == 5
        assert upload_body["failedCount"] == 0
        assert upload_body["jobId"] is not None

        job = _wait_for_job(client, game_id, upload_body["jobId"])
        assert job["type"] == "doc_ingest"
        assert job["status"] == "done"
        assert job["done"] == 5
        assert job["failed"] == 0

        # Verify list endpoint & facet counts.
        list_res = client.get(f"/api/v1/games/{game_id}/documents")
        assert list_res.status_code == 200, list_res.text
        list_body = list_res.json()
        assert list_body["total"] == 5
        assert list_body["totalAll"] == 5
        assert list_body["categoryCounts"]["worldview"] == 5
        assert list_body["statusCounts"]["ready"] == 5

        by_format = {item["sourceFormat"]: item for item in list_body["items"]}
        assert set(by_format.keys()) == {"md", "txt", "pdf", "docx", "json"}

        raw_docs_dir = settings.data_dir / "games" / game_id / "rawDocs"
        for fmt, doc_item in by_format.items():
            assert doc_item["status"] == "ready"
            assert doc_item["chunkCount"] >= 1
            # Raw backup exists in isolated rawDocs/<docUuid>.<ext>.
            raw_filename = doc_item["rawPath"].split("/", 1)[1]
            assert (raw_docs_dir / raw_filename).is_file()
            if fmt in ("pdf", "docx", "json"):
                assert (raw_docs_dir / f"{doc_item['id']}.extracted.md").is_file()

            # Check chunks endpoint.
            chunks_res = client.get(
                f"/api/v1/games/{game_id}/documents/{doc_item['id']}/chunks",
                params={"page": 1, "pageSize": 20},
            )
            assert chunks_res.status_code == 200, chunks_res.text
            chunks_body = chunks_res.json()
            assert chunks_body["total"] == doc_item["chunkCount"]
            assert chunks_body["items"][0]["embeddingStatus"] == "pending"
            assert chunks_body["items"][0]["isManualEdited"] is False
            assert any(c["headingPath"] for c in chunks_body["items"])

        # Verify JSON document detail provides both parsed originalText and rawJsonText.
        json_doc_id = by_format["json"]["id"]
        json_detail = client.get(f"/api/v1/games/{game_id}/documents/{json_doc_id}")
        assert json_detail.status_code == 200
        jd = json_detail.json()
        assert "断裂的指针" in jd["originalText"]
        assert jd["rawJsonText"] is not None
        assert '"chapter": "支线：钟楼谜影"' in jd["rawJsonText"]
        assert jd["headingPaths"] == [
            "支线：钟楼谜影 / 断裂的指针",
            "支线：钟楼谜影 / 守夜人手记",
        ]

        # Verify headingPath & keyword filtering on chunks endpoint.
        filtered_chunks = client.get(
            f"/api/v1/games/{game_id}/documents/{json_doc_id}/chunks",
            params={"headingPath": "支线：钟楼谜影 / 守夜人手记"},
        )
        assert filtered_chunks.status_code == 200
        assert filtered_chunks.json()["total"] == 1
        assert "星辰罗盘" in filtered_chunks.json()["items"][0]["content"]

        # Verify raw file download returns exact uploaded bytes.
        raw_dl = client.get(f"/api/v1/games/{game_id}/documents/{by_format['docx']['id']}/raw")
        assert raw_dl.status_code == 200
        assert raw_dl.content == docx_bytes

        # Verify PATCH title & category update.
        patch_res = client.patch(
            f"/api/v1/games/{game_id}/documents/{json_doc_id}",
            json={"title": "钟楼支线合集", "category": "side_quest"},
        )
        assert patch_res.status_code == 200
        assert patch_res.json()["title"] == "钟楼支线合集"
        assert patch_res.json()["category"] == "side_quest"

        # Verify game stats reflect documents and chunks.
        game_res = client.get(f"/api/v1/games/{game_id}")
        assert game_res.status_code == 200
        assert game_res.json()["stats"]["documentCount"] == 5
        assert game_res.json()["stats"]["chunkCount"] >= 6

        # Verify DELETE cleans DB row, chunks, raw file, and extracted cache.
        del_res = client.delete(f"/api/v1/games/{game_id}/documents/{json_doc_id}")
        assert del_res.status_code == 200
        assert del_res.json() == {"deleted": True, "id": json_doc_id}
        assert not (raw_docs_dir / f"{json_doc_id}.json").exists()
        assert not (raw_docs_dir / f"{json_doc_id}.extracted.md").exists()
        assert client.get(f"/api/v1/games/{game_id}/documents/{json_doc_id}").status_code == 404


def test_partial_failures_prevalidation_and_corrupted_files_do_not_block_valid_docs(
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        game = _create_game(client, "容错测试工程")
        game_id = game["id"]

        # Mix unsupported ext, empty file, corrupt PDF, malformed JSON, and valid Markdown.
        res = client.post(
            f"/api/v1/games/{game_id}/documents/upload",
            data={"category": "main_story"},
            files=[
                ("files", ("malware.exe", b"MZ...", "application/octet-stream")),
                ("files", ("empty.md", b"", "text/markdown")),
                ("files", ("broken.pdf", b"%PDF-not-actually-valid", "application/pdf")),
                ("files", ("broken.json", b"{ invalid json", "application/json")),
                (
                    "files",
                    ("good.md", "# 序章\n\n黎明前的港口十分寂静。".encode(), "text/markdown"),
                ),
            ],
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["totalCount"] == 5
        assert body["failedCount"] == 2
        assert body["queuedCount"] == 3
        assert body["jobId"] is not None

        pre_failed = {
            item["filename"]: item for item in body["items"] if item["status"] == "failed"
        }
        assert pre_failed["malware.exe"]["errorCode"] == "UNSUPPORTED_DOCUMENT_FORMAT"
        assert pre_failed["empty.md"]["errorCode"] == "EMPTY_DOCUMENT"

        job = _wait_for_job(client, game_id, body["jobId"])
        assert job["status"] == "done"
        assert job["total"] == 3
        assert job["done"] == 1
        assert job["failed"] == 2
        assert len(job["errors"]) == 2
        assert len(job["failedDocumentIds"]) == 2

        docs = client.get(f"/api/v1/games/{game_id}/documents").json()
        assert docs["totalAll"] == 3
        assert docs["statusCounts"]["ready"] == 1
        assert docs["statusCounts"]["error"] == 2

        by_name = {item["sourceFilename"]: item for item in docs["items"]}
        assert by_name["good.md"]["status"] == "ready"
        assert by_name["good.md"]["chunkCount"] == 1
        assert by_name["broken.pdf"]["status"] == "error"
        assert by_name["broken.pdf"]["errorMessage"]
        assert by_name["broken.json"]["status"] == "error"
        assert "JSON" in (by_name["broken.json"]["errorMessage"] or "")


def test_explicit_json_mapping_custom_chunk_params_and_per_game_isolation(
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        game_a = _create_game(client, "游戏A")
        game_b = _create_game(client, "游戏B")

        payload = {
            "data": {
                "dialogues": [
                    {
                        "arc": "第一幕",
                        "header": "酒馆密谈",
                        "script": "。".join(
                            [f"线索片段{i}记录了古代钥匙的下落" for i in range(1, 20)]
                        )
                        + "。",
                    }
                ]
            }
        }
        mapping_json = json.dumps(
            {
                "itemsPath": "data.dialogues",
                "headingField": "arc",
                "titleField": "header",
                "contentField": "script",
            }
        )

        up_res = client.post(
            f"/api/v1/games/{game_a['id']}/documents/upload",
            data={
                "category": "dialogue",
                "jsonMapping": mapping_json,
                "chunkSize": "220",
                "chunkOverlap": "40",
            },
            files=[
                (
                    "files",
                    (
                        "tavern.json",
                        json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                        "application/json",
                    ),
                )
            ],
        )
        assert up_res.status_code == 200, up_res.text
        job = _wait_for_job(client, game_a["id"], up_res.json()["jobId"])
        assert job["status"] == "done"

        doc_id = up_res.json()["items"][0]["documentId"]
        chunks_a = client.get(f"/api/v1/games/{game_a['id']}/documents/{doc_id}/chunks").json()
        assert chunks_a["total"] >= 2
        assert all(c["headingPath"] == "第一幕 / 酒馆密谈" for c in chunks_a["items"])

        # Strict isolation: Game B sees zero documents and gets 404 for Game A's docId.
        assert client.get(f"/api/v1/games/{game_b['id']}/documents").json()["totalAll"] == 0
        assert client.get(f"/api/v1/games/{game_b['id']}/documents/{doc_id}").status_code == 404
        assert (
            client.get(f"/api/v1/games/{game_b['id']}/documents/{doc_id}/chunks").status_code
            == 404
        )
        assert (
            client.get(f"/api/v1/games/{game_b['id']}/documents/{doc_id}/raw").status_code == 404
        )


def test_stale_indexing_documents_recovered_after_restart(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app1 = create_app(settings)

    with TestClient(app1) as client1:
        game = _create_game(client1, "重启恢复测试")
        game_id = game["id"]

    # Simulate an abrupt server crash leaving a document in 'indexing' and job in 'running'.
    db_path = settings.data_dir / "games" / game_id / "knowledge.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            INSERT INTO documents (
                id, title, category, source_filename, source_format,
                raw_path, chunk_count, status, error_message, created_at, updated_at
            ) VALUES (
                '11111111-1111-4111-8111-111111111111',
                '中断文档', 'worldview', 'interrupted.md', 'md',
                'rawDocs/11111111-1111-4111-8111-111111111111.md',
                0, 'indexing', NULL, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO jobs (
                id, type, status, total, done, failed,
                message, error_log, created_at, updated_at
            ) VALUES (
                '22222222-2222-4222-8222-222222222222',
                'doc_ingest', 'running', 1, 0, 0,
                '解析中', '', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
            )
            """
        )
        conn.commit()
    finally:
        conn.close()

    # Second app startup: accessing jobs triggers stale recovery cleanly.
    app2 = create_app(settings)
    with TestClient(app2) as client2:
        jobs_res = client2.get(f"/api/v1/games/{game_id}/jobs")
        assert jobs_res.status_code == 200
        assert jobs_res.json()["items"][0]["status"] == "error"

        doc_res = client2.get(
            f"/api/v1/games/{game_id}/documents/11111111-1111-4111-8111-111111111111"
        )
        assert doc_res.status_code == 200
        assert doc_res.json()["status"] == "error"
        assert "服务重启" in (doc_res.json()["errorMessage"] or "")
