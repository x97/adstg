from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError as PydanticValidationError

from app.domain.errors import ValidationError
from app.services.content import merge_hashtags
from app.services.importer import (
    ThemeImport,
    parse_import_payload,
    prepare_theme_import,
)

JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"0" * 64


def _valid_payload(tmp_path: Path) -> dict:
    (tmp_path / "green-tea.jpg").write_bytes(JPEG_BYTES)
    return {
        "topic": "茶艺",
        "description": "茶叶分类、品茶方法、茶具知识",
        "version": "V1",
        "hashtags": ["#茶艺"],
        "posts": [
            {
                "text": "绿茶是不发酵茶。\n冲泡水温建议 80–85℃。",
                "hashtags": ["#绿茶"],
                "image": "green-tea.jpg",
                "image_source": "stock",
                "image_source_url": "https://commons.wikimedia.org/wiki/File:Green_tea.jpg",
                "image_author": "Example Author",
                "image_license": "CC BY-SA 4.0",
                "image_license_url": "https://creativecommons.org/licenses/by-sa/4.0",
            },
            {
                "text": "紫砂壶适合冲泡乌龙茶和普洱。",
                "button": {"label": "了解更多", "url": "https://example.com/tea"},
            },
        ],
    }


def test_parse_accepts_object_and_array(tmp_path: Path) -> None:
    payload = _valid_payload(tmp_path)
    assert len(parse_import_payload(payload)) == 1
    assert len(parse_import_payload([payload, payload])) == 2


def test_parse_preserves_newlines(tmp_path: Path) -> None:
    payload = _valid_payload(tmp_path)
    parsed = ThemeImport.model_validate(payload)
    assert parsed.posts[0].text == "绿茶是不发酵茶。\n冲泡水温建议 80–85℃。"


def test_prepare_theme_import_resolves_image_and_button(tmp_path: Path) -> None:
    payload = ThemeImport.model_validate(_valid_payload(tmp_path))
    spec = prepare_theme_import(payload, tmp_path)
    assert spec.posts[0].image_path == (tmp_path / "green-tea.jpg").resolve()
    assert spec.posts[0].images[0].source == "stock"
    assert spec.posts[0].images[0].author == "Example Author"
    assert spec.posts[0].images[0].license == "CC BY-SA 4.0"
    assert spec.posts[0].images[0].source_url is not None
    assert spec.posts[1].button == {
        "label": "了解更多",
        "url": "https://example.com/tea",
    }


def test_merge_hashtags_dedupes_in_order() -> None:
    assert merge_hashtags(["#茶艺", "#茶文化"], ["#茶艺", "#绿茶"]) == [
        "#茶艺",
        "#茶文化",
        "#绿茶",
    ]


def test_empty_text_is_rejected(tmp_path: Path) -> None:
    payload = _valid_payload(tmp_path)
    payload["posts"][1]["text"] = "   "
    with pytest.raises(PydanticValidationError):
        ThemeImport.model_validate(payload)


def test_text_over_1024_is_rejected(tmp_path: Path) -> None:
    payload = _valid_payload(tmp_path)
    payload["posts"][1]["text"] = "字" * 1025
    with pytest.raises(PydanticValidationError):
        ThemeImport.model_validate(payload)


def test_invalid_button_url_is_rejected(tmp_path: Path) -> None:
    payload = _valid_payload(tmp_path)
    payload["posts"][1]["button"]["url"] = "ftp://example.com/tea"
    with pytest.raises(PydanticValidationError):
        ThemeImport.model_validate(payload)


def test_missing_image_is_rejected(tmp_path: Path) -> None:
    payload = ThemeImport.model_validate(_valid_payload(tmp_path))
    (tmp_path / "green-tea.jpg").unlink()
    with pytest.raises(ValidationError, match="图片不存在"):
        prepare_theme_import(payload, tmp_path)


def test_image_path_traversal_is_rejected(tmp_path: Path) -> None:
    base = tmp_path / "content"
    base.mkdir()
    (tmp_path / "outside.jpg").write_bytes(JPEG_BYTES)
    payload = _valid_payload(base)
    payload["posts"][0]["image"] = "../outside.jpg"
    parsed = ThemeImport.model_validate(payload)
    with pytest.raises(ValidationError, match="路径必须位于"):
        prepare_theme_import(parsed, base)


def test_unsupported_image_format_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "bad.gif").write_bytes(b"GIF89a" + b"0" * 64)
    payload = _valid_payload(tmp_path)
    payload["posts"][0]["image"] = "bad.gif"
    parsed = ThemeImport.model_validate(payload)
    with pytest.raises(ValidationError, match="不支持的图片格式"):
        prepare_theme_import(parsed, tmp_path)


def test_photo_caption_visible_length_is_validated(tmp_path: Path) -> None:
    payload = _valid_payload(tmp_path)
    payload["posts"][0]["text"] = "字" * 1020
    payload["hashtags"] = ["#茶艺"]
    parsed = ThemeImport.model_validate(payload)
    with pytest.raises(ValidationError, match="图片说明超过"):
        prepare_theme_import(parsed, tmp_path)


def _multi_image_payload(tmp_path: Path, count: int = 3) -> dict:
    for index in range(1, count + 1):
        (tmp_path / f"photo-{index}.jpg").write_bytes(JPEG_BYTES)
    payload = _valid_payload(tmp_path)
    payload["posts"][0].pop("image")
    payload["posts"][0]["images"] = [
        {
            "path": f"photo-{index}.jpg",
            "source": "stock",
            "source_url": f"https://www.pexels.com/photo/{index}/",
            "author": f"Photographer {index}",
            "license": "Pexels License",
            "license_url": "https://www.pexels.com/license/",
        }
        for index in range(1, count + 1)
    ]
    return payload


def test_multi_image_post_is_prepared(tmp_path: Path) -> None:
    parsed = ThemeImport.model_validate(_multi_image_payload(tmp_path))
    spec = prepare_theme_import(parsed, tmp_path)
    assert len(spec.posts[0].images) == 3
    assert spec.posts[0].image_path == (tmp_path / "photo-1.jpg").resolve()
    assert spec.posts[0].images[2].author == "Photographer 3"


def test_more_than_ten_images_is_rejected(tmp_path: Path) -> None:
    payload = _multi_image_payload(tmp_path, count=11)
    with pytest.raises(PydanticValidationError, match="最多 10 张"):
        ThemeImport.model_validate(payload)


def test_image_and_images_cannot_be_combined(tmp_path: Path) -> None:
    payload = _multi_image_payload(tmp_path)
    payload["posts"][0]["image"] = "green-tea.jpg"
    with pytest.raises(PydanticValidationError, match="不能同时使用"):
        ThemeImport.model_validate(payload)


def test_multi_image_post_rejects_button(tmp_path: Path) -> None:
    payload = _multi_image_payload(tmp_path)
    payload["posts"][0]["button"] = {"label": "了解更多", "url": "https://example.com"}
    with pytest.raises(PydanticValidationError, match="不支持 button"):
        ThemeImport.model_validate(payload)


def test_duplicate_image_in_one_post_is_rejected(tmp_path: Path) -> None:
    payload = _multi_image_payload(tmp_path)
    payload["posts"][0]["images"][1]["path"] = "./photo-1.jpg"
    parsed = ThemeImport.model_validate(payload)
    with pytest.raises(ValidationError, match="不能重复使用"):
        prepare_theme_import(parsed, tmp_path)


def test_multi_image_caption_length_is_validated(tmp_path: Path) -> None:
    payload = _multi_image_payload(tmp_path)
    payload["posts"][0]["text"] = "字" * 1020
    payload["hashtags"] = ["#茶艺"]
    parsed = ThemeImport.model_validate(payload)
    with pytest.raises(ValidationError, match="图片说明超过"):
        prepare_theme_import(parsed, tmp_path)
