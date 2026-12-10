from __future__ import annotations

from scripts.fetch_pexels_images import parse_jina_search

MARKDOWN = """
[![Image 1: Free Mechanic working on a car](https://images.pexels.com/photos/8986105/pexels-photo-8986105.jpeg?w=500)](https://www.pexels.com/photo/a-serviceman-fixing-a-car-8986105/)
[Download](https://images.pexels.com/photos/8986105/pexels-photo-8986105.jpeg?cs=srgb&fm=jpg)

[![Image 2: Free Vintage car](https://images.pexels.com/photos/474/black-and-white-car-vehicle-vintage.jpg?w=500)](https://www.pexels.com/photo/black-and-white-car-vehicle-vintage-474/)
[Download](https://images.pexels.com/photos/474/black-and-white-car-vehicle-vintage.jpg?cs=srgb&fm=jpg)
"""


def test_parse_jina_search_extracts_ids_and_cdn_urls() -> None:
    found = parse_jina_search(MARKDOWN, "维修工具", "car repair")
    assert [item.pexels_id for item in found] == [8986105, 474]
    assert found[0].page_url.endswith("-8986105/")
    assert found[0].download_url.startswith(
        "https://images.pexels.com/photos/8986105/pexels-photo-8986105.jpeg"
    )
    assert found[0].download_url.endswith("w=1600")
    assert found[1].download_url.startswith(
        "https://images.pexels.com/photos/474/black-and-white-car-vehicle-vintage.jpg"
    )


def test_parse_jina_search_deduplicates_photo_ids() -> None:
    found = parse_jina_search(MARKDOWN + MARKDOWN, "维修工具", "car repair")
    assert len(found) == 2
