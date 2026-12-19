import json
import unittest
from types import SimpleNamespace

from app.framework.agentscope.generation import resolve_generation
from ..generation import Thinking


class GenerationRules(unittest.TestCase):
    def test_merge_overrides_and_cancel_defaults(self):
        business = SimpleNamespace(
            generation_defaults={"temperature": 1, "top_p": 0.7, "max_tokens": 512,
                                 "thinking": {"enabled": True, "budget": 50}},
            generation_extensions={"thinking": Thinking},
        )
        params = resolve_generation(business, {
            "MODEL_GENERATION_PARAMS": '{"temperature": 0, "top_p": null, "thinking": {"enabled": false}}',
        })
        self.assertEqual(params, {
            "temperature": 0, "max_completion_tokens": 512, "extra_body": {"thinking": {"enabled": False}},
        })

    def test_invalid_overrides(self):
        business = SimpleNamespace(generation_defaults={}, generation_extensions={"thinking": Thinking})
        for key, value in (("temperature", -1), ("temperature", 3), ("top_p", 0), ("top_p", 2),
                           ("max_tokens", True), ("max_tokens", 0), ("unknown", None),
                           ("thinking", {"enabled": "secret"}), ("thinking", {"enabled": True, "bad": 1}),
                           ("thinking", {"enabled": True, "budget": float("inf")})):
            with self.subTest(key=key, value=value):
                with self.assertRaisesRegex(ValueError, rf"MODEL_GENERATION_PARAMS\.{key}") as caught:
                    resolve_generation(business, {"MODEL_GENERATION_PARAMS": json.dumps({key: value})})
                self.assertNotIn("secret", str(caught.exception))

    def test_protected_extensions(self):
        for key in ("temperature", "max_tokens", "max_completion_tokens", "messages", "tools", "model",
                    "tool_choice", "stream", "stream_options", "api_key", "extra_body", "client_kwargs"):
            business = SimpleNamespace(generation_defaults={}, generation_extensions={key: str})
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, rf"generation_extensions\.{key}"):
                resolve_generation(business, {})

    def test_invalid_environment(self):
        business = SimpleNamespace(generation_defaults={}, generation_extensions={})
        for key, value in (("MODEL_GENERATION_PARAMS", "{"), ("MODEL_GENERATION_PARAMS", "[]"),
                           ("MODEL_MAX_TOKENS_FIELD", "other")):
            with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, key):
                resolve_generation(business, {key: value})

    def test_invalid_default_rejected_even_when_cancelled(self):
        business = SimpleNamespace(generation_defaults={"temperature": "0"}, generation_extensions={})
        with self.assertRaisesRegex(ValueError, r"generation_defaults\.temperature"):
            resolve_generation(business, {"MODEL_GENERATION_PARAMS": '{"temperature": null}'})
