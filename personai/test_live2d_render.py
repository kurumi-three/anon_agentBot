from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from personai.desktop.live2d_render import _load_expression_parameter_ops


class ExpressionParameterOpsTests(unittest.TestCase):
    def test_loads_persistent_expression_parameters(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "hide.exp3.json").write_text(
                json.dumps(
                    {
                        "Parameters": [
                            {"Id": "Param85", "Value": 1, "Blend": "Add"},
                            {"Id": "ParamHat", "Value": 0, "Blend": "Overwrite"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            model = root / "model.model3.json"
            model.write_text(
                json.dumps(
                    {
                        "FileReferences": {
                            "Expressions": [
                                {"Name": "关闭水印", "File": "hide.exp3.json"}
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )

            ops, fallback = _load_expression_parameter_ops(
                str(model), ["关闭水印", "不存在"]
            )

        self.assertEqual(
            ops,
            [
                ("Param85", 1.0, "Add"),
                ("ParamHat", 0.0, "Overwrite"),
            ],
        )
        self.assertEqual(fallback, ["不存在"])

    def test_invalid_model_falls_back_to_live2d_expression(self) -> None:
        ops, fallback = _load_expression_parameter_ops(
            "missing.model3.json", ["水印开关"]
        )

        self.assertEqual(ops, [])
        self.assertEqual(fallback, ["水印开关"])


if __name__ == "__main__":
    unittest.main()
