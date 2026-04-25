from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from bilibili_readlist_exporter import ArticleData, ArticleItem, ReadlistExporter, ReadlistInfo


class FakeExporter(ReadlistExporter):
    def __init__(
        self,
        out_dir: Path,
        items: list[ArticleItem],
        fetched: dict[int, ArticleData] | None = None,
        **kwargs,
    ) -> None:
        super().__init__(out_dir=out_dir, delay=0, images=False, **kwargs)
        self.items = items
        self.fetched = fetched or {}
        self.fetch_calls: list[int] = []

    def fetch_readlist(self, rlid: int) -> tuple[ReadlistInfo, list[ArticleItem]]:
        return ReadlistInfo(rlid=rlid, title="Test Readlist"), self.items

    def fetch_article(self, cvid: int, fallback_item: ArticleItem | None = None) -> ArticleData:
        self.fetch_calls.append(cvid)
        if cvid not in self.fetched:
            raise AssertionError(f"fetch_article should not be called for cv{cvid}")
        return self.fetched[cvid]


class IncrementalExportTests(unittest.TestCase):
    def test_existing_article_skips_fetch(self) -> None:
        with TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            existing = out_dir / "001_existing.md"
            existing.write_text(self.existing_article(123, "Existing body"), encoding="utf-8")

            exporter = FakeExporter(out_dir, [ArticleItem(cvid=123, title="Existing")])
            exporter.export("rl1")

            self.assertEqual(exporter.fetch_calls, [])

    def test_existing_article_is_reused_in_merged_markdown(self) -> None:
        with TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            (out_dir / "001_existing.md").write_text(
                self.existing_article(123, "Local-only body"),
                encoding="utf-8",
            )

            exporter = FakeExporter(out_dir, [ArticleItem(cvid=123, title="Existing")])
            exporter.export("rl1")

            merged = (out_dir / "Test Readlist.md").read_text(encoding="utf-8")
            self.assertIn("Local-only body", merged)
            self.assertEqual(exporter.fetch_calls, [])

    def test_refresh_existing_forces_fetch(self) -> None:
        with TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            (out_dir / "001_existing.md").write_text(
                self.existing_article(123, "Old body"),
                encoding="utf-8",
            )
            fetched = {
                123: ArticleData(
                    cvid=123,
                    title="Existing",
                    author="",
                    publish_time=None,
                    markdown="Fresh body",
                    source_url="https://www.bilibili.com/read/cv123",
                )
            }

            exporter = FakeExporter(
                out_dir,
                [ArticleItem(cvid=123, title="Existing")],
                fetched=fetched,
                refresh_existing=True,
            )
            exporter.export("rl1")

            self.assertEqual(exporter.fetch_calls, [123])
            self.assertIn(
                "Fresh body",
                (out_dir / "001_Existing.md").read_text(encoding="utf-8"),
            )

    @staticmethod
    def existing_article(cvid: int, body: str) -> str:
        return (
            "# Existing\n\n"
            f"- CV: cv{cvid}\n"
            f"- 来源: https://www.bilibili.com/read/cv{cvid}\n\n"
            f"{body}\n"
        )


if __name__ == "__main__":
    unittest.main()
