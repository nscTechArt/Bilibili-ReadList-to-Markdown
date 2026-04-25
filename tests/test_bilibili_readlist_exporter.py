import unittest

from bilibili_readlist_exporter import MarkdownConverter


class MarkdownConverterTests(unittest.TestCase):
    def test_opus_detail_content_paragraphs_convert_to_markdown(self):
        converter = MarkdownConverter(images=object())
        item = {
            "modules": [
                {
                    "module_type": "MODULE_TYPE_CONTENT",
                    "module_content": {
                        "paragraphs": [
                            {
                                "para_type": 1,
                                "text": {
                                    "nodes": [
                                        {
                                            "type": "TEXT_NODE_TYPE_WORD",
                                            "word": {"words": "第一段"},
                                        }
                                    ]
                                },
                            },
                            {
                                "para_type": 1,
                                "text": {
                                    "nodes": [
                                        {
                                            "type": "TEXT_NODE_TYPE_WORD",
                                            "word": {"words": "第二段"},
                                        }
                                    ]
                                },
                            },
                        ]
                    },
                }
            ]
        }

        self.assertEqual(converter.json_content_to_markdown(item, cvid=41239827), "第一段\n\n第二段\n")

    def test_app_upgrade_placeholder_is_not_valid_body(self):
        converter = MarkdownConverter(images=object())

        self.assertEqual(converter.content_to_markdown("请将App客户端升级至最新版本后观看", cvid=41239827), "")


if __name__ == "__main__":
    unittest.main()
